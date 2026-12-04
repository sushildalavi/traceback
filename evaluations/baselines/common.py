from __future__ import annotations

from pydantic import BaseModel

from tracebackEngine.diagnosticTools.workspace import Workspace


class CaseOutcome(BaseModel):
    """What one method produced for one case. Labels are never stored here."""

    caseId: str
    method: str
    ranking: list[str] = []
    abstained: bool = False
    calibratedProbability: float | None = None
    confidenceFactors: dict[str, float] = {}
    claimsTotal: int = 0
    claimsSupported: int = 0
    mechanism: str | None = None
    promptTokens: int = 0
    generatedTokens: int = 0
    latencySeconds: float = 0.0
    peakRssMb: float = 0.0
    cpuSeconds: float = 0.0
    error: str | None = None


def anomalyScores(ws: Workspace) -> dict[str, float]:
    """Largest robust anomaly score among each service's anomalous series (0 when none)."""
    scores = {s: 0.0 for s in ws.services}
    for a in ws.assessments:
        if a.isAnomalous:
            scores[a.service] = max(scores.get(a.service, 0.0), float(a.score))
    return scores


def orderByScore(scores: dict[str, float]) -> list[str]:
    return [s for s, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))]
