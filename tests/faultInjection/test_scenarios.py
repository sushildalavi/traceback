"""Runs every scenario against the live laboratory and checks the telemetry is meaningful and clean."""

from __future__ import annotations

import asyncio
import json
import statistics
import time
from pathlib import Path

import httpx
import pytest

from lab.faultScenarios.leakage import scanText
from lab.faultScenarios.scenarios import SCENARIOS
from tracebackEngine.ingestion import (
    CompositeTelemetrySource,
    JaegerSource,
    LokiSource,
    PrometheusSource,
    RecordedTelemetrySource,
    captureSnapshot,
)
from tracebackEngine.schemas import MetricSeries, TimeWindow

pytestmark = pytest.mark.faultInjection

PROM, JAEGER, LOKI = "http://127.0.0.1:9090", "http://127.0.0.1:16686", "http://127.0.0.1:3100"
GROUND_TRUTH = Path("artifacts/groundTruth")
SHORT = {"seed": 21, "rps": 8, "baselineSeconds": 25, "faultSeconds": 40, "recoverySeconds": 15}


def liveSource() -> CompositeTelemetrySource:
    return CompositeTelemetrySource(
        metrics=PrometheusSource(PROM),
        traces=JaegerSource(JAEGER),
        logs=LokiSource(LOKI),
        configUrls={
            n: f"http://127.0.0.1:{p}/config"
            for n, p in (("gateway", 8080), ("checkout", 8081), ("inventory", 8082), ("payment", 8083))
        },
    )


async def waitUntilIdle(client: httpx.AsyncClient, controlUrl: str) -> None:
    deadline = time.monotonic() + 420
    while time.monotonic() < deadline:
        current = await client.get(f"{controlUrl}/runs/current")
        if current.status_code == 404 or current.json()["phase"] in ("done", "failed", "cancelled"):
            return
        await asyncio.sleep(3)
    raise AssertionError("a previous run never finished")


async def runScenario(controlUrl: str, scenarioId: str) -> dict:
    async with httpx.AsyncClient(timeout=30) as client:
        await waitUntilIdle(client, controlUrl)
        started = await client.post(f"{controlUrl}/runs", json={"scenarioId": scenarioId, **SHORT})
        started.raise_for_status()
        runId = started.json()["runId"]
        deadline = time.monotonic() + 420
        while time.monotonic() < deadline:
            status = (await client.get(f"{controlUrl}/runs/current")).json()
            if status["phase"] in ("done", "failed"):
                break
            await asyncio.sleep(3)
    assert status["phase"] == "done", status
    await asyncio.sleep(8)  # let the last batches reach Jaeger/Loki
    return json.loads((GROUND_TRUTH / f"{runId}.json").read_text())


def pick(series: list[MetricSeries], service: str, metric: str, t0: float, t1: float) -> list[float]:
    for s in series:
        if s.service == service and s.metric == metric:
            return [v for t, v in zip(s.timestamps, s.values, strict=True) if t0 <= t <= t1]
    return []


def mean(values: list[float]) -> float:
    return statistics.fmean(values) if values else 0.0


async def rawTelemetryText(window: TimeWindow) -> str:
    async with httpx.AsyncClient(timeout=30) as client:
        parts = [
            (await client.get(f"{PROM}/api/v1/label/__name__/values")).text,
            (await client.get(f"{PROM}/api/v1/series", params={"match[]": '{__name__=~".+"}'})).text,
            (await client.get(f"{PROM}/api/v1/targets")).text,
        ]
        for service in ("gateway", "checkout", "inventory", "payment"):
            parts.append(
                (
                    await client.get(
                        f"{JAEGER}/api/traces",
                        params={
                            "service": service,
                            "limit": 200,
                            "start": int(window.startEpoch * 1e6),
                            "end": int(window.endEpoch * 1e6),
                        },
                    )
                ).text
            )
            parts.append(
                (
                    await client.get(
                        f"{LOKI}/loki/api/v1/query_range",
                        params={
                            "query": f'{{service_name="{service}"}}',
                            "limit": 2000,
                            "start": int(window.startEpoch * 1e9),
                            "end": int(window.endEpoch * 1e9),
                        },
                    )
                ).text
            )
    return "\n".join(parts)


