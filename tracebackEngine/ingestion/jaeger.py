"""Jaeger query-API trace access.

Spans are normalized to the shared Span schema. Partial traces are kept as they are: a span
whose parent was never exported keeps its parentSpanId (a dangling parent is itself evidence).
Spans without a service name are dropped and reported through `warnings`.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from typing import Any

import httpx

from tracebackEngine.ingestion.httpJson import JsonClient, asDict, toFloat
from tracebackEngine.schemas import (
    ChangeEvent,
    LogRecord,
    MetricSeries,
    Span,
    TelemetryAvailability,
    TimeWindow,
)
from tracebackEngine.telemetry import TelemetryError

_KEPT_TAGS = (
    "http.method",
    "http.request.method",
    "http.route",
    "http.status_code",
    "http.response.status_code",
    "db.system",
    "db.name",
    "db.statement",
    "exception.type",
    "exception.message",
    "otel.status_description",
)
_PEER_TAGS = ("peer.service", "server.address", "net.peer.name", "db.name")


def _tags(raw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for tag in raw if isinstance(raw, list) else []:
        if isinstance(tag, dict) and "key" in tag:
            out[str(tag["key"])] = tag.get("value")
    return out


def _isError(tags: dict[str, Any]) -> bool:
    if str(tags.get("error")).lower() == "true" or tags.get("otel.status_code") == "ERROR":
        return True
    for key in ("http.status_code", "http.response.status_code"):
        code = toFloat(tags.get(key))
        if code is not None and code >= 500:
            return True
    return False


class JaegerSource:
    def __init__(
        self,
        baseUrl: str,
        *,
        timeoutSeconds: float = 15.0,
        client: httpx.AsyncClient | None = None,
        ignoredServices: Sequence[str] = ("jaeger-all-in-one", "jaeger-query"),
    ):
        self._http = JsonClient(baseUrl, timeoutSeconds=timeoutSeconds, client=client)
        self._ignored = set(ignoredServices)
        self.warnings: list[str] = []

    async def aclose(self) -> None:
        await self._http.aclose()

    def drainWarnings(self) -> list[str]:
        out, self.warnings = self.warnings, []
        return out

    async def availability(self) -> TelemetryAvailability:
        try:
            services = await self.listServices()
        except TelemetryError as exc:
            return TelemetryAvailability(traces=False, notes=[f"jaeger unavailable: {exc}"])
        return TelemetryAvailability(traces=bool(services), notes=[] if services else ["jaeger has no services"])

    async def listServices(self) -> list[str]:
        payload = asDict(await self._http.getJson("/api/services"), "services")
        data = payload.get("data")
        if data is None:
            return []
        if not isinstance(data, list):
            raise TelemetryError("jaeger services response malformed")
        return sorted(str(s) for s in data if s and s not in self._ignored)

    def _parse(self, trace: Any) -> list[Span]:
        if not isinstance(trace, dict):
            raise TelemetryError("jaeger trace entry malformed")
        processes = trace.get("processes") or {}
        spans: list[Span] = []
        for raw in trace.get("spans") or []:
            if not isinstance(raw, dict):
                continue
            service = (processes.get(raw.get("processID"), {}) or {}).get("serviceName")
            start, duration = toFloat(raw.get("startTime")), toFloat(raw.get("duration"))
            if not service or str(service).startswith("unknown_service"):
                self.warnings.append("dropped a span without a service name")
                continue
            if (
                start is None
                or duration is None
                or not math.isfinite(start)
                or not raw.get("spanID")
                or not raw.get("traceID")
            ):
                self.warnings.append("dropped a span with missing id, start time or duration")
                continue
            tags = _tags(raw.get("tags"))
            parent = next(
                (r.get("spanID") for r in raw.get("references") or [] if r.get("refType") == "CHILD_OF"),
                None,
            )
            peer = next((str(tags[k]) for k in _PEER_TAGS if tags.get(k)), None) if raw.get("operationName") else None
            isClient = str(tags.get("span.kind")) == "client"
            spans.append(
                Span(
                    traceId=str(raw["traceID"]),
                    spanId=str(raw["spanID"]),
                    parentSpanId=str(parent) if parent else None,
                    service=str(service),
                    operation=str(raw.get("operationName", "")),
                    startTime=start / 1e6,
                    durationMs=max(duration, 0.0) / 1000.0,
                    isError=_isError(tags),
                    peerService=peer if isClient and peer != service else None,
                    attributes={k: tags[k] for k in _KEPT_TAGS if k in tags},
                )
            )
        return spans

    async def _traces(self, params: dict[str, Any]) -> list[Span]:
        payload = asDict(await self._http.getJson("/api/traces", params), "traces")
        if payload.get("errors"):
            raise TelemetryError(f"jaeger reported errors: {payload['errors']}")
        data = payload.get("data")
        if data is None:
            return []
        if not isinstance(data, list):
            raise TelemetryError("jaeger traces response malformed")
        seen: set[tuple[str, str]] = set()
        out: list[Span] = []
        for trace in data:
            for span in self._parse(trace):
                if (span.traceId, span.spanId) not in seen:
                    seen.add((span.traceId, span.spanId))
                    out.append(span)
        return out

    async def getSpans(
        self, window: TimeWindow, service: str | None = None, onlyErrors: bool = False, limit: int = 5000
    ) -> list[Span]:
        services = [service] if service else await self.listServices()
        perService = max(1, limit // max(len(services), 1))

        async def one(name: str) -> list[Span]:
            params: dict[str, Any] = {
                "service": name,
                "start": int(window.startEpoch * 1e6),
                "end": int(window.endEpoch * 1e6),
                "limit": perService,
            }
            if onlyErrors:
                params["tags"] = '{"error":"true"}'
            return await self._traces(params)

        spans: dict[tuple[str, str], Span] = {}
        for group in await asyncio.gather(*(one(s) for s in services)):
            for span in group:
                spans[(span.traceId, span.spanId)] = span
        selected = [
            s
            for s in spans.values()
            if window.startEpoch <= s.startTime <= window.endEpoch
            and (not service or s.service == service)
            and (not onlyErrors or s.isError)
        ]
        selected.sort(key=lambda s: s.startTime)
        return selected[:limit]

    async def getTrace(self, traceId: str) -> list[Span]:
        payload = asDict(await self._http.getJson(f"/api/traces/{traceId}"), "trace")
        data = payload.get("data")
        if not isinstance(data, list):
            return []
        spans = [s for trace in data for s in self._parse(trace)]
        return sorted(spans, key=lambda s: s.startTime)

    async def getMetricSeries(
        self, window: TimeWindow, service: str | None = None, metrics: Sequence[str] | None = None
    ) -> list[MetricSeries]:
        return []

    async def getLogs(
        self, window: TimeWindow, service: str | None = None, minSeverity: str | None = None, limit: int = 5000
    ) -> list[LogRecord]:
        return []

    async def getChangeEvents(self, window: TimeWindow, service: str | None = None) -> list[ChangeEvent]:
        return []

    async def getServiceConfig(self, service: str) -> dict[str, str]:
        return {}
