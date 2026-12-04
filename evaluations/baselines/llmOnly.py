"""Baseline (2): the language model sees one fixed telemetry summary and answers in a single call.

The summary has a fixed format and size for every case: the same anomaly table the statistical
baseline uses, no tools, no iteration, no verification. It uses the same provider as the engine.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from evaluations.baselines.common import CaseOutcome
from tracebackEngine.contracts import LlmError, LlmProvider
from tracebackEngine.diagnosticTools.workspace import Workspace

TOP_SERIES = 25
SYSTEM = (
    "You are diagnosing a microservice incident. You are given a table of the most anomalous metrics and the "
    "list of services. Name the services most likely to be the root cause, most likely first. "
    "Only use service names from the list. Reply with JSON only."
)


class LlmOnlyAnswer(BaseModel):
    rankedServices: list[str] = Field(min_length=1, max_length=5)
    mechanism: str = Field(max_length=300)


def telemetrySummary(ws: Workspace) -> str:
    anomalous = sorted((a for a in ws.assessments if a.isAnomalous), key=lambda a: -a.score)[:TOP_SERIES]
    lines = [
        f"- {a.service}: {a.metric} median {a.baselineMedian:.4g} -> {a.runMedian:.4g} "
        f"(robust z {a.score:.1f}, {a.category})"
        for a in anomalous
    ]
    return (
        f"Services: {', '.join(sorted(ws.services))}\n"
        f"Most anomalous metrics after the incident start (baseline -> incident):\n"
        + ("\n".join(lines) if lines else "- none above threshold")
    )


async def llmOnly(
    caseId: str, ws: Workspace, llm: LlmProvider, *, maxGeneratedTokens: int = 256, timeoutSeconds: float = 180.0
) -> CaseOutcome:
    try:
        result = await llm.generateStructured(
            SYSTEM,
            telemetrySummary(ws),
            LlmOnlyAnswer,
            maxGeneratedTokens=maxGeneratedTokens,
            timeoutSeconds=timeoutSeconds,
        )
    except LlmError as exc:
        return CaseOutcome(caseId=caseId, method="llmOnly", error=f"{type(exc).__name__}: {exc}")
    answer: LlmOnlyAnswer = result.parsed
    known = set(ws.services)
    ranking = [s for s in dict.fromkeys(answer.rankedServices) if s in known]
    return CaseOutcome(
        caseId=caseId,
        method="llmOnly",
        ranking=ranking,
        mechanism=answer.mechanism,
        promptTokens=result.usage.promptTokens,
        generatedTokens=result.usage.generatedTokens,
    )
