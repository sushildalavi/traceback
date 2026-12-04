"""Scoring for root-cause rankings, evidence, abstention and calibration.

Calibration scores come from tracebackEngine.confidence so the benchmark and the product share one
implementation. Everything here is pure; nothing reads labels from disk.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

import numpy as np

from tracebackEngine.confidence import brierScore, expectedCalibrationError


def rankOf(ranking: Sequence[str], gold: str) -> int | None:
    """1-based rank of the gold service, or None when it is not in the ranking."""
    for index, service in enumerate(ranking, start=1):
        if service == gold:
            return index
    return None


def topK(ranks: Sequence[int | None], k: int) -> list[float]:
    return [1.0 if r is not None and r <= k else 0.0 for r in ranks]


def reciprocalRanks(ranks: Sequence[int | None]) -> list[float]:
    return [1.0 / r if r is not None else 0.0 for r in ranks]


def mean(values: Sequence[float]) -> float | None:
    return float(np.mean(values)) if len(values) else None


def bootstrapInterval(
    values: Sequence[float],
    statistic: Callable[[np.ndarray], float] = np.mean,
    *,
    resamples: int = 2000,
    confidence: float = 0.95,
    seed: int = 0,
) -> tuple[float, float] | None:
    """Percentile bootstrap over cases. None when there is nothing to resample."""
    data = np.asarray(values, float)
    if data.size == 0:
        return None
    rng = np.random.default_rng(seed)
    stats = np.array([statistic(rng.choice(data, size=data.size, replace=True)) for _ in range(resamples)])
    tail = (1.0 - confidence) / 2.0
    return float(np.quantile(stats, tail)), float(np.quantile(stats, 1.0 - tail))


def percentile(values: Sequence[float], q: float) -> float | None:
    return float(np.percentile(values, q)) if len(values) else None


def evidencePrecision(supported: int, total: int) -> float | None:
    """Share of claims that verification confirmed as supported by the cited evidence."""
    return supported / total if total else None


def selectiveAccuracy(correct: Sequence[bool], abstained: Sequence[bool]) -> float | None:
    """Accuracy over the cases the system chose to answer; None when it abstained on all of them."""
    answered = [c for c, a in zip(correct, abstained, strict=True) if not a]
    return float(np.mean(answered)) if answered else None


def calibrationScores(probabilities: Sequence[float], correct: Sequence[bool]) -> tuple[float, float] | None:
    """(Brier, ECE) over cases that carry a calibrated probability."""
    if not len(probabilities):
        return None
    outcomes = [int(c) for c in correct]
    return brierScore(probabilities, outcomes), expectedCalibrationError(probabilities, outcomes)
