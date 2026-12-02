"""Shared data contracts for Traceback.

Everything that crosses a module boundary (engine <-> persistence <-> API <-> evaluation)
is defined here. Field names are camelCase so the same JSON is served to the frontend
unchanged. Timestamps in telemetry primitives are epoch seconds (float, UTC) because that
is what Prometheus, Jaeger and RCAEval all agree on; record-level timestamps are datetimes.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def utcNow() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- time


class TimeWindow(Model):
    start: datetime
    end: datetime

    @model_validator(mode="after")
    def _ordered(self) -> TimeWindow:
        if self.end < self.start:
            raise ValueError("TimeWindow.end must not precede start")
        return self

    @property
    def startEpoch(self) -> float:
        return self.start.timestamp()

    @property
    def endEpoch(self) -> float:
        return self.end.timestamp()

    @property
    def durationSeconds(self) -> float:
        return (self.end - self.start).total_seconds()

    @classmethod
    def fromEpoch(cls, start: float, end: float) -> TimeWindow:
        return cls(start=datetime.fromtimestamp(start, UTC), end=datetime.fromtimestamp(end, UTC))


# ------------------------------------------------------------ telemetry primitives


class MetricSeries(Model):
    """One metric for one service. timestamps/values are parallel, ascending after normalization."""

    service: str
    metric: str
    unit: str | None = None
    timestamps: list[float]
    values: list[float]

    @model_validator(mode="after")
    def _parallel(self) -> MetricSeries:
        if len(self.timestamps) != len(self.values):
            raise ValueError("timestamps and values must have equal length")
        return self


class Span(Model):
    traceId: str
    spanId: str
    parentSpanId: str | None = None
    service: str
    operation: str
    startTime: float
    durationMs: float
    isError: bool = False
    # Callee when the span is a client call to something that is not itself instrumented
    # (a database, an external API). Never populated from fault labels.
    peerService: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class LogRecord(Model):
    timestamp: float
    service: str
    severity: str
    message: str
    traceId: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)


class ChangeEvent(Model):
    timestamp: float
    service: str
    kind: str  # "deployment" | "config"
    description: str
    attributes: dict[str, Any] = Field(default_factory=dict)


class TelemetryAvailability(Model):
    metrics: bool = False
    traces: bool = False
    logs: bool = False
    changeEvents: bool = False
    notes: list[str] = Field(default_factory=list)


# ----------------------------------------------------------------------- evidence


class SourceType(StrEnum):
    metric = "metric"
    log = "log"
    trace = "trace"
    deployment = "deployment"
    config = "config"
    source = "source"
    topology = "topology"
    derived = "derived"


class SourceReference(Model):
    system: str  # prometheus | jaeger | loki | recorded | rcaeval | git | config
    locator: str  # query, trace id, log stream + timestamp, file:line ...
    uri: str | None = None


class Provenance(Model):
    collectedAt: datetime = Field(default_factory=utcNow)
    collectedBy: str  # tool or pipeline stage that produced the record
    derivedFrom: list[str] = Field(default_factory=list)  # evidence IDs this summarizes


def makeEvidenceId(incidentId: str, sourceType: str, service: str, locator: str, observation: str) -> str:
    """Stable ID: re-running a tool on the same telemetry yields the same ID (idempotent writes)."""
    digest = hashlib.sha256("\x1f".join([incidentId, sourceType, service, locator, observation]).encode())
    return "ev_" + digest.hexdigest()[:16]


class EvidenceRecord(Model):
    evidenceId: str
    incidentId: str
    service: str
    timestamp: datetime | None = None
    interval: TimeWindow | None = None
    sourceType: SourceType
    observation: str  # human-readable, factual, no inference
    sourceRef: SourceReference
    attributes: dict[str, Any] = Field(default_factory=dict)
    anomalyScore: float | None = None
    provenance: Provenance


# -------------------------------------------------------------- incident & detection


class Severity(StrEnum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class IncidentStatus(StrEnum):
    open = "open"
    investigating = "investigating"
    diagnosed = "diagnosed"
    abstained = "abstained"
    closed = "closed"


class IncidentRecord(Model):
    """Everything the engine and UI may know about an incident. Never contains ground truth."""

    incidentId: str
    title: str
    window: TimeWindow
    affectedServices: list[str]
    severity: Severity
    status: IncidentStatus = IncidentStatus.open
    detectedAt: datetime = Field(default_factory=utcNow)
    origin: str = "lab"  # lab | recorded | rcaeval
    telemetryRef: str | None = None  # how to reopen the telemetry source (path or snapshot id)
    symptoms: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------------ ranking


class CandidateScore(Model):
    service: str
    score: float  # a ranking score, explicitly NOT a probability
    rank: int
    featureContributions: dict[str, float] = Field(default_factory=dict)
    rationale: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------- hypotheses


class HypothesisStatus(StrEnum):
    proposed = "proposed"
    investigating = "investigating"
    supported = "supported"
    contradicted = "contradicted"
    inconclusive = "inconclusive"
    selected = "selected"


class Hypothesis(Model):
    hypothesisId: str
    service: str
    mechanism: str
    supportingEvidenceIds: list[str] = Field(default_factory=list)
    contradictingEvidenceIds: list[str] = Field(default_factory=list)
    missingInformation: list[str] = Field(default_factory=list)
    proposedChecks: list[str] = Field(default_factory=list)
    score: float = 0.0
    status: HypothesisStatus = HypothesisStatus.proposed


class HypothesisUpdate(Model):
    hypothesisId: str
    previousScore: float
    newScore: float
    previousStatus: HypothesisStatus
    newStatus: HypothesisStatus
    reason: str
    evidenceIds: list[str] = Field(default_factory=list)
    timestamp: datetime = Field(default_factory=utcNow)


class ActionStatus(StrEnum):
    pending = "pending"
    succeeded = "succeeded"
    failed = "failed"
    rejected = "rejected"  # failed validation or duplicate; never executed
    timedOut = "timedOut"


class DiagnosticAction(Model):
    actionId: str
    tool: str
    arguments: dict[str, Any]
    status: ActionStatus = ActionStatus.pending
    justification: str = ""  # concise, user-facing; never raw model reasoning
    resultSummary: str = ""
    evidenceIds: list[str] = Field(default_factory=list)
    startedAt: datetime = Field(default_factory=utcNow)
    durationMs: float | None = None
    error: str | None = None


# ------------------------------------------------------------------------- diagnosis


class VerificationVerdict(StrEnum):
    supported = "supported"
    contradicted = "contradicted"
    neutral = "neutral"
    insufficient = "insufficient"
    invalidCitation = "invalidCitation"


class Claim(Model):
    text: str
    evidenceIds: list[str]
    verdict: VerificationVerdict = VerificationVerdict.insufficient
    verificationNotes: list[str] = Field(default_factory=list)
    kind: str = "inferred"  # "observed" (directly in telemetry) | "inferred"


class ConfidenceLevel(StrEnum):
    none = "none"
    low = "low"
    medium = "medium"
    high = "high"


class Diagnosis(Model):
    outcome: str  # "diagnosed" | "abstained"
    rootCauseService: str | None = None
    mechanism: str | None = None
    claims: list[Claim] = Field(default_factory=list)
    ranking: list[CandidateScore] = Field(default_factory=list)
    selectedHypothesisId: str | None = None
    alternativeHypothesisIds: list[str] = Field(default_factory=list)
    confidenceLevel: ConfidenceLevel = ConfidenceLevel.none
    # Only set when a calibrator trained on held-out data backs it; otherwise None and
    # the UI shows the qualitative level.
    calibratedProbability: float | None = None
    confidenceFactors: dict[str, float] = Field(default_factory=dict)
    abstentionReason: str | None = None
    missingInformation: list[str] = Field(default_factory=list)
    recommendedNextSteps: list[str] = Field(default_factory=list)


# ----------------------------------------------------------------- investigation run


class InvestigationBudget(Model):
    maxDurationSeconds: float = 300.0
    maxToolCalls: int = 12
    maxModelInvocations: int = 10
    maxPromptTokens: int = 6000
    maxGeneratedTokens: int = 1024
    maxRetries: int = 2
    maxResultBytes: int = 16_000


class BudgetUsage(Model):
    toolCalls: int = 0
    modelInvocations: int = 0
    promptTokens: int = 0
    generatedTokens: int = 0
    elapsedSeconds: float = 0.0
    exhaustedReason: str | None = None


class InvestigationStage(StrEnum):
    queued = "queued"
    collecting = "collecting"
    ranking = "ranking"
    hypothesizing = "hypothesizing"
    investigating = "investigating"
    verifying = "verifying"
    concluding = "concluding"
    completed = "completed"
    cancelled = "cancelled"
    failed = "failed"


class ModelConfig(Model):
    provider: str
    model: str
    temperature: float = 0.0
    seed: int | None = 0
    contextTokens: int | None = None
    options: dict[str, Any] = Field(default_factory=dict)


class InvestigationState(Model):
    """Checkpointed after every step so an interrupted job resumes instead of restarting."""

    investigationId: str
    incidentId: str
    stage: InvestigationStage = InvestigationStage.queued
    ranking: list[CandidateScore] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    updates: list[HypothesisUpdate] = Field(default_factory=list)
    actions: list[DiagnosticAction] = Field(default_factory=list)
    evidence: dict[str, EvidenceRecord] = Field(default_factory=dict)
    usage: BudgetUsage = Field(default_factory=BudgetUsage)
    diagnosis: Diagnosis | None = None
    modelConfig: ModelConfig | None = None
    startedAt: datetime = Field(default_factory=utcNow)
    completedAt: datetime | None = None


class EventKind(StrEnum):
    stage = "stage"
    ranking = "ranking"
    hypothesis = "hypothesis"
    hypothesisUpdate = "hypothesisUpdate"
    action = "action"
    evidence = "evidence"
    verification = "verification"
    diagnosis = "diagnosis"
    warning = "warning"
    error = "error"
    cancelled = "cancelled"
    completed = "completed"


class InvestigationEvent(Model):
    """Persisted, strictly ordered per investigation. `sequence` is the SSE resume cursor."""

    investigationId: str
    sequence: int
    kind: EventKind
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=utcNow)


# ------------------------------------------------------------------------- reports


class IncidentReport(Model):
    incidentId: str
    investigationId: str
    window: TimeWindow
    affectedServices: list[str]
    severity: Severity
    diagnosis: Diagnosis
    hypotheses: list[Hypothesis]
    evidence: list[EvidenceRecord]  # only records cited by claims or hypotheses
    symptomPropagation: list[str]
    actionsPerformed: list[DiagnosticAction]
    investigationDurationSeconds: float
    usage: BudgetUsage
    modelConfig: ModelConfig | None = None
    sourceReferences: list[SourceReference]
    generatedAt: datetime = Field(default_factory=utcNow)
    advisoryNotice: str = (
        "Recommendations are advisory. Traceback never changes configuration, restarts "
        "services or deploys code."
    )
