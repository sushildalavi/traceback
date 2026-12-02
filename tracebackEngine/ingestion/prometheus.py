"""Prometheus-backed metric access.

Gauge-like queries use query_range. Counter queries read the raw samples with an instant range
selector and compute rates here, per series, over the *actual* sample timestamps: that keeps
counter resets (a drop means the process restarted, so the new value is the increase) and
differing scrape intervals correct, which a fixed-step range query cannot guarantee.
"""

from __future__ import annotations

import asyncio
import math
from collections import defaultdict
from collections.abc import Sequence
from typing import Any, Literal

import httpx

from tracebackEngine.ingestion.httpJson import JsonClient, asDict, toFloat
from tracebackEngine.schemas import (
    ChangeEvent,
    LogRecord,
    MetricSeries,
    Model,
    Span,
    TelemetryAvailability,
    TimeWindow,
)
from tracebackEngine.telemetry import TelemetryError


class MetricQuery(Model):
    name: str
    kind: Literal["gauge", "counterRate", "counterRatio"]
    # gauge: a full PromQL expression yielding one series per service.
    # counterRate / counterRatio: a raw counter selector, e.g. http_server_requests_total{status=~"5.."}.
    expression: str
    # counterRatio only: selector of the denominator counter.
    denominator: str | None = None
    unit: str | None = None
    scale: float = 1.0


def defaultQueries() -> list[MetricQuery]:
    return [
        MetricQuery(name="requestRate", kind="counterRate", expression="http_server_requests_total", unit="req/s"),
        MetricQuery(
            name="errorRate",
            kind="counterRatio",
            expression='http_server_requests_total{status=~"5.."}',
            denominator="http_server_requests_total",
            unit="ratio",
        ),
        MetricQuery(
            name="latencyP95Ms",
            kind="gauge",
            expression=(
                "histogram_quantile(0.95, sum by (service, le) "
                "(rate(http_server_request_duration_seconds_bucket[30s])))"
            ),
            unit="ms",
            scale=1000.0,
        ),
        MetricQuery(
            name="latencyP50Ms",
            kind="gauge",
            expression=(
                "histogram_quantile(0.5, sum by (service, le) (rate(http_server_request_duration_seconds_bucket[30s])))"
            ),
            unit="ms",
            scale=1000.0,
        ),
        MetricQuery(
            name="downstreamErrorRate",
            kind="counterRatio",
            expression='http_client_requests_total{status!~"[1-4].."}',
            denominator="http_client_requests_total",
            unit="ratio",
        ),
        MetricQuery(
            name="downstreamRequestRate", kind="counterRate", expression="http_client_requests_total", unit="req/s"
        ),
        MetricQuery(
            name="dbPoolInUse", kind="gauge", expression="max by (service) (db_pool_in_use)", unit="connections"
        ),
        MetricQuery(name="dbPoolSize", kind="gauge", expression="max by (service) (db_pool_size)", unit="connections"),
        MetricQuery(
            name="dbPoolWaiting", kind="gauge", expression="max by (service) (db_pool_waiting)", unit="requests"
        ),
        MetricQuery(
            name="rssMb",
            kind="gauge",
            expression="max by (service) (process_resident_memory_bytes)",
            unit="MB",
            scale=1e-6,
        ),
        MetricQuery(name="cpuCores", kind="counterRate", expression="process_cpu_seconds_total", unit="cores"),
    ]


def counterRates(timestamps: Sequence[float], values: Sequence[float]) -> list[tuple[float, float]]:
    """Per-interval rate of one counter series. A decrease is a reset: the new value is the increase."""
    pairs = sorted(
        {t: v for t, v in zip(timestamps, values, strict=True) if math.isfinite(t) and math.isfinite(v)}.items()
    )
    out: list[tuple[float, float]] = []
    for (t0, v0), (t1, v1) in zip(pairs, pairs[1:], strict=False):
        dt = t1 - t0
        if dt <= 0:
            continue
        increase = v1 - v0 if v1 >= v0 else v1
        out.append((t1, increase / dt))
    return out


def _binSum(rateSeries: list[list[tuple[float, float]]], step: float) -> dict[float, float]:
    """Sum rates across series; within one series, samples falling in the same bin are averaged."""
    total: dict[float, float] = defaultdict(float)
    for series in rateSeries:
        perBin: dict[float, list[float]] = defaultdict(list)
        for t, r in series:
            perBin[math.ceil(t / step) * step].append(r)
        for b, rs in perBin.items():
            total[b] += sum(rs) / len(rs)
    return total


