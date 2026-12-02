"""Database access. Each public coroutine is one transaction; callers never hold a session open
across a model call."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tracebackEngine.persistence import models as m
from tracebackEngine.schemas import (
    EvidenceRecord,
    IncidentRecord,
    InvestigationBudget,
    InvestigationEvent,
    InvestigationState,
)

TERMINAL_STAGES = {"completed", "cancelled", "failed"}
SessionFactory = async_sessionmaker[AsyncSession]


def _incidentFromRow(r: m.Incident) -> IncidentRecord:
    return IncidentRecord(
        incidentId=r.incidentId,
        title=r.title,
        window={"start": r.windowStart, "end": r.windowEnd},  # type: ignore[arg-type]
        affectedServices=r.affectedServices,
        severity=r.severity,  # type: ignore[arg-type]
        status=r.status,  # type: ignore[arg-type]
        detectedAt=r.detectedAt,
        origin=r.origin,
        telemetryRef=r.telemetryRef,
        symptoms=r.symptoms,
    )


class IncidentRepository:
    def __init__(self, sessions: SessionFactory):
        self.sessions = sessions

    async def upsert(self, incident: IncidentRecord) -> None:
        values = {
            "incidentId": incident.incidentId,
            "title": incident.title,
            "windowStart": incident.window.start,
            "windowEnd": incident.window.end,
            "affectedServices": incident.affectedServices,
            "severity": incident.severity.value,
            "status": incident.status.value,
            "detectedAt": incident.detectedAt,
            "origin": incident.origin,
            "telemetryRef": incident.telemetryRef,
            "symptoms": incident.symptoms,
        }
        stmt = insert(m.Incident).values(**values)
        # Re-detecting an incident refreshes its description but must not rewind its status.
        update_cols = {
            k: stmt.excluded[k]
            for k in ("title", "window_start", "window_end", "affected_services", "severity", "symptoms")
        }
        stmt = stmt.on_conflict_do_update(index_elements=["incident_id"], set_=update_cols)
        async with self.sessions.begin() as s:
            await s.execute(stmt)

    async def get(self, incidentId: str) -> IncidentRecord | None:
        async with self.sessions() as s:
            row = await s.get(m.Incident, incidentId)
            return _incidentFromRow(row) if row else None

    async def list(
        self,
        *,
        limit: int,
        offset: int,
        status: str | None = None,
        severity: str | None = None,
        query: str | None = None,
    ) -> tuple[list[IncidentRecord], int]:
        conds = []
        if status:
            conds.append(m.Incident.status == status)
        if severity:
            conds.append(m.Incident.severity == severity)
        if query:
            conds.append(m.Incident.title.ilike(f"%{query}%"))
        async with self.sessions() as s:
            total = (await s.execute(select(func.count()).select_from(m.Incident).where(*conds))).scalar_one()
            rows = (
                await s.execute(
                    select(m.Incident).where(*conds).order_by(m.Incident.detectedAt.desc()).limit(limit).offset(offset)
                )
            ).scalars()
            return [_incidentFromRow(r) for r in rows], total

    async def setStatus(self, incidentId: str, status: str) -> None:
        async with self.sessions.begin() as s:
            await s.execute(update(m.Incident).where(m.Incident.incidentId == incidentId).values(status=status))


class InvestigationRepository:
    def __init__(self, sessions: SessionFactory):
        self.sessions = sessions

    async def start(self, incidentId: str, budget: InvestigationBudget) -> tuple[str, bool]:
        """Create an investigation plus its job atomically. Returns (id, created). A second start for
        an incident that already has a live investigation returns the existing one."""
        investigationId = f"inv_{uuid.uuid4().hex[:16]}"
        try:
            async with self.sessions.begin() as s:
                s.add(
                    m.Investigation(investigationId=investigationId, incidentId=incidentId, budget=budget.model_dump())
                )
                await s.flush()
                s.add(m.InvestigationJob(investigationId=investigationId))
                await s.execute(
                    update(m.Incident).where(m.Incident.incidentId == incidentId).values(status="investigating")
                )
            return investigationId, True
        except IntegrityError:
            async with self.sessions() as s:
                existing = (
                    await s.execute(
                        select(m.Investigation.investigationId).where(
                            m.Investigation.incidentId == incidentId, m.Investigation.stage.not_in(TERMINAL_STAGES)
                        )
                    )
                ).scalar_one_or_none()
            if existing is None:
                raise
            return existing, False

    async def get(self, investigationId: str) -> m.Investigation | None:
        async with self.sessions() as s:
            return await s.get(m.Investigation, investigationId)

    async def listForIncident(self, incidentId: str) -> list[m.Investigation]:
        async with self.sessions() as s:
            rows = await s.execute(
                select(m.Investigation)
                .where(m.Investigation.incidentId == incidentId)
                .order_by(m.Investigation.startedAt.desc())
            )
            return list(rows.scalars())

    async def listRecent(self, limit: int, offset: int) -> tuple[list[m.Investigation], int]:
        async with self.sessions() as s:
            total = (await s.execute(select(func.count()).select_from(m.Investigation))).scalar_one()
            rows = await s.execute(
                select(m.Investigation).order_by(m.Investigation.startedAt.desc()).limit(limit).offset(offset)
            )
            return list(rows.scalars()), total

    async def requestCancel(self, investigationId: str) -> bool:
        async with self.sessions.begin() as s:
            inv = await s.get(m.Investigation, investigationId, with_for_update=True)
            if inv is None or inv.stage in TERMINAL_STAGES:
                return False
            inv.cancelRequested = True
            # A job nobody has claimed can be cancelled immediately.
            await s.execute(
                update(m.InvestigationJob)
                .where(m.InvestigationJob.investigationId == investigationId, m.InvestigationJob.status == "queued")
                .values(status="cancelled")
            )
            queued = (
                await s.execute(
                    select(m.InvestigationJob.status).where(m.InvestigationJob.investigationId == investigationId)
                )
            ).scalar_one_or_none()
            if queued == "cancelled":
                inv.stage = "cancelled"
                inv.completedAt = datetime.now(UTC)
            return True

    async def isCancelRequested(self, investigationId: str) -> bool:
        async with self.sessions() as s:
            return bool(
                (
                    await s.execute(
                        select(m.Investigation.cancelRequested).where(
                            m.Investigation.investigationId == investigationId
                        )
                    )
                ).scalar_one_or_none()
            )

    async def saveState(self, state: InvestigationState) -> None:
        """Persist the checkpoint and its normalized projections in one transaction. All writes are
        upserts keyed by stable IDs, so a replayed step after a crash cannot create duplicates."""
        payload = state.model_dump(mode="json")
        terminal = state.stage.value in TERMINAL_STAGES
        async with self.sessions.begin() as s:
            await s.execute(
                update(m.Investigation)
                .where(m.Investigation.investigationId == state.investigationId)
                .values(
                    stage=state.stage.value,
                    state=payload,
                    modelConfig=state.modelConfig.model_dump() if state.modelConfig else None,
                    completedAt=state.completedAt if terminal else None,
                )
            )
            for ev in state.evidence.values():
                await s.execute(_evidenceUpsert(ev))
            for a in state.actions:
                await s.execute(
                    insert(m.DiagnosticActionRow)
                    .values(
                        actionId=f"{state.investigationId}:{a.actionId}",
                        investigationId=state.investigationId,
                        tool=a.tool,
                        arguments=a.arguments,
                        status=a.status.value,
                        justification=a.justification,
                        resultSummary=a.resultSummary,
                        evidenceIds=a.evidenceIds,
                        startedAt=a.startedAt,
                        durationMs=a.durationMs,
                        error=a.error,
                    )
                    .on_conflict_do_update(
                        index_elements=["action_id"],
                        set_={
                            "status": a.status.value,
                            "result_summary": a.resultSummary,
                            "evidence_ids": a.evidenceIds,
                            "duration_ms": a.durationMs,
                            "error": a.error,
                        },
                    )
                )
            for h in state.hypotheses:
                await s.execute(
                    insert(m.HypothesisRow)
                    .values(
                        investigationId=state.investigationId,
                        hypothesisId=h.hypothesisId,
                        service=h.service,
                        status=h.status.value,
                        score=h.score,
                        record=h.model_dump(mode="json"),
                    )
                    .on_conflict_do_update(
                        index_elements=["investigation_id", "hypothesis_id"],
                        set_={"status": h.status.value, "score": h.score, "record": h.model_dump(mode="json")},
                    )
                )
            for i, u in enumerate(state.updates):
                await s.execute(
                    insert(m.HypothesisUpdateRow)
                    .values(
                        investigationId=state.investigationId,
                        hypothesisId=u.hypothesisId,
                        ordinal=i,
                        record=u.model_dump(mode="json"),
                    )
                    .on_conflict_do_nothing(index_elements=["investigation_id", "ordinal"])
                )
            if state.diagnosis:
                d = state.diagnosis
                await s.execute(
                    insert(m.DiagnosisRow)
                    .values(
                        investigationId=state.investigationId,
                        outcome=d.outcome,
                        rootCauseService=d.rootCauseService,
                        confidenceLevel=d.confidenceLevel.value,
                        payload=d.model_dump(mode="json"),
                    )
                    .on_conflict_do_update(
                        index_elements=["investigation_id"],
                        set_={
                            "outcome": d.outcome,
                            "root_cause_service": d.rootCauseService,
                            "confidence_level": d.confidenceLevel.value,
                            "payload": d.model_dump(mode="json"),
                        },
                    )
                )
            if terminal:
                incidentStatus = {"completed": state.diagnosis.outcome if state.diagnosis else "open"}.get(
                    state.stage.value, "open"
                )
                await s.execute(
                    update(m.Incident)
                    .where(m.Incident.incidentId == state.incidentId)
                    .values(status=incidentStatus if incidentStatus in ("diagnosed", "abstained") else "open")
                )

    async def loadState(self, investigationId: str) -> InvestigationState | None:
        async with self.sessions() as s:
            inv = await s.get(m.Investigation, investigationId)
            if inv is None or not inv.state:
                return None
            return InvestigationState.model_validate(inv.state)

    async def appendEvent(
        self, investigationId: str, kind: str, summary: str, data: dict[str, Any]
    ) -> InvestigationEvent:
        async with self.sessions.begin() as s:
            seq = (
                await s.execute(
                    update(m.Investigation)
                    .where(m.Investigation.investigationId == investigationId)
                    .values(eventSeq=m.Investigation.eventSeq + 1)
                    .returning(m.Investigation.eventSeq)
                )
            ).scalar_one()
            now = datetime.now(UTC)
            s.add(
                m.InvestigationEvent(
                    investigationId=investigationId, sequence=seq, kind=kind, summary=summary, data=data, timestamp=now
                )
            )
        return InvestigationEvent(
            investigationId=investigationId, sequence=seq, kind=kind, summary=summary, data=data, timestamp=now
        )  # type: ignore[arg-type]

    async def eventsAfter(self, investigationId: str, afterSequence: int, limit: int = 200) -> list[InvestigationEvent]:
        async with self.sessions() as s:
            rows = await s.execute(
                select(m.InvestigationEvent)
                .where(
                    m.InvestigationEvent.investigationId == investigationId,
                    m.InvestigationEvent.sequence > afterSequence,
                )
                .order_by(m.InvestigationEvent.sequence)
                .limit(limit)
            )
            return [
                InvestigationEvent(
                    investigationId=r.investigationId,
                    sequence=r.sequence,
                    kind=r.kind,  # type: ignore[arg-type]
                    summary=r.summary,
                    data=r.data,
                    timestamp=r.timestamp,
                )
                for r in rows.scalars()
            ]

    async def evidenceFor(
        self,
        incidentId: str,
        *,
        service: str | None = None,
        sourceType: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[EvidenceRecord], int]:
        conds = [m.EvidenceRow.incidentId == incidentId]
        if service:
            conds.append(m.EvidenceRow.service == service)
        if sourceType:
            conds.append(m.EvidenceRow.sourceType == sourceType)
        async with self.sessions() as s:
            total = (await s.execute(select(func.count()).select_from(m.EvidenceRow).where(*conds))).scalar_one()
            rows = await s.execute(
                select(m.EvidenceRow).where(*conds).order_by(m.EvidenceRow.timestamp).limit(limit).offset(offset)
            )
            return [EvidenceRecord.model_validate(r.record) for r in rows.scalars()], total

    async def evidenceById(self, evidenceId: str) -> EvidenceRecord | None:
        async with self.sessions() as s:
            row = await s.get(m.EvidenceRow, evidenceId)
            return EvidenceRecord.model_validate(row.record) if row else None

    async def addFeedback(self, investigationId: str, verdict: str, comment: str | None) -> int:
        async with self.sessions.begin() as s:
            row = m.Feedback(investigationId=investigationId, verdict=verdict, comment=comment)
            s.add(row)
            await s.flush()
            return row.id


def _evidenceUpsert(ev: EvidenceRecord):
    return (
        insert(m.EvidenceRow)
        .values(
            evidenceId=ev.evidenceId,
            incidentId=ev.incidentId,
            service=ev.service,
            sourceType=ev.sourceType.value,
            timestamp=ev.timestamp,
            anomalyScore=ev.anomalyScore,
            record=ev.model_dump(mode="json"),
        )
        .on_conflict_do_nothing(index_elements=["evidence_id"])  # IDs are content-derived: same ID, same record
    )


class JobQueue:
    """PostgreSQL job queue with leases. Claiming uses FOR UPDATE SKIP LOCKED; a worker that dies
    simply stops renewing its lease and another worker reclaims the job. Delivery is at-least-once:
    investigations are idempotent because state resumes from checkpoints and rows are upserted."""

    def __init__(self, sessions: SessionFactory, leaseSeconds: int = 60):
        self.sessions = sessions
        self.leaseSeconds = leaseSeconds

    async def claim(self, workerId: str) -> str | None:
        now = datetime.now(UTC)
        async with self.sessions.begin() as s:
            # Jobs that exhausted their attempts through repeated lease expiry are failed, not retried forever.
            await s.execute(
                update(m.InvestigationJob)
                .where(
                    m.InvestigationJob.status == "running",
                    m.InvestigationJob.leaseExpiresAt < now,
                    m.InvestigationJob.attempts >= m.InvestigationJob.maxAttempts,
                )
                .values(status="failed", lastError="lease expired after max attempts")
            )
            job = (
                await s.execute(
                    select(m.InvestigationJob)
                    .where(
                        ((m.InvestigationJob.status == "queued") & (m.InvestigationJob.runAfter <= now))
                        | ((m.InvestigationJob.status == "running") & (m.InvestigationJob.leaseExpiresAt < now))
                    )
                    .order_by(m.InvestigationJob.jobId)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
            ).scalar_one_or_none()
            if job is None:
                return None
            job.status = "running"
            job.leaseOwner = workerId
            job.leaseExpiresAt = now + timedelta(seconds=self.leaseSeconds)
            job.attempts += 1
            return job.investigationId

    async def renew(self, investigationId: str, workerId: str) -> bool:
        async with self.sessions.begin() as s:
            res = await s.execute(
                update(m.InvestigationJob)
                .where(
                    m.InvestigationJob.investigationId == investigationId,
                    m.InvestigationJob.leaseOwner == workerId,
                    m.InvestigationJob.status == "running",
                )
                .values(leaseExpiresAt=datetime.now(UTC) + timedelta(seconds=self.leaseSeconds))
            )
            return res.rowcount == 1

    async def finish(self, investigationId: str, workerId: str, status: str, error: str | None = None) -> None:
        async with self.sessions.begin() as s:
            await s.execute(
                update(m.InvestigationJob)
                .where(m.InvestigationJob.investigationId == investigationId, m.InvestigationJob.leaseOwner == workerId)
                .values(status=status, lastError=error, leaseOwner=None, leaseExpiresAt=None)
            )

    async def release(self, investigationId: str, workerId: str, error: str, backoffSeconds: float) -> None:
        """Return a failed attempt to the queue with backoff, unless attempts are exhausted."""
        async with self.sessions.begin() as s:
            job = (
                await s.execute(
                    select(m.InvestigationJob)
                    .where(
                        m.InvestigationJob.investigationId == investigationId, m.InvestigationJob.leaseOwner == workerId
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if job is None:
                return
            job.lastError = error
            job.leaseOwner = None
            job.leaseExpiresAt = None
            if job.attempts >= job.maxAttempts:
                job.status = "failed"
            else:
                job.status = "queued"
                job.runAfter = datetime.now(UTC) + timedelta(seconds=backoffSeconds)

    async def status(self, investigationId: str) -> str | None:
        async with self.sessions() as s:
            return (
                await s.execute(
                    select(m.InvestigationJob.status).where(m.InvestigationJob.investigationId == investigationId)
                )
            ).scalar_one_or_none()
