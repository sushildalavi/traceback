"""Baselines without a language model: (1) anomaly ranking only, (3) anomaly + graph ranking."""

from __future__ import annotations

from evaluations.baselines.common import CaseOutcome, anomalyScores, orderByScore
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.investigation.config import EngineConfig
from tracebackEngine.investigation.ranker import rankCandidates


def statisticalOnly(caseId: str, ws: Workspace) -> CaseOutcome:
    return CaseOutcome(caseId=caseId, method="statisticalAnomalyRanking", ranking=orderByScore(anomalyScores(ws)))


def statisticalGraph(caseId: str, ws: Workspace, config: EngineConfig | None = None) -> CaseOutcome:
    cfg = config or EngineConfig()
    ranking = rankCandidates(ws, cfg.weights, useGraph=True)
    return CaseOutcome(caseId=caseId, method="statisticalGraphRanking", ranking=[c.service for c in ranking])
