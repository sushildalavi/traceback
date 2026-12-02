"""Interfaces between the investigation engine and its host (worker, evaluation harness, tests).

Ownership:
  * tracebackEngine/inference implements LlmProvider.
  * tracebackEngine/investigation implements `investigate` (see signature below).
  * tracebackEngine/persistence implements EventSink and CheckpointStore for PostgreSQL;
    evaluation and tests use the in-memory versions at the bottom of this file.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from tracebackEngine.schemas import (
    InvestigationBudget,
    InvestigationEvent,
    InvestigationState,
    ModelConfig,
)


class LlmError(Exception):
    """Provider unavailable, timed out, or produced output that failed schema validation after retries."""


class LlmUsage(BaseModel):
    promptTokens: int = 0
    generatedTokens: int = 0


class LlmResult(BaseModel):
    parsed: Any  # instance of the requested response model
    usage: LlmUsage
    rawText: str = ""


@runtime_checkable
class LlmProvider(Protocol):
    config: ModelConfig

    async def generateStructured(
        self,
        system: str,
        user: str,
        responseModel: type[BaseModel],
        *,
        maxGeneratedTokens: int,
        timeoutSeconds: float,
    ) -> LlmResult:
        """Return a validated instance of responseModel or raise LlmError. Retries are the caller's budget."""
        ...

    async def aclose(self) -> None: ...


@runtime_checkable
class EventSink(Protocol):
    async def emit(self, kind: str, summary: str, data: dict[str, Any] | None = None) -> InvestigationEvent:
        """Persist and publish one event; the sink assigns the monotonically increasing sequence."""
        ...

    async def isCancelled(self) -> bool: ...


@runtime_checkable
class CheckpointStore(Protocol):
    async def load(self, investigationId: str) -> InvestigationState | None: ...

    async def save(self, state: InvestigationState) -> None: ...


class InMemoryEventSink:
    def __init__(self, investigationId: str):
        self.investigationId = investigationId
        self.events: list[InvestigationEvent] = []
        self.cancelled = False

    async def emit(self, kind: str, summary: str, data: dict[str, Any] | None = None) -> InvestigationEvent:
        event = InvestigationEvent(
            investigationId=self.investigationId,
            sequence=len(self.events) + 1,
            kind=kind,  # type: ignore[arg-type]
            summary=summary,
            data=data or {},
        )
        self.events.append(event)
        return event

    async def isCancelled(self) -> bool:
        return self.cancelled


class InMemoryCheckpointStore:
    def __init__(self) -> None:
        self.states: dict[str, InvestigationState] = {}

    async def load(self, investigationId: str) -> InvestigationState | None:
        state = self.states.get(investigationId)
        return state.model_copy(deep=True) if state else None

    async def save(self, state: InvestigationState) -> None:
        self.states[state.investigationId] = state.model_copy(deep=True)


# Entry point implemented in tracebackEngine/investigation/runner.py:
#
#   async def investigate(
#       investigationId: str,
#       incident: IncidentRecord,
#       source: TelemetrySource,
#       llm: LlmProvider,
#       sink: EventSink,
#       checkpoints: CheckpointStore,
#       budget: InvestigationBudget,
#       config: EngineConfig | None = None,   # ablation switches, thresholds
#   ) -> InvestigationState
#
# It resumes from checkpoints.load(investigationId) when present, checkpoints after every
# step, checks sink.isCancelled() between steps, never raises for model/tool failures
# (it degrades to abstention), and returns the final state with `diagnosis` set.
#
# Incident detection, implemented in tracebackEngine/anomalies/detection.py:
#
#   async def detectIncidents(source: TelemetrySource, window: TimeWindow, config: DetectionConfig | None = None)
#       -> list[IncidentRecord]
#
# Report building, implemented in tracebackEngine/reporting/builder.py:
#
#   def buildReport(incident: IncidentRecord, state: InvestigationState) -> IncidentReport
#   def renderMarkdown(report: IncidentReport) -> str
#
# LLM provider factory, tracebackEngine/inference/factory.py:
#
#   def buildProvider(settings: InferenceSettings) -> LlmProvider    # "ollama" | "mock"
