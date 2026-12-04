import numpy as np
import pytest

from tests.investigation.syntheticTelemetry import (
    DURATION,
    T0,
    Fault,
    Scenario,
    Spike,
    makeSynthetic,
)
from tracebackEngine.anomalies import DetectionConfig, assessSeries, categorizeMetric, detectIncidents
from tracebackEngine.anomalies.changePoints import detectChangePoints
from tracebackEngine.anomalies.scoring import baselineStats


def series(values, step=15.0):
    return [i * step for i in range(len(values))], list(values)


def assess(values, baselineCount, metric="latencyP95Ms", config=None):
    t, v = series(values)
    return assessSeries("svc", metric, t, v, baselineCount * 15.0, config or DetectionConfig())


def test_categorizeMetric():
    assert categorizeMetric("errorRate") == "errors"
    assert categorizeMetric("latencyP95Ms") == "latency"
    assert categorizeMetric("cpuUtilization") == "saturation"
    assert categorizeMetric("requestRate") == "traffic"
    assert categorizeMetric("spanErrorRate") == "errors"


def test_zeroMadBaselineStaysFinite():
    rng = np.random.default_rng(0)
    base = [100.0] * 20
    a = assess(base + [100.0] * 10, 20)
    assert not a.isAnomalous and np.isfinite(a.score)
    b = assess(base + [400.0] * 10, 20)
    assert b.isAnomalous and np.isfinite(b.score)
    assert rng is not None


def test_constantZeroErrorBaselineNeedsEffectSize():
    tiny = assess([0.0] * 20 + [0.001] * 10, 20, metric="errorRate")
    big = assess([0.0] * 20 + [0.2] * 10, 20, metric="errorRate")
    assert not tiny.isAnomalous
    assert big.isAnomalous


def test_shortBaselineAndSparseTestReported():
    short = assess([1.0] * 4 + [50.0] * 10, 4)
    assert not short.isAnomalous and short.limitations
    sparse = assess([1.0] * 20 + [50.0] * 2, 20)
    assert not sparse.isAnomalous and sparse.limitations


def test_singleSpikeIsNotSustained():
    rng = np.random.default_rng(1)
    base = list(100 + rng.normal(0, 3, 30))
    test = list(100 + rng.normal(0, 3, 12))
    test[5] = 900
    assert not assess(base + test, 30).isAnomalous


def test_sustainedShiftDetectedWithOnset():
    rng = np.random.default_rng(2)
    base = list(100 + rng.normal(0, 3, 30))
    test = list(100 + rng.normal(0, 3, 6)) + list(300 + rng.normal(0, 3, 10))
    a = assess(base + test, 30)
    assert a.isAnomalous
    assert abs(a.onset - (30 + 6) * 15.0) <= 45


def test_trafficOnlyIsNotSymptom():
    a = assess([20.0] * 20 + [60.0] * 10, 20, metric="requestRate")
    assert not a.isSymptom


def test_changePoints():
    rng = np.random.default_rng(3)
    x = np.concatenate([rng.normal(0, 1, 40), rng.normal(8, 1, 40)])
    cps = detectChangePoints(x)
    assert any(abs(c - 40) <= 2 for c in cps)
    assert detectChangePoints(rng.normal(0, 1, 80)) == []
    assert detectChangePoints(np.array([1.0, 2.0])) == []


def test_baselineStatsMadZero():
    s = baselineStats(np.array([5.0] * 10), DetectionConfig())
    assert s.median == 5.0 and s.scale > 0


async def test_healthyTrafficIsNotAnIncident():
    syn = makeSynthetic(Scenario(fault=None))
    assert await detectIncidents(syn.source, syn.window) == []


async def test_healthyTrafficSpikeIsNotAnIncident():
    syn = makeSynthetic(Scenario(fault=None, spike=Spike()))
    assert await detectIncidents(syn.source, syn.window) == []


async def test_spikeWithoutForestIsNotAnIncident():
    syn = makeSynthetic(Scenario(spike=Spike()))
    assert await detectIncidents(syn.source, syn.window, DetectionConfig(useIsolationForest=False)) == []


@pytest.mark.parametrize("kind", ["latency", "error", "saturation"])
async def test_faultProducesSingleGroupedIncident(kind):
    syn = makeSynthetic(Scenario(fault=Fault("payment", kind)))
    incidents = await detectIncidents(syn.source, syn.window)
    assert len(incidents) == 1
    inc = incidents[0]
    assert "payment" in inc.affectedServices
    assert inc.window.startEpoch >= T0 and inc.window.endEpoch <= T0 + DURATION
    assert inc.window.startEpoch < T0 + 760


async def test_downstreamSymptomsDoNotSpawnSeparateIncidents():
    syn = makeSynthetic(Scenario(fault=Fault("inventory", "latency")))
    incidents = await detectIncidents(syn.source, syn.window)
    assert len(incidents) == 1
    assert len(incidents[0].affectedServices) >= 2


async def test_spanDerivedSignalsWhenMetricsMissing():
    syn = makeSynthetic(Scenario(fault=Fault("payment", "latency"), withMetrics=False))
    incidents = await detectIncidents(syn.source, syn.window)
    assert len(incidents) == 1


async def test_noTelemetryYieldsNoIncidents():
    syn = makeSynthetic(Scenario(withMetrics=False, withSpans=False, withLogs=False))
    assert await detectIncidents(syn.source, syn.window) == []


async def test_forestOnlyCatchesNothingOnHealthy():
    syn = makeSynthetic(Scenario(fault=None, seed=11))
    assert await detectIncidents(syn.source, syn.window, DetectionConfig(zThreshold=1e9)) == []
