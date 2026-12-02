from __future__ import annotations

import math
from dataclasses import dataclass

from tracebackEngine.schemas import ConfidenceLevel, EvidenceRecord, Model

FEATURE_NAMES = (
    "independentSources",
    "verifiedFraction",
    "rankingMargin",
    "anomalyStrength",
    "temporalConsistency",
    "contradictionLoad",
    "missingTelemetry",
    "completeness",
)
_WEIGHTS = {
    "independentSources": 0.25,
    "verifiedFraction": 0.25,
    "rankingMargin": 0.20,
    "anomalyStrength": 0.10,
    "temporalConsistency": 0.10,
    "completeness": 0.10,
    "contradictionLoad": -0.30,
}
_LEVEL_FLOORS = ((0.75, ConfidenceLevel.high), (0.50, ConfidenceLevel.medium), (0.30, ConfidenceLevel.low))
_ORDER = [ConfidenceLevel.none, ConfidenceLevel.low, ConfidenceLevel.medium, ConfidenceLevel.high]


class ConfidenceFeatures(Model):
    independentSources: float = 0.0  # distinct evidence source types supporting the selection, scaled to 0..1
    verifiedFraction: float = 0.0  # share of claims that survived verification as supported
    rankingMargin: float = 0.0  # relative gap between the top two ranking scores
    anomalyStrength: float = 0.0
    temporalConsistency: float = 0.5  # 1 when the selected service deviated first
    contradictionLoad: float = 0.0  # contradicting / (supporting + contradicting) evidence
    missingTelemetry: float = 0.0  # fraction of metrics/traces/logs unavailable
    completeness: float = 1.0
    supportedClaims: int = 0
    degraded: bool = False  # language model unavailable; statistical ranking only

    def vector(self) -> list[float]:
        return [float(getattr(self, n)) for n in FEATURE_NAMES]


@dataclass
class ConfidenceAssessment:
    level: ConfidenceLevel
    composite: float  # interpretable weighted sum, NOT a probability
    factors: dict[str, float]
    caps: list[str]
    calibratedProbability: float | None = None


def sourceDiversity(evidence: list[EvidenceRecord]) -> float:
    kinds = {e.sourceType for e in evidence if e.attributes.get("finding") == "anomalous"}
    return min(len(kinds), 4) / 4.0


def rankingMargin(scores: list[float]) -> float:
    if len(scores) < 2:
        return 1.0 if scores and scores[0] > 0 else 0.0
    top, second = scores[0], scores[1]
    return max(0.0, min(1.0, (top - second) / top)) if top > 0 else 0.0


def anomalyStrength(maxRobustScore: float) -> float:
    return math.tanh(maxRobustScore / 10.0)


def assessConfidence(features: ConfidenceFeatures, calibrator: object | None = None) -> ConfidenceAssessment:
    factors = {n: float(getattr(features, n)) for n in FEATURE_NAMES}
    composite = sum(w * factors[n] for n, w in _WEIGHTS.items())
    level = next((lvl for floor, lvl in _LEVEL_FLOORS if composite >= floor), ConfidenceLevel.none)
    caps: list[str] = []

    def cap(maximum: ConfidenceLevel, reason: str) -> None:
        nonlocal level
        if _ORDER.index(level) > _ORDER.index(maximum):
            level = maximum
            caps.append(reason)

    if features.supportedClaims == 0:
        cap(ConfidenceLevel.none, "no claim was verified as supported")
    if features.independentSources <= 0.25:
        cap(ConfidenceLevel.medium, "supported by a single kind of evidence")
    if features.contradictionLoad > 0.3:
        cap(ConfidenceLevel.low, "substantial contradicting evidence")
    if features.missingTelemetry >= 0.6:
        cap(ConfidenceLevel.low, "most telemetry types are missing")
    if features.degraded:
        cap(ConfidenceLevel.low, "language model unavailable; statistical ranking only")

    probability = None
    predict = getattr(calibrator, "predictProba", None)
    if predict is not None:
        probability = float(predict(features.vector()))
    return ConfidenceAssessment(level, composite, factors, caps, probability)
