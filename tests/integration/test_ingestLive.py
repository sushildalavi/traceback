"""Live-stack checks for the telemetry sources (needs compose.lab.yaml --profile demo and some traffic)."""

from __future__ import annotations

import time

import httpx
import pytest

from tracebackEngine.ingestion import (
    CompositeTelemetrySource,
    JaegerSource,
    LokiSource,
    PrometheusSource,
    captureSnapshot,
)
from tracebackEngine.schemas import TimeWindow
from tracebackEngine.telemetry import TelemetryError

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", autouse=True)
def migrated():  # overrides the persistence conftest: these tests need no PostgreSQL schema
    return None


@pytest.fixture(scope="module")
def liveTraffic():
    try:
        httpx.get("http://127.0.0.1:8080/health", timeout=3).raise_for_status()
    except httpx.HTTPError:
        pytest.skip("laboratory is not running")
    order = {"customerId": "cust-0042", "items": [{"sku": "SKU-002", "quantity": 1}]}
    for _ in range(30):
        httpx.post("http://127.0.0.1:8080/orders", json=order, timeout=10)
    time.sleep(12)  # scrape interval 5 s plus exporter batching


def recentWindow() -> TimeWindow:
    now = time.time()
    return TimeWindow.fromEpoch(now - 120, now)


async def test_liveSourcesReturnAllModalities(liveTraffic):
    source = CompositeTelemetrySource(
        metrics=PrometheusSource("http://127.0.0.1:9090"),
        traces=JaegerSource("http://127.0.0.1:16686"),
        logs=LokiSource("http://127.0.0.1:3100"),
    )
    try:
        availability = await source.availability()
        assert availability.metrics and availability.traces and availability.logs
        assert {"gateway", "checkout", "inventory", "payment"} <= set(await source.listServices())
        window = recentWindow()
        assert any(s.metric == "requestRate" for s in await source.getMetricSeries(window))
        spans = await source.getSpans(window, service="checkout")
        assert spans
        trace = await source.getTrace(spans[0].traceId)
        assert {"gateway", "checkout"} <= {s.service for s in trace}
        logs = await source.getLogs(window, service="gateway")
        assert logs and any(r.traceId for r in logs)
        snapshot = await captureSnapshot(source, window)
        assert snapshot.metrics and snapshot.spans and snapshot.logs
    finally:
        await source.aclose()


async def test_unreachableBackendRaisesTelemetryError():
    with pytest.raises(TelemetryError):
        await PrometheusSource("http://127.0.0.1:1", timeoutSeconds=1).getMetricSeries(recentWindow())
