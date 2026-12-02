"""Robust (median/MAD) anomaly scoring of one metric series against a healthy baseline."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from tracebackEngine.anomalies.changePoints import detectChangePoints
from tracebackEngine.anomalies.config import DetectionConfig

_MAD_TO_SIGMA = 1.4826
_UPWARD_ONLY = {"latency", "errors", "saturation", "other"}
SYMPTOM_CATEGORIES = ("latency", "errors", "saturation", "other")
_CATEGORY_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("errors", ("error", "fail", "5xx", "exception", "fault")),
    ("latency", ("latency", "duration", "p95", "p99", "p50", "responsetime", "response_time", "rtt")),
    ("saturation", ("cpu", "memory", "mem", "queue", "pool", "saturation", "utilization", "thread", "disk", "conn")),
    ("traffic", ("request", "rate", "throughput", "qps", "rps", "count", "load")),
)


def categorizeMetric(metric: str) -> str:
    name = metric.lower()
    for category, hints in _CATEGORY_HINTS:
        if any(h in name for h in hints):
            return category
    return "other"


@dataclass(frozen=True)
class BaselineStats:
    median: float
    scale: float
    count: int


def baselineStats(values: np.ndarray, config: DetectionConfig) -> BaselineStats:
    median = float(np.median(values))
    mad = float(np.median(np.abs(values - median)))
    # Zero MAD (constant or quantized baseline) would make any deviation infinite; floor the
    # scale relative to the level so scores stay finite and comparable.
    scale = max(_MAD_TO_SIGMA * mad, config.relativeScaleFloor * abs(median), config.absoluteScaleFloor)
    return BaselineStats(median=median, scale=scale, count=int(values.size))


@dataclass
class SeriesAssessment:
    service: str
    metric: str
    category: str
    score: float = 0.0  # largest sustained robust z (every point of the run is at least this)
    isAnomalous: bool = False
    isSymptom: bool = False
    onset: float | None = None
    end: float | None = None
    baselineMedian: float | None = None
    peakValue: float | None = None
    runMedian: float | None = None
    changePointTime: float | None = None
    baselinePoints: int = 0
    testPoints: int = 0
    limitations: list[str] = field(default_factory=list)


def _sustainedScore(bad: np.ndarray, k: int) -> tuple[float, int]:
    if bad.size < k:
        return 0.0, -1
    windows = np.lib.stride_tricks.sliding_window_view(bad, k).min(axis=1)
    index = int(np.argmax(windows))
    return float(windows[index]), index


def assessSeries(
    service: str,
    metric: str,
    timestamps: list[float],
    values: list[float],
    baselineEnd: float,
    config: DetectionConfig,
    baselineStart: float | None = None,
) -> SeriesAssessment:
    category = categorizeMetric(metric)
    result = SeriesAssessment(service, metric, category, isSymptom=category in SYMPTOM_CATEGORIES)
    t = np.asarray(timestamps, dtype=float)
    v = np.asarray(values, dtype=float)
    inBaseline = (t < baselineEnd) & (t >= (baselineStart if baselineStart is not None else -np.inf))
    inTest = t >= baselineEnd
    result.baselinePoints, result.testPoints = int(inBaseline.sum()), int(inTest.sum())
    if result.baselinePoints < config.minBaselinePoints:
        result.limitations.append(f"baseline has {result.baselinePoints} points; need {config.minBaselinePoints}")
        return result
    if result.testPoints < config.minTestPoints:
        result.limitations.append(f"incident window has {result.testPoints} points; need {config.minTestPoints}")
        return result

    stats = baselineStats(v[inBaseline], config)
    result.baselineMedian = stats.median
    tt, tv = t[inTest], v[inTest]
    z = (tv - stats.median) / stats.scale
    bad = z if category in _UPWARD_ONLY else np.abs(z)
    score, start = _sustainedScore(bad, config.minConsecutive)
    result.score = min(max(score, 0.0), 50.0)
    peakIndex = int(np.argmax(bad))
    result.peakValue = float(tv[peakIndex])
    if start < 0 or score < config.zThreshold:
        return result

    runIdx = np.flatnonzero(bad >= config.zThreshold)
    runMedian = float(np.median(tv[runIdx]))
    delta = abs(runMedian - stats.median)
    needed = max(config.minRelativeChange * abs(stats.median), config.minAbsoluteChange.get(category, 0.0))
    result.runMedian = runMedian
    if delta < needed:
        result.limitations.append("deviation is statistically large but below the minimum effect size")
        return result

    result.isAnomalous = True
    result.onset = float(tt[start])
    result.end = float(tt[runIdx[-1]])
    if config.useChangePoints:
        result.changePointTime = _refineOnset(
            t[inBaseline | inTest], v[inBaseline | inTest], stats, result.onset, config
        )
        if result.changePointTime is not None:
            result.onset = result.changePointTime
    return result


def _refineOnset(
    t: np.ndarray, v: np.ndarray, stats: BaselineStats, onset: float, config: DetectionConfig
) -> float | None:
    standardized = (v - stats.median) / stats.scale
    breakpoints = detectChangePoints(standardized, config.changePointPenalty)
    if not breakpoints:
        return None
    # Only trust a change point close to where the sustained deviation began; otherwise it
    # describes some other shift in the series.
    step = float(np.median(np.diff(t))) if t.size > 1 else 0.0
    candidates = [float(t[i]) for i in breakpoints if i < t.size and abs(t[i] - onset) <= 3 * step + 1e-9]
    if not candidates:
        return None
    return min(candidates, key=lambda c: abs(c - onset))
