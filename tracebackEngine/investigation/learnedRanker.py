"""A learned alternative to the weighted heuristic ranker.

It consumes exactly the per-candidate feature vectors produced by features.extractFeatures and fits an
L2-regularised logistic regression (candidate is the gold service or not). The score is the sum of
coefficient * feature (the intercept is dropped because it is constant across candidates), so each
CandidateScore carries auditable per-feature contributions just like the heuristic. Scores order
candidates; they are not probabilities.

Callers fit on a TRAIN split only. The gold label enters fitting solely as the target; features are
validated so no label-bearing field can be smuggled in.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression

from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.investigation.config import DEFAULT_WEIGHTS
from tracebackEngine.investigation.features import extractFeatures
from tracebackEngine.schemas import CandidateScore, Model

FEATURE_NAMES: tuple[str, ...] = tuple(DEFAULT_WEIGHTS)
MIN_LABELED_CASES = 12
FORMAT_VERSION = 1


class LabeledCase(Model):
    features: dict[str, dict[str, float]]  # candidate service -> feature name -> value
    goldService: str  # training target only; never part of `features`


class LearnedRankerError(ValueError):
    pass


def caseFeatures(ws: Workspace, useGraph: bool = True) -> dict[str, dict[str, float]]:
    """Feature vectors for every candidate of an incident (the same ones the heuristic ranker scores)."""
    return {f.service: dict(f.values) for f in extractFeatures(ws, useGraph)}


def labeledCase(ws: Workspace, goldService: str, useGraph: bool = True) -> LabeledCase:
    return LabeledCase(features=caseFeatures(ws, useGraph), goldService=goldService)


def validateFeatures(features: Mapping[str, Mapping[str, float]], goldService: str | None = None) -> None:
    """Reject unknown feature names, non-finite values, and any feature named like a service or the gold label."""
    services = set(features)
    for service, values in features.items():
        for name, value in values.items():
            if name not in FEATURE_NAMES:
                raise LearnedRankerError(f"unknown feature {name!r} for {service}; allowed: {', '.join(FEATURE_NAMES)}")
            if name in services or (goldService is not None and name == goldService):
                raise LearnedRankerError(f"feature name {name!r} equals a service or gold label (leakage)")
            if not np.isfinite(value):
                raise LearnedRankerError(f"non-finite value for {service}.{name}")


def featureMatrix(
    cases: list[LabeledCase],
) -> tuple[np.ndarray, np.ndarray, list[tuple[int, str]]]:
    """Stack candidates of all cases whose gold service is among the candidates.

    Returns (X, y, index) where index[i] = (case position, candidate service). Cases whose gold service
    is not a candidate carry no usable ranking signal and are skipped.
    """
    rows: list[list[float]] = []
    labels: list[int] = []
    index: list[tuple[int, str]] = []
    for position, case in enumerate(cases):
        validateFeatures(case.features, case.goldService)
        if case.goldService not in case.features:
            continue
        for service, values in sorted(case.features.items()):
            rows.append([float(values.get(n, 0.0)) for n in FEATURE_NAMES])
            labels.append(int(service == case.goldService))
            index.append((position, service))
    return np.asarray(rows, dtype=float).reshape(len(rows), len(FEATURE_NAMES)), np.asarray(labels), index


class LearnedRanker:
    def __init__(self, coefficients: dict[str, float], intercept: float, trainedCases: int, regularization: float):
        self.coefficients = coefficients
        self.intercept = intercept
        self.trainedCases = trainedCases
        self.regularization = regularization

    def rank(self, featuresByService: Mapping[str, Mapping[str, float]]) -> list[CandidateScore]:
        validateFeatures(featuresByService)
        scored = []
        for service, values in featuresByService.items():
            contributions = {n: round(self.coefficients[n] * float(values.get(n, 0.0)), 6) for n in FEATURE_NAMES}
            scored.append((sum(contributions.values()), service, contributions))
        scored.sort(key=lambda x: (-x[0], x[1]))
        out = []
        for rank, (score, service, contributions) in enumerate(scored, 1):
            top = sorted(contributions.items(), key=lambda kv: -abs(kv[1]))[:3]
            out.append(
                CandidateScore(
                    service=service,
                    score=round(score, 6),
                    rank=rank,
                    featureContributions=contributions,
                    rationale=[f"{n} contributes {v:+.2f} (learned)" for n, v in top if v],
                )
            )
        return out

    def save(self, path: Path) -> None:
        payload = {
            "version": FORMAT_VERSION,
            "featureNames": list(FEATURE_NAMES),
            "coefficients": self.coefficients,
            "intercept": self.intercept,
            "trainedCases": self.trainedCases,
            "regularization": self.regularization,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2))

    @classmethod
    def load(cls, path: Path) -> LearnedRanker:
        data = json.loads(path.read_text())
        if data.get("version") != FORMAT_VERSION or data.get("featureNames") != list(FEATURE_NAMES):
            raise LearnedRankerError("saved ranker does not match the current feature set; refit it")
        return cls(
            {n: float(data["coefficients"][n]) for n in FEATURE_NAMES},
            float(data["intercept"]),
            int(data["trainedCases"]),
            float(data["regularization"]),
        )


def fitLearnedRanker(examples: list[LabeledCase], regularization: float = 1.0) -> LearnedRanker:
    """Fit on labeled cases (pass the TRAIN split only). Refuses to fit on too little data."""
    X, y, index = featureMatrix(examples)
    usable = len({position for position, _ in index})
    if usable < MIN_LABELED_CASES:
        raise LearnedRankerError(
            f"need at least {MIN_LABELED_CASES} labeled cases whose gold service is among the candidates, got "
            f"{usable} of {len(examples)}; a ranker fitted on fewer would memorise them instead of generalising"
        )
    if y.sum() == 0 or y.sum() == y.size:
        raise LearnedRankerError("training data needs both gold and non-gold candidates")
    model = LogisticRegression(C=regularization, class_weight="balanced", max_iter=2000).fit(X, y)
    return LearnedRanker(
        {n: float(c) for n, c in zip(FEATURE_NAMES, model.coef_[0], strict=True)},
        float(model.intercept_[0]),
        usable,
        regularization,
    )
