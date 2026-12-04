"""The Traceback engine (and its ablations) as an evaluated method."""

from __future__ import annotations

from evaluations.baselines.common import CaseOutcome
from tracebackEngine.contracts import InMemoryCheckpointStore, InMemoryEventSink, LlmProvider
from tracebackEngine.investigation import EngineConfig, investigate
from tracebackEngine.schemas import IncidentRecord, InvestigationBudget, VerificationVerdict
from tracebackEngine.telemetry import TelemetrySource


async def runEngine(
    method: str,
    incident: IncidentRecord,
    source: TelemetrySource,
    llm: LlmProvider,
    config: EngineConfig,
    budget: InvestigationBudget,
) -> CaseOutcome:
    sink, checkpoints = InMemoryEventSink(f"{method}-{incident.incidentId}"), InMemoryCheckpointStore()
    state = await investigate(sink.investigationId, incident, source, llm, sink, checkpoints, budget, config)
    diagnosis = state.diagnosis
    if diagnosis is None:
        return CaseOutcome(
            caseId=incident.incidentId, method=method, abstained=True, error=f"stage {state.stage.value}"
        )
    ranked = [c.service for c in diagnosis.ranking]
    if diagnosis.rootCauseService:
        ranked = [diagnosis.rootCauseService, *[s for s in ranked if s != diagnosis.rootCauseService]]
    return CaseOutcome(
        caseId=incident.incidentId,
        method=method,
        ranking=ranked,
        abstained=diagnosis.outcome == "abstained",
        calibratedProbability=diagnosis.calibratedProbability,
        confidenceFactors=diagnosis.confidenceFactors,
        claimsTotal=len(diagnosis.claims),
        claimsSupported=sum(c.verdict == VerificationVerdict.supported for c in diagnosis.claims),
        mechanism=diagnosis.mechanism,
        promptTokens=state.usage.promptTokens,
        generatedTokens=state.usage.generatedTokens,
        error=state.usage.exhaustedReason,
    )
