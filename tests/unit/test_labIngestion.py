from __future__ import annotations

import json

import httpx
import pytest

from tracebackEngine.ingestion import (
    CompositeTelemetrySource,
    JaegerSource,
    LokiSource,
    PrometheusSource,
    RecordedTelemetrySource,
    captureSnapshot,
)
from tracebackEngine.ingestion.prometheus import counterRates
from tracebackEngine.schemas import TimeWindow
from tracebackEngine.telemetry import TelemetryError

WINDOW = TimeWindow.fromEpoch(1000.0, 1100.0)


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def matrix(series: list[tuple[dict, list[list]]]) -> dict:
    return {
        "status": "success",
        "data": {"resultType": "matrix", "result": [{"metric": m, "values": v} for m, v in series]},
    }


# ----------------------------------------------------------------- Prometheus


def test_counterRatesHandlesResetAndUnevenIntervals():
    # 15s scrape, then a restart (value drops to 4), then a 5s scrape gap.
    rates = counterRates([0, 15, 30, 35], [0, 150, 4, 24])
    assert rates == [(15, 10.0), (30, 4 / 15), (35, 4.0)]


def test_counterRatesDropsDuplicatesAndNonFinite():
    rates = counterRates([10, 0, 0, 20, float("nan")], [100, 0, 0, 300, 5])
    assert rates == [(10, 10.0), (20, 20.0)]


async def test_prometheusCounterRateSumsSeriesAndDropsUnlabelled():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/query"
        return httpx.Response(
            200,
            json=matrix(
                [
                    ({"service": "checkout", "status": "200"}, [[1010, "10"], [1020, "110"], [1030, "210"]]),
                    ({"service": "checkout", "status": "500"}, [[1010, "0"], [1020, "10"], [1030, "20"]]),
                    ({"status": "200"}, [[1010, "0"], [1020, "50"]]),
                ]
            ),
        )

    source = PrometheusSource("http://prom", client=client(handler))
    [series] = await source.getMetricSeries(WINDOW, metrics=["requestRate"])
    assert series.service == "checkout"
    assert series.values == [11.0, 11.0]
    assert any("without a service label" in w for w in source.drainWarnings())


async def test_prometheusErrorRatioSkipsZeroDenominator():
    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        if 'status=~"5.."' in query:
            return httpx.Response(200, json=matrix([({"service": "a"}, [[1010, "0"], [1020, "5"], [1030, "10"]])]))
        return httpx.Response(200, json=matrix([({"service": "a"}, [[1010, "0"], [1020, "10"], [1030, "10"]])]))

    source = PrometheusSource("http://prom", client=client(handler))
    [series] = await source.getMetricSeries(WINDOW, metrics=["errorRate"])
    assert series.values == [0.5]  # second interval has no traffic: undefined, not zero


async def test_prometheusGaugeDropsNaNAndFiltersService():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=matrix(
                [
                    ({"service": "a"}, [[1000, "0.1"], [1005, "NaN"], [1010, "0.3"]]),
                    ({"service": "b"}, [[1000, "1"]]),
                ]
            ),
        )

    source = PrometheusSource("http://prom", client=client(handler))
    [series] = await source.getMetricSeries(WINDOW, service="a", metrics=["latencyP95Ms"])
    assert series.values == pytest.approx([100.0, 300.0])


