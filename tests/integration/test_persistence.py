import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from tracebackEngine.persistence.adapters import PgCheckpointStore, PgEventSink
from tracebackEngine.persistence.repositories import IncidentRepository, InvestigationRepository, JobQueue
from tracebackEngine.schemas import (
    ActionStatus,
    DiagnosticAction,
    EvidenceRecord,
    IncidentRecord,
    InvestigationBudget,
    InvestigationStage,
    InvestigationState,
    Provenance,
    Severity,
    SourceReference,
    SourceType,
    TimeWindow,
    makeEvidenceId,
)

pytestmark = pytest.mark.integration


def incident(incidentId="inc_1") -> IncidentRecord:
    return IncidentRecord(
        incidentId=incidentId,
        title="elevated errors",
        window=TimeWindow.fromEpoch(1_700_000_000, 1_700_000_300),
        affectedServices=["gateway", "checkout"],
        severity=Severity.high,
    )


def evidence(incidentId="inc_1") -> EvidenceRecord:
    return EvidenceRecord(
        evidenceId=makeEvidenceId(incidentId, "metric", "checkout", "q1", "p95 latency 2.1s"),
        incidentId=incidentId,
        service="checkout",
        timestamp=datetime.now(UTC),
        sourceType=SourceType.metric,
        observation="p95 latency 2.1s",
        sourceRef=SourceReference(system="recorded", locator="q1"),
        provenance=Provenance(collectedBy="test"),
    )


async def setup(sessions, incidentId="inc_1"):
    await IncidentRepository(sessions).upsert(incident(incidentId))
    repo = InvestigationRepository(sessions)
    invId, created = await repo.start(incidentId, InvestigationBudget())
    return repo, invId, created


async def test_second_start_returns_the_live_investigation(sessions):
    repo, invId, created = await setup(sessions)
    again, createdAgain = await repo.start("inc_1", InvestigationBudget())
    assert created and not createdAgain and again == invId


async def test_new_investigation_allowed_after_terminal(sessions):
    repo, invId, _ = await setup(sessions)
    state = InvestigationState(investigationId=invId, incidentId="inc_1", stage=InvestigationStage.failed)
    await repo.saveState(state)
    second, created = await repo.start("inc_1", InvestigationBudget())
    assert created and second != invId


async def test_event_sequences_are_gapless_under_concurrency(sessions):
    repo, invId, _ = await setup(sessions)
    sink = PgEventSink(repo, invId)
    await asyncio.gather(*[sink.emit("stage", f"e{i}") for i in range(25)])
    events = await repo.eventsAfter(invId, 0)
    assert [e.sequence for e in events] == list(range(1, 26))
    assert [e.sequence for e in await repo.eventsAfter(invId, 20)] == [21, 22, 23, 24, 25]


async def test_checkpoint_roundtrip_and_idempotent_projection(sessions):
    repo, invId, _ = await setup(sessions)
    ev = evidence()
    state = InvestigationState(
        investigationId=invId,
        incidentId="inc_1",
        stage=InvestigationStage.investigating,
        evidence={ev.evidenceId: ev},
        actions=[
            DiagnosticAction(
                actionId="a1",
                tool="getServiceMetrics",
                arguments={"service": "checkout"},
                status=ActionStatus.succeeded,
                evidenceIds=[ev.evidenceId],
            )
        ],
    )
    store = PgCheckpointStore(repo)
    await store.save(state)
    await store.save(state)  # replay after a crash must not duplicate rows
    loaded = await store.load(invId)
    assert loaded is not None and ev.evidenceId in loaded.evidence
    async with sessions() as s:
        assert (await s.execute(text("select count(*) from evidence"))).scalar_one() == 1
        assert (await s.execute(text("select count(*) from diagnostic_actions"))).scalar_one() == 1


async def test_job_claim_is_exclusive(sessions):
    _, invId, _ = await setup(sessions)
    queue = JobQueue(sessions, leaseSeconds=30)
    results = await asyncio.gather(*[queue.claim(f"w{i}") for i in range(6)])
    assert [r for r in results if r] == [invId]


async def test_abandoned_job_is_reclaimed_after_lease_expiry(sessions):
    _, invId, _ = await setup(sessions)
    queue = JobQueue(sessions, leaseSeconds=30)
    assert await queue.claim("dead-worker") == invId
    assert await queue.claim("other") is None  # lease still valid
    async with sessions.begin() as s:
        await s.execute(
            text("update investigation_jobs set lease_expires_at = :t"), {"t": datetime.now(UTC) - timedelta(seconds=1)}
        )
    assert await queue.claim("other") == invId
    assert not await queue.renew(invId, "dead-worker")  # the old owner has lost the lease


async def test_job_fails_after_max_attempts(sessions):
    _, invId, _ = await setup(sessions)
    queue = JobQueue(sessions, leaseSeconds=30)
    for _ in range(3):
        assert await queue.claim("w") == invId
        await queue.release(invId, "w", "boom", backoffSeconds=0)
    assert await queue.status(invId) == "failed"
    assert await queue.claim("w") is None


async def test_cancel_before_claim_cancels_immediately(sessions):
    repo, invId, _ = await setup(sessions)
    assert await repo.requestCancel(invId)
    inv = await repo.get(invId)
    assert inv.stage == "cancelled"
    assert await JobQueue(sessions).claim("w") is None
    assert not await repo.requestCancel(invId)  # already terminal


async def test_cancel_while_running_sets_flag(sessions):
    repo, invId, _ = await setup(sessions)
    await JobQueue(sessions).claim("w")
    assert await repo.requestCancel(invId)
    assert await PgEventSink(repo, invId).isCancelled()
    assert (await repo.get(invId)).stage == "queued"  # the worker, not the API, finalizes it
