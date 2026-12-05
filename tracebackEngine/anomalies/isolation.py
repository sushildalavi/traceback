"""Multivariate anomaly detection per service: IsolationForest trained on the healthy window only."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from tracebackEngine.anomalies.config import DetectionConfig
from tracebackEngine.anomalies.scoring import categorizeMetric
from tracebackEngine.anomalies.signals import alignedMatrix
from tracebackEngine.schemas import MetricSeries, TimeWindow


@dataclass
class ForestAssessment:
    service: str
    anomalousFraction: float = 0.0
    isAnomalous: bool = False
    onset: float | None = None
    end: float | None = None
    features: list[str] | None = None
    limitation: str | None = None


def _longestRun(mask: np.ndarray) -> tuple[int, int]:
    best = (0, -1)
    start = None
    for i, flag in enumerate([*mask.tolist(), False]):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if i - start > best[0]:
                best = (i - start, start)
            start = None
    return best


def assessService(
    service: str,
    series: list[MetricSeries],
    baseline: TimeWindow,
    test: TimeWindow,
    config: DetectionConfig,
) -> ForestAssessment:
    # Traffic volume is excluded: a legitimate load spike is multivariate-unusual by construction
    # and must not be reported as a fault.
    usable = [s for s in series if categorizeMetric(s.metric) != "traffic"]
    result = ForestAssessment(service=service)
    if len(usable) < 2:
        result.limitation = "fewer than two non-traffic metrics"
        return result
    both = TimeWindow.fromEpoch(baseline.startEpoch, test.endEpoch)
    times, matrix, names = alignedMatrix(usable, both, config.bucketSeconds)
    result.features = names
    inBaseline = times < baseline.endEpoch
    if int(inBaseline.sum()) < config.forestMinSamples:
        result.limitation = f"only {int(inBaseline.sum())} healthy samples; need {config.forestMinSamples}"
        return result
    testRows = ~inBaseline
    if int(testRows.sum()) < config.minTestPoints:
        result.limitation = "too few incident-window samples"
        return result

    from sklearn.ensemble import IsolationForest  # imported here: it adds about a second to every process start

    forest = IsolationForest(n_estimators=200, random_state=0, contamination="auto")
    forest.fit(matrix[inBaseline])
    baselineScores = forest.score_samples(matrix[inBaseline])
    threshold = float(np.quantile(baselineScores, config.forestQuantile)) - config.forestMargin
    flagged = forest.score_samples(matrix[testRows]) < threshold
    testTimes = times[testRows]
    length, start = _longestRun(flagged)
    result.anomalousFraction = float(flagged.mean())
    if length >= config.minConsecutive and result.anomalousFraction >= config.forestMinFraction:
        result.isAnomalous = True
        result.onset = float(testTimes[start])
        result.end = float(testTimes[start + length - 1])
    return result