async def test_prometheusErrors():
    def bad(request):
        return httpx.Response(200, text="<html>")

    with pytest.raises(TelemetryError):
        await PrometheusSource("http://prom", client=client(bad)).getMetricSeries(WINDOW, metrics=["rssMb"])

    def failed(request):
        return httpx.Response(200, json={"status": "error", "error": "bad query"})

    with pytest.raises(TelemetryError, match="bad query"):
        await PrometheusSource("http://prom", client=client(failed)).getMetricSeries(WINDOW, metrics=["rssMb"])

    def timeout(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(TelemetryError, match="timeout"):
        await PrometheusSource("http://prom", client=client(timeout)).listServices()

    def empty(request):
        return httpx.Response(200, json=matrix([]))

    assert await PrometheusSource("http://prom", client=client(empty)).getMetricSeries(WINDOW) == []

    def down(request):
        return httpx.Response(503)

    availability = await PrometheusSource("http://prom", client=client(down)).availability()
    assert not availability.metrics and "unavailable" in availability.notes[0]


# --------------------------------------------------------------------- Jaeger


def jaegerTrace() -> dict:
    return {
        "traceID": "t1",
        "processes": {"p1": {"serviceName": "gateway"}, "p2": {"serviceName": "checkout"}, "p3": {"serviceName": ""}},
        "spans": [
            {
                "traceID": "t1",
                "spanID": "s1",
                "operationName": "GET /orders",
                "processID": "p1",
                "startTime": 1_010_000_000,
                "duration": 250_000,
                "references": [],
                "tags": [{"key": "span.kind", "value": "server"}],
            },
            {
                "traceID": "t1",
                "spanID": "s2",
                "operationName": "POST /pay",
                "processID": "p2",
                "startTime": 1_010_100_000,
                "duration": 5_000,
                "references": [{"refType": "CHILD_OF", "spanID": "missing"}],
                "tags": [
                    {"key": "span.kind", "value": "client"},
                    {"key": "http.status_code", "value": 503},
                    {"key": "peer.service", "value": "payment"},
                ],
            },
            {
                "traceID": "t1",
                "spanID": "s2",
                "operationName": "duplicate",
                "processID": "p2",
                "startTime": 1_010_100_000,
                "duration": 1,
                "references": [],
                "tags": [],
            },
            {
                "traceID": "t1",
                "spanID": "s3",
                "operationName": "anon",
                "processID": "p3",
                "startTime": 1_010_000_000,
                "duration": 1,
                "references": [],
                "tags": [],
            },
            {
                "traceID": "t1",
                "spanID": "s4",
                "operationName": "no start",
                "processID": "p1",
                "duration": 1,
                "references": [],
                "tags": [],
            },
        ],
    }


async def test_jaegerParsesPartialTraceDuplicatesAndMissingServices():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/services":
            return httpx.Response(200, json={"data": ["gateway", "checkout", "jaeger-all-in-one"]})
        return httpx.Response(200, json={"data": [jaegerTrace()]})

    source = JaegerSource("http://jaeger", client=client(handler))
    assert await source.listServices() == ["checkout", "gateway"]
    spans = await source.getSpans(WINDOW)
    assert [s.spanId for s in spans] == ["s1", "s2"]
    child = spans[1]
    assert child.isError and child.parentSpanId == "missing" and child.peerService == "payment"
    assert child.durationMs == 5.0 and child.startTime == 1010.1
    assert len(source.drainWarnings()) >= 2
    errorsOnly = await source.getSpans(WINDOW, service="checkout", onlyErrors=True)
    assert [s.spanId for s in errorsOnly] == ["s2"]


async def test_jaegerEmptyAndInvalid():
    empty = JaegerSource("http://j", client=client(lambda r: httpx.Response(200, json={"data": None})))
    assert await empty.getSpans(WINDOW, service="x") == []
    errs = JaegerSource(
        "http://j", client=client(lambda r: httpx.Response(200, json={"data": [], "errors": [{"msg": "x"}]}))
    )
    with pytest.raises(TelemetryError):
        await errs.getSpans(WINDOW, service="x")
    bad = JaegerSource("http://j", client=client(lambda r: httpx.Response(200, json={"data": {"oops": 1}})))
    with pytest.raises(TelemetryError):
        await bad.getTrace("abc") or await bad.getSpans(WINDOW, service="x")


# ----------------------------------------------------------------------- Loki


def lokiResponse(entries: list[tuple[dict, list[list[str]]]]) -> dict:
    return {
        "status": "success",
        "data": {"resultType": "streams", "result": [{"stream": s, "values": v} for s, v in entries]},
    }


async def test_lokiParsesJsonDedupesOrdersAndFiltersSeverity():
    line1 = json.dumps({"ts": 1010.5, "level": "ERROR", "message": "pool timeout", "trace_id": "t1", "route": "/x"})
    line2 = json.dumps({"level": "INFO", "message": "ok"})
    cfg = json.dumps({"level": "WARN", "message": "config reloaded", "event": "config_changed", "key": "paymentUrl"})

    def handler(request: httpx.Request) -> httpx.Response:
        if "config_changed" in request.url.params["query"]:
            return httpx.Response(200, json=lokiResponse([({"service_name": "checkout"}, [["1050000000000", cfg]])]))
        return httpx.Response(
            200,
            json=lokiResponse(
                [
                    (
                        {"service_name": "inventory"},
                        [["1020000000000", line2], ["1010500000000", line1], ["1010500000000", line1]],
                    ),
                    ({"level": "info"}, [["1030000000000", "no service anywhere"]]),
                    ({"service_name": "gateway"}, [["not-a-number", "x"]]),
                ]
            ),
        )

    source = LokiSource("http://loki", client=client(handler))
    logs = await source.getLogs(WINDOW)
    assert [r.message for r in logs] == ["pool timeout", "ok"]
    assert logs[0].traceId == "t1" and logs[0].attributes == {"route": "/x"} and logs[0].timestamp == 1010.5
    assert [r.severity for r in await source.getLogs(WINDOW, minSeverity="ERROR")] == ["ERROR"]
    assert len(source.drainWarnings()) == 4  # two calls, two drops each
    [change] = await source.getChangeEvents(WINDOW)
    assert change.kind == "config" and change.service == "checkout" and change.attributes == {"key": "paymentUrl"}


async def test_lokiInvalidResponses():
    with pytest.raises(TelemetryError):
        await LokiSource("http://l", client=client(lambda r: httpx.Response(400, text="parse error"))).getLogs(WINDOW)
    with pytest.raises(TelemetryError):
        await LokiSource(
            "http://l", client=client(lambda r: httpx.Response(200, json={"status": "success", "data": 3}))
        ).getLogs(WINDOW)
    assert (
        await LokiSource("http://l", client=client(lambda r: httpx.Response(200, json=lokiResponse([])))).getLogs(
            WINDOW
        )
        == []
    )


# ------------------------------------------------------- composite + snapshot


async def test_compositeCaptureSnapshotRoundTripWithPartialFailure(tmp_path):
    def prom(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/v1/label"):
            return httpx.Response(200, json={"status": "success", "data": ["gateway"]})
        if request.url.path == "/api/v1/status/buildinfo":
            return httpx.Response(200, json={})
        return httpx.Response(200, json=matrix([({"service": "gateway"}, [[1000, "1"], [1010, "2"]])]))

    def jaeger(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    def loki(request: httpx.Request) -> httpx.Response:
        if "label" in request.url.path:
            return httpx.Response(200, json={"status": "success", "data": ["gateway"]})
        line = json.dumps({"level": "ERROR", "message": "upstream failed"})
        return httpx.Response(200, json=lokiResponse([({"service_name": "gateway"}, [["1020000000000", line]])]))

    def config(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"checkoutTimeoutMs": 2000, "retries": 1})

    composite = CompositeTelemetrySource(
        metrics=PrometheusSource("http://p", client=client(prom)),
        traces=JaegerSource("http://j", client=client(jaeger)),
        logs=LokiSource("http://l", client=client(loki)),
        configUrls={"gateway": "http://gateway/config"},
        configClient=client(config),
    )
    availability = await composite.availability()
    assert availability.metrics and availability.logs and not availability.traces
    snapshot = await captureSnapshot(composite, WINDOW)
    assert snapshot.metrics and snapshot.logs and not snapshot.spans
    assert snapshot.serviceConfigs == {"gateway": {"checkoutTimeoutMs": "2000", "retries": "1"}}
    assert any("traces" in n for n in snapshot.notes)
    path = tmp_path / "frozen.json.gz"
    snapshot.save(path)
    from tracebackEngine.ingestion import TelemetrySnapshot

    replay = RecordedTelemetrySource(TelemetrySnapshot.load(path))
    assert await replay.listServices() == ["gateway"]
    with pytest.raises(TelemetryError):
        await composite.getSpans(WINDOW, service="gateway")


async def test_lokiPaginatesPastTheServerEntryCap():
    total = 9500
    seenLimits: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        limit, start = int(params["limit"]), int(params["start"])
        seenLimits.append(limit)
        assert limit <= 5000  # Loki rejects larger pages
        base, step = 1_000_000_000_000, 1_000_000
        firstIndex = max(0, -(-(start - base) // step))
        values = [
            [str(base + i * step), json.dumps({"level": "INFO", "message": f"m{i}"})]
            for i in range(firstIndex, min(firstIndex + limit, total))
        ]
        return httpx.Response(200, json=lokiResponse([({"service_name": "a"}, values)]))

    source = LokiSource("http://loki", client=client(handler))
    logs = await source.getLogs(TimeWindow.fromEpoch(1000.0, 1100.0), limit=20000)
    assert len(logs) == total and len({r.message for r in logs}) == total
    assert len(seenLimits) == 3
