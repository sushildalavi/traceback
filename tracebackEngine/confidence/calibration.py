from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from sklearn.linear_model import LogisticRegression

from tracebackEngine.confidence.features import FEATURE_NAMES


def brierScore(probabilities: Sequence[float] | np.ndarray, outcomes: Sequence[int]) -> float:
    p, y = np.asarray(probabilities, float), np.asarray(outcomes, float)
    return float(np.mean((p - y) ** 2))


def expectedCalibrationError(
    probabilities: Sequence[float] | np.ndarray, outcomes: Sequence[int], bins: int = 10
) -> float:
    p, y = np.asarray(probabilities, float), np.asarray(outcomes, float)
    if p.size == 0:
        return 0.0
    edges = np.linspace(0.0, 1.0, bins + 1)
    index = np.clip(np.digitize(p, edges[1:-1]), 0, bins - 1)
    total = 0.0
    for b in range(bins):
        mask = index == b
        if mask.any():
            total += mask.sum() / p.size * abs(p[mask].mean() - y[mask].mean())
    return float(total)


def riskCoverageCurve(confidence: Sequence[float] | np.ndarray, correct: Sequence[int]) -> list[tuple[float, float]]:
    """Answer the most confident cases first; at each prefix report (coverage, error rate)."""
    c, y = np.asarray(confidence, float), np.asarray(correct, float)
    if c.size == 0:
        return []
    order = np.argsort(-c, kind="stable")
    errors = np.cumsum(1.0 - y[order])
    n = np.arange(1, c.size + 1)
    return [(float(k / c.size), float(e / k)) for k, e in zip(n, errors, strict=True)]


def selectiveAccuracy(confidence: Sequence[float] | np.ndarray, correct: Sequence[int], coverage: float) -> float:
    """Accuracy over the top `coverage` fraction of cases ranked by confidence."""
    c, y = np.asarray(confidence, float), np.asarray(correct, float)
    if c.size == 0:
        return 0.0
    keep = max(1, int(round(coverage * c.size)))
    order = np.argsort(-c, kind="stable")[:keep]
    return float(y[order].mean())


def areaUnderRiskCoverage(confidence: Sequence[float] | np.ndarray, correct: Sequence[int]) -> float:
    curve = riskCoverageCurve(confidence, correct)
    return float(np.mean([risk for _, risk in curve])) if curve else 0.0


def splitTrainValTest(
    labels: Sequence[int], fractions: tuple[float, float, float] = (0.6, 0.2, 0.2), seed: int = 0
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Disjoint stratified index sets. Calibrator fitting uses train, hyperparameter choice uses
    validation, and reported metrics come from the untouched test set."""
    y = np.asarray(labels)
    rng = np.random.default_rng(seed)
    train: list[int] = []
    val: list[int] = []
    test: list[int] = []
    for cls in np.unique(y):
        idx = rng.permutation(np.flatnonzero(y == cls))
        a = int(round(fractions[0] * idx.size))
        b = a + int(round(fractions[1] * idx.size))
        train += idx[:a].tolist()
        val += idx[a:b].tolist()
        test += idx[b:].tolist()
    return np.array(sorted(train)), np.array(sorted(val)), np.array(sorted(test))


@dataclass
class LogisticCalibrator:
    model: LogisticRegression
    featureNames: tuple[str, ...] = FEATURE_NAMES

    def predictProba(self, vector: Sequence[float] | np.ndarray) -> float:
        return float(self.model.predict_proba(np.asarray(vector, float).reshape(1, -1))[0, 1])

    def predictMany(self, matrix: np.ndarray) -> np.ndarray:
        return self.model.predict_proba(matrix)[:, 1]


@dataclass
class CalibrationReport:
    trainSize: int
    validationSize: int
    testSize: int
    regularization: float
    validationBrier: float
    testBrier: float
    testEce: float


def fitCalibrator(
    features: np.ndarray, outcomes: Sequence[int], seed: int = 0, grid: Sequence[float] | np.ndarray = (0.1, 1.0, 10.0)
) -> tuple[LogisticCalibrator, CalibrationReport]:
    """Fit on train, pick regularization on validation, report on test."""
    y = np.asarray(outcomes)
    train, val, test = splitTrainValTest(y.tolist(), seed=seed)
    if len(np.unique(y[train])) < 2:
        raise ValueError("training split needs both correct and incorrect outcomes")
    best: tuple[float, float, LogisticRegression] | None = None
    for c in grid:
        model = LogisticRegression(C=c, max_iter=1000).fit(features[train], y[train])
        loss = brierScore(model.predict_proba(features[val])[:, 1], y[val]) if val.size else 0.0
        if best is None or loss < best[0]:
            best = (loss, c, model)
    assert best is not None
    loss, c, model = best
    calibrator = LogisticCalibrator(model)
    testP = calibrator.predictMany(features[test]) if test.size else np.array([])
    report = CalibrationReport(
        trainSize=int(train.size),
        validationSize=int(val.size),
        testSize=int(test.size),
        regularization=c,
        validationBrier=loss,
        testBrier=brierScore(testP, y[test]) if test.size else float("nan"),
        testEce=expectedCalibrationError(testP, y[test]) if test.size else float("nan"),
    )
    return calibrator, report
