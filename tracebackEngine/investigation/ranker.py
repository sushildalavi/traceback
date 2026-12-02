from __future__ import annotations

from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.investigation.config import DEFAULT_WEIGHTS
from tracebackEngine.investigation.features import CandidateFeatures, extractFeatures
from tracebackEngine.schemas import CandidateScore, Hypothesis

SUPPORT_BONUS = 0.1
SUPPORT_CAP = 0.5
CONTRADICTION_PENALTY = 0.4
CONTRADICTION_CAP = 1.6


def scoreCandidates(features: list[CandidateFeatures], weights: dict[str, float] | None = None) -> list[CandidateScore]:
    """Weighted sum of interpretable features. The result orders candidates; it is not a probability.

    Every feature's weighted contribution is stored so the ranking can be audited.
    """
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    scored: list[tuple[float, CandidateFeatures, dict[str, float]]] = []
    for f in features:
        contributions = {name: round(w.get(name, 0.0) * value, 6) for name, value in f.values.items()}
        scored.append((sum(contributions.values()), f, contributions))
    scored.sort(key=lambda x: (-x[0], x[1].service))
    out = []
    for rank, (score, f, contributions) in enumerate(scored, 1):
        top = sorted(contributions.items(), key=lambda kv: -abs(kv[1]))[:3]
        rationale = [f"{name} contributes {value:+.2f}" for name, value in top if value]
        rationale += [f.notes[k] for k in f.notes if contributions.get(k)]
        out.append(
            CandidateScore(
                service=f.service,
                score=round(score, 6),
                rank=rank,
                featureContributions=contributions,
                rationale=rationale,
            )
        )
    return out


def rankCandidates(
    ws: Workspace, weights: dict[str, float] | None = None, useGraph: bool = True
) -> list[CandidateScore]:
    return scoreCandidates(extractFeatures(ws, useGraph), weights)


def adjustForEvidence(ranking: list[CandidateScore], hypotheses: list[Hypothesis]) -> list[CandidateScore]:
    """Fold investigation evidence into the ranking: supporting records add a small bonus,
    contradicting records a larger penalty, so a single solid contradiction can reorder candidates."""
    support: dict[str, set[str]] = {}
    contra: dict[str, set[str]] = {}
    for h in hypotheses:
        support.setdefault(h.service, set()).update(h.supportingEvidenceIds)
        contra.setdefault(h.service, set()).update(h.contradictingEvidenceIds)
    adjusted = []
    for c in ranking:
        bonus = min(SUPPORT_CAP, SUPPORT_BONUS * len(support.get(c.service, ())))
        penalty = min(CONTRADICTION_CAP, CONTRADICTION_PENALTY * len(contra.get(c.service, ())))
        contributions = dict(c.featureContributions)
        if bonus:
            contributions["toolSupport"] = round(bonus, 6)
        if penalty:
            contributions["toolContradiction"] = round(-penalty, 6)
        adjusted.append((c.score + bonus - penalty, c, contributions))
    adjusted.sort(key=lambda x: (-x[0], x[1].service))
    result = []
    for rank, (score, c, contributions) in enumerate(adjusted, 1):
        rationale = list(c.rationale)
        if "toolContradiction" in contributions:
            rationale.append("investigation found contradicting evidence")
        result.append(
            c.model_copy(
                update={
                    "score": round(score, 6),
                    "rank": rank,
                    "featureContributions": contributions,
                    "rationale": rationale,
                }
            )
        )
    return result