@pytest.mark.parametrize("scenarioId", sorted(SCENARIOS))
async def test_scenarioProducesMeaningfulAndCleanTelemetry(controlUrl, scenarioId):
    gt = await runScenario(controlUrl, scenarioId)
    base0, base1 = gt["baselineStart"] + 8, gt["faultStart"] - 1
    f0, f1 = gt["faultStart"] + 10, gt["faultEnd"]
    window = TimeWindow.fromEpoch(gt["baselineStart"], gt["recoveryEnd"])
    source = liveSource()
    try:
        metrics = await source.getMetricSeries(window)
        # stop 2 s before the revert: a request in flight when the override is lifted legitimately exports
        faultWindow = TimeWindow.fromEpoch(f0, f1 - 2)

        def m(service: str, metric: str, t0: float, t1: float) -> list[float]:
            return pick(metrics, service, metric, t0, t1)

        if scenarioId == "dbPoolExhaustion":
            assert max(m("inventory", "dbPoolInUse", f0, f1)) == max(m("inventory", "dbPoolSize", f0, f1))
            assert mean(m("inventory", "errorRate", f0, f1)) > 0.5
        if scenarioId in ("downstreamLatency", "simultaneousFailures"):
            assert mean(m("payment", "latencyP95Ms", f0, f1)) > 3 * mean(m("payment", "latencyP95Ms", base0, base1))
        if scenarioId in ("applicationException", "simultaneousFailures"):
            assert mean(m("checkout", "errorRate", f0, f1)) > 0.2
        if scenarioId == "applicationException":
            assert mean(m("payment", "errorRate", f0, f1)) < 0.1
            logs = await source.getLogs(faultWindow, service="checkout", minSeverity="ERROR")
            assert any("TypeError" in r.message for r in logs)
        if scenarioId == "dependencyUnavailability":
            assert mean(m("payment", "errorRate", f0, f1)) > 0.8
        if scenarioId == "memoryPressure":
            rise = max(m("checkout", "rssMb", f0, f1)) - max(m("checkout", "rssMb", base0, base1))
            assert 60 < rise <= 135
            assert mean(m("checkout", "errorRate", f0, f1)) > 0.05
        if scenarioId == "invalidConfiguration":
            changes = await source.getChangeEvents(window, service="checkout")
            assert any("paymentUrl" in c.attributes.get("changes", {}) for c in changes)
            assert mean(m("payment", "requestRate", f0, f1)) < 0.2 * mean(m("payment", "requestRate", base0, base1))
            assert mean(m("checkout", "downstreamErrorRate", f0, f1)) > 0.3
        if scenarioId == "retryAmplification":
            changes = await source.getChangeEvents(window, service="checkout")
            assert any("paymentMaxRetries" in c.attributes.get("changes", {}) for c in changes)
            ratio = mean(m("payment", "requestRate", f0, f1)) / max(mean(m("gateway", "requestRate", f0, f1)), 1e-9)
            baseRatio = mean(m("payment", "requestRate", base0, base1)) / max(
                mean(m("gateway", "requestRate", base0, base1)), 1e-9
            )
            assert ratio > 1.8 * baseRatio
        if scenarioId == "healthySpike":
            assert mean(m("gateway", "requestRate", f0, f1)) > 2.5 * mean(m("gateway", "requestRate", base0, base1))
            assert mean(m("gateway", "errorRate", f0, f1)) < 0.05
        if scenarioId == "missingTelemetry":
            assert mean(m("payment", "errorRate", f0, f1)) > 0.2
            assert await source.getSpans(TimeWindow.fromEpoch(base0, base1), service="payment")
            assert await source.getSpans(faultWindow, service="payment") == []
            assert await source.getLogs(faultWindow, service="payment") == []

        snapshot = await captureSnapshot(source, window)
        assert snapshot.metrics and snapshot.spans and snapshot.logs
        leaked = scanText(snapshot.model_dump_json() + await rawTelemetryText(window))
        assert leaked == [], f"telemetry reveals scenario information: {leaked}"
        # frozen snapshot replays through the recorded source
        replay = RecordedTelemetrySource(snapshot)
        assert set(await replay.listServices()) >= {"gateway", "checkout"}
    finally:
        await source.aclose()