class PrometheusSource:
    """Metrics only. Spans, logs and change events are served by the other sources."""

    def __init__(
        self,
        baseUrl: str,
        *,
        queries: Sequence[MetricQuery] | None = None,
        serviceLabel: str = "service",
        timeoutSeconds: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ):
        self._http = JsonClient(baseUrl, timeoutSeconds=timeoutSeconds, client=client)
        self.queries = list(queries) if queries is not None else defaultQueries()
        self.serviceLabel = serviceLabel
        self.warnings: list[str] = []

    async def aclose(self) -> None:
        await self._http.aclose()

    def drainWarnings(self) -> list[str]:
        out, self.warnings = self.warnings, []
        return out

    async def availability(self) -> TelemetryAvailability:
        try:
            await self._http.getJson("/api/v1/status/buildinfo")
        except TelemetryError as exc:
            return TelemetryAvailability(metrics=False, notes=[f"prometheus unavailable: {exc}"])
        return TelemetryAvailability(metrics=True)

    async def listServices(self) -> list[str]:
        payload = asDict(await self._http.getJson(f"/api/v1/label/{self.serviceLabel}/values"), "label values")
        if payload.get("status") != "success" or not isinstance(payload.get("data"), list):
            raise TelemetryError("prometheus label values response malformed")
        return sorted(str(v) for v in payload["data"] if v)

    def _step(self, window: TimeWindow) -> float:
        return max(5.0, math.ceil(window.durationSeconds / 1000.0))

    def _service(self, labels: dict[str, Any]) -> str | None:
        name = labels.get(self.serviceLabel)
        if not name:
            self.warnings.append("dropped a Prometheus series without a service label")
            return None
        return str(name)

    async def _matrix(self, expression: str, window: TimeWindow, step: float) -> list[dict[str, Any]]:
        payload = asDict(
            await self._http.getJson(
                "/api/v1/query_range",
                {"query": expression, "start": window.startEpoch, "end": window.endEpoch, "step": step},
            ),
            "query_range",
        )
        return self._results(payload, "matrix")

    async def _rawSamples(self, selector: str, window: TimeWindow, step: float) -> list[dict[str, Any]]:
        # One extra step of lookback so the first in-window interval has a left-hand sample.
        span = int(math.ceil(window.durationSeconds + 2 * step))
        payload = asDict(
            await self._http.getJson("/api/v1/query", {"query": f"{selector}[{span}s]", "time": window.endEpoch}),
            "query",
        )
        return self._results(payload, "matrix")

    @staticmethod
    def _results(payload: dict[str, Any], expectedType: str) -> list[dict[str, Any]]:
        if payload.get("status") != "success":
            raise TelemetryError(f"prometheus query failed: {payload.get('error', payload.get('status'))}")
        data = payload.get("data")
        if (
            not isinstance(data, dict)
            or data.get("resultType") != expectedType
            or not isinstance(data.get("result"), list)
        ):
            raise TelemetryError("prometheus returned an unexpected result shape")
        return data["result"]

    @staticmethod
    def _points(raw: Any) -> tuple[list[float], list[float]]:
        ts: list[float] = []
        vs: list[float] = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            t, v = toFloat(item[0]), toFloat(item[1])
            if t is not None and v is not None and math.isfinite(t) and math.isfinite(v):
                ts.append(t)
                vs.append(v)
        return ts, vs

    async def _gauge(self, q: MetricQuery, window: TimeWindow, service: str | None) -> list[MetricSeries]:
        out: list[MetricSeries] = []
        for result in await self._matrix(q.expression, window, self._step(window)):
            labels = result.get("metric", {})
            name = self._service(labels)
            if name is None or (service and name != service):
                continue
            ts, vs = self._points(result.get("values"))
            if ts:
                out.append(
                    MetricSeries(
                        service=name, metric=q.name, unit=q.unit, timestamps=ts, values=[v * q.scale for v in vs]
                    )
                )
        return out

    async def _ratesByService(self, selector: str, window: TimeWindow, step: float) -> dict[str, dict[float, float]]:
        grouped: dict[str, list[list[tuple[float, float]]]] = defaultdict(list)
        for result in await self._rawSamples(selector, window, step):
            name = self._service(result.get("metric", {}))
            if name is None:
                continue
            ts, vs = self._points(result.get("values"))
            rates = [(t, r) for t, r in counterRates(ts, vs) if window.startEpoch <= t <= window.endEpoch]
            if rates:
                grouped[name].append(rates)
        return {name: _binSum(series, step) for name, series in grouped.items()}

    async def _counter(self, q: MetricQuery, window: TimeWindow, service: str | None) -> list[MetricSeries]:
        step = self._step(window)
        numerator = await self._ratesByService(q.expression, window, step)
        if q.kind == "counterRatio":
            if q.denominator is None:
                raise TelemetryError(f"query {q.name} is a ratio without a denominator")
            denominator = await self._ratesByService(q.denominator, window, step)
        out: list[MetricSeries] = []
        for name, bins in denominator.items() if q.kind == "counterRatio" else numerator.items():
            if service and name != service:
                continue
            if q.kind == "counterRatio":
                points = [(b, numerator.get(name, {}).get(b, 0.0) / d) for b, d in sorted(bins.items()) if d > 0]
            else:
                points = sorted(bins.items())
            if points:
                out.append(
                    MetricSeries(
                        service=name,
                        metric=q.name,
                        unit=q.unit,
                        timestamps=[p[0] for p in points],
                        values=[p[1] * q.scale for p in points],
                    )
                )
        return out

    async def getMetricSeries(
        self, window: TimeWindow, service: str | None = None, metrics: Sequence[str] | None = None
    ) -> list[MetricSeries]:
        selected = [q for q in self.queries if not metrics or q.name in metrics]
        results = await asyncio.gather(
            *(
                self._gauge(q, window, service) if q.kind == "gauge" else self._counter(q, window, service)
                for q in selected
            )
        )
        return [series for group in results for series in group]

    async def getSpans(
        self, window: TimeWindow, service: str | None = None, onlyErrors: bool = False, limit: int = 5000
    ) -> list[Span]:
        return []

    async def getTrace(self, traceId: str) -> list[Span]:
        return []

    async def getLogs(
        self, window: TimeWindow, service: str | None = None, minSeverity: str | None = None, limit: int = 5000
    ) -> list[LogRecord]:
        return []

    async def getChangeEvents(self, window: TimeWindow, service: str | None = None) -> list[ChangeEvent]:
        return []

    async def getServiceConfig(self, service: str) -> dict[str, str]:
        return {}
