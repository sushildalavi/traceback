"""SQLAlchemy tables. Ground truth is deliberately absent: benchmark labels live in the
laboratory's separate store and in evaluation label files, never in this schema."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TS = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class Incident(Base):
    __tablename__ = "incidents"

    incidentId: Mapped[str] = mapped_column("incident_id", String(80), primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    windowStart: Mapped[datetime] = mapped_column("window_start", TS)
    windowEnd: Mapped[datetime] = mapped_column("window_end", TS)
    affectedServices: Mapped[list[str]] = mapped_column("affected_services", JSONB, default=list)
    severity: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="open")
    detectedAt: Mapped[datetime] = mapped_column("detected_at", TS)
    origin: Mapped[str] = mapped_column(String(16))
    telemetryRef: Mapped[str | None] = mapped_column("telemetry_ref", Text, nullable=True)
    symptoms: Mapped[list[str]] = mapped_column(JSONB, default=list)

    __table_args__ = (Index("ix_incidents_detected_at", "detected_at"), Index("ix_incidents_status", "status"))


class Investigation(Base):
    __tablename__ = "investigations"

    investigationId: Mapped[str] = mapped_column("investigation_id", String(80), primary_key=True)
    incidentId: Mapped[str] = mapped_column("incident_id", ForeignKey("incidents.incident_id", ondelete="CASCADE"))
    stage: Mapped[str] = mapped_column(String(16), default="queued")
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)  # full checkpoint
    modelConfig: Mapped[dict[str, Any] | None] = mapped_column("model_config", JSONB, nullable=True)
    budget: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    cancelRequested: Mapped[bool] = mapped_column("cancel_requested", Boolean, default=False)
    eventSeq: Mapped[int] = mapped_column("event_seq", Integer, default=0)  # last allocated event sequence
    startedAt: Mapped[datetime] = mapped_column("started_at", TS, server_default=func.now())
    completedAt: Mapped[datetime | None] = mapped_column("completed_at", TS, nullable=True)

    __table_args__ = (
        Index("ix_investigations_incident", "incident_id"),
        # At most one live investigation per incident; repeated start requests collapse onto it.
        Index(
            "uq_investigations_active_incident",
            "incident_id",
            unique=True,
            postgresql_where=text("stage NOT IN ('completed','cancelled','failed')"),
        ),
    )


class InvestigationEvent(Base):
    __tablename__ = "investigation_events"

    investigationId: Mapped[str] = mapped_column(
        "investigation_id", ForeignKey("investigations.investigation_id", ondelete="CASCADE"), primary_key=True
    )
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(24))
    summary: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    timestamp: Mapped[datetime] = mapped_column("ts", TS)


class DiagnosticActionRow(Base):
    __tablename__ = "diagnostic_actions"

    actionId: Mapped[str] = mapped_column("action_id", String(80), primary_key=True)
    investigationId: Mapped[str] = mapped_column(
        "investigation_id", ForeignKey("investigations.investigation_id", ondelete="CASCADE")
    )
    tool: Mapped[str] = mapped_column(String(64))
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16))
    justification: Mapped[str] = mapped_column(Text, default="")
    resultSummary: Mapped[str] = mapped_column("result_summary", Text, default="")
    evidenceIds: Mapped[list[str]] = mapped_column("evidence_ids", JSONB, default=list)
    startedAt: Mapped[datetime] = mapped_column("started_at", TS)
    durationMs: Mapped[float | None] = mapped_column("duration_ms", Float, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (Index("ix_actions_investigation", "investigation_id"),)


class EvidenceRow(Base):
    __tablename__ = "evidence"

    evidenceId: Mapped[str] = mapped_column("evidence_id", String(40), primary_key=True)
    incidentId: Mapped[str] = mapped_column("incident_id", ForeignKey("incidents.incident_id", ondelete="CASCADE"))
    service: Mapped[str] = mapped_column(String(120))
    sourceType: Mapped[str] = mapped_column("source_type", String(16))
    timestamp: Mapped[datetime | None] = mapped_column("ts", TS, nullable=True)
    anomalyScore: Mapped[float | None] = mapped_column("anomaly_score", Float, nullable=True)
    record: Mapped[dict[str, Any]] = mapped_column(JSONB)  # full EvidenceRecord for reproducibility

    __table_args__ = (
        Index("ix_evidence_incident_service", "incident_id", "service"),
        Index("ix_evidence_incident_type", "incident_id", "source_type"),
    )


class HypothesisRow(Base):
    __tablename__ = "hypotheses"

    investigationId: Mapped[str] = mapped_column(
        "investigation_id", ForeignKey("investigations.investigation_id", ondelete="CASCADE"), primary_key=True
    )
    hypothesisId: Mapped[str] = mapped_column("hypothesis_id", String(80), primary_key=True)
    service: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(16))
    score: Mapped[float] = mapped_column(Float)
    record: Mapped[dict[str, Any]] = mapped_column(JSONB)


class HypothesisUpdateRow(Base):
    __tablename__ = "hypothesis_updates"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    investigationId: Mapped[str] = mapped_column("investigation_id", String(80))
    hypothesisId: Mapped[str] = mapped_column("hypothesis_id", String(80))
    ordinal: Mapped[int] = mapped_column(Integer)  # position in InvestigationState.updates
    record: Mapped[dict[str, Any]] = mapped_column(JSONB)

    __table_args__ = (
        UniqueConstraint("investigation_id", "ordinal", name="uq_hypothesis_updates_ordinal"),
        Index("ix_hypothesis_updates_hypothesis", "investigation_id", "hypothesis_id"),
    )


class DiagnosisRow(Base):
    __tablename__ = "diagnoses"

    investigationId: Mapped[str] = mapped_column(
        "investigation_id", ForeignKey("investigations.investigation_id", ondelete="CASCADE"), primary_key=True
    )
    outcome: Mapped[str] = mapped_column(String(16))
    rootCauseService: Mapped[str | None] = mapped_column("root_cause_service", String(120), nullable=True)
    confidenceLevel: Mapped[str] = mapped_column("confidence_level", String(8))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)


class InvestigationJob(Base):
    __tablename__ = "investigation_jobs"

    jobId: Mapped[int] = mapped_column("job_id", BigInteger, primary_key=True, autoincrement=True)
    investigationId: Mapped[str] = mapped_column(
        "investigation_id", ForeignKey("investigations.investigation_id", ondelete="CASCADE"), unique=True
    )
    status: Mapped[str] = mapped_column(String(12), default="queued")  # queued|running|done|failed|cancelled
    leaseOwner: Mapped[str | None] = mapped_column("lease_owner", String(80), nullable=True)
    leaseExpiresAt: Mapped[datetime | None] = mapped_column("lease_expires_at", TS, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    maxAttempts: Mapped[int] = mapped_column("max_attempts", Integer, default=3)
    runAfter: Mapped[datetime] = mapped_column("run_after", TS, server_default=func.now())
    lastError: Mapped[str | None] = mapped_column("last_error", Text, nullable=True)

    __table_args__ = (Index("ix_jobs_claim", "status", "run_after"),)


class TopologySnapshot(Base):
    __tablename__ = "service_topology_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    incidentId: Mapped[str] = mapped_column("incident_id", ForeignKey("incidents.incident_id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(24))  # "baseline" | "incident"
    capturedAt: Mapped[datetime] = mapped_column("captured_at", TS, server_default=func.now())
    graph: Mapped[dict[str, Any]] = mapped_column(JSONB)

    __table_args__ = (UniqueConstraint("incident_id", "label", name="uq_topology_incident_label"),)


class Feedback(Base):
    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    investigationId: Mapped[str] = mapped_column(
        "investigation_id", ForeignKey("investigations.investigation_id", ondelete="CASCADE")
    )
    verdict: Mapped[str] = mapped_column(String(16))  # correct | incorrect | partial
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    createdAt: Mapped[datetime] = mapped_column("created_at", TS, server_default=func.now())


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"

    runId: Mapped[str] = mapped_column("run_id", String(80), primary_key=True)
    suite: Mapped[str] = mapped_column(String(40))
    modelId: Mapped[str | None] = mapped_column("model_id", String(120), nullable=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    hardware: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16))
    startedAt: Mapped[datetime] = mapped_column("started_at", TS)
    finishedAt: Mapped[datetime | None] = mapped_column("finished_at", TS, nullable=True)


class EvaluationResult(Base):
    __tablename__ = "evaluation_results"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    runId: Mapped[str] = mapped_column("run_id", ForeignKey("evaluation_runs.run_id", ondelete="CASCADE"))
    method: Mapped[str] = mapped_column(String(60))  # baseline / full / ablation name
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB)
    denominators: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    __table_args__ = (UniqueConstraint("run_id", "method", name="uq_eval_results_run_method"),)
