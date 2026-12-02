"""Loki log access (and config-change events, which services emit as structured log lines).

The log body is expected to be a JSON object (ts, level, message, trace_id, ...) as the lab
services write it; plain-text lines are accepted with severity inferred as INFO. Entries
are deduplicated on (stream, timestamp, line) and returned in ascending time order.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import Any

import httpx

from tracebackEngine.ingestion.httpJson import JsonClient, asDict
from tracebackEngine.schemas import (
    ChangeEvent,
    LogRecord,
    MetricSeries,
    Span,
    TelemetryAvailability,
    TimeWindow,
)
from tracebackEngine.telemetry import TelemetryError

_SEVERITY = {"DEBUG": 0, "INFO": 1, "WARN": 2, "WARNING": 2, "ERROR": 3, "CRITICAL": 4, "FATAL": 4}
PAGE_SIZE = 4000  # below Loki's default max_entries_limit_per_query of 5000
_RESERVED = {"ts", "level", "message", "trace_id", "service"}


class LokiSource:
    def __init__(
        self,
        baseUrl: str,
        *,
        serviceLabel: str = "service_name",
        timeoutSeconds: float = 15.0,
        client: httpx.AsyncClient | None = None,
    ):
        self._http = JsonClient(baseUrl, timeoutSeconds=timeoutSeconds, client=client)
        self.serviceLabel = serviceLabel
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
            return TelemetryAvailability(logs=False, notes=[f"loki unavailable: {exc}"])
        return TelemetryAvailability(logs=bool(services), changeEvents=bool(services))

    async def listServices(self) -> list[str]:
        payload = asDict(await self._http.getJson(f"/loki/api/v1/label/{self.serviceLabel}/values"), "labels")
        data = payload.get("data")
        if data is None:
            return []
        if payload.get("status") != "success" or not isinstance(data, list):
            raise TelemetryError("loki label response malformed")
        return sorted(str(v) for v in data if v)

    async def _query(self, query: str, window: TimeWindow, limit: int) -> list[tuple[dict[str, str], float, str]]:
        """Forward-paginated query_range; Loki caps one response at `max_entries_limit_per_query`."""
        entries: list[tuple[dict[str, str], float, str]] = []
        startNs, endNs = int(window.startEpoch * 1e9), int(window.endEpoch * 1e9)
        while len(entries) < limit and startNs <= endNs:
            pageSize = min(limit - len(entries), PAGE_SIZE)
            page = await self._page(query, startNs, endNs, pageSize)
            entries.extend(page)
            if len(page) < pageSize:
                break
            lastNs = int(max(ts for _, ts, _ in page) * 1e9)
            startNs = lastNs + 1 if lastNs >= startNs else startNs + 1
        return entries[:limit]

    async def _page(self, query: str, startNs: int, endNs: int, limit: int) -> list[tuple[dict[str, str], float, str]]:
        payload = asDict(
            await self._http.getJson(
                "/loki/api/v1/query_range",
                {"query": query, "start": startNs, "end": endNs, "limit": limit, "direction": "forward"},
            ),
            "query_range",
        )
        if payload.get("status") != "success":
            raise TelemetryError(f"loki query failed: {payload.get('error', payload.get('status'))}")
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("result"), list):
            raise TelemetryError("loki returned an unexpected result shape")
        entries: list[tuple[dict[str, str], float, str]] = []
        for stream in data["result"]:
            labels = stream.get("stream") if isinstance(stream, dict) else None
            if not isinstance(labels, dict):
                continue
            for value in stream.get("values") or []:
                try:
                    ts = int(value[0]) / 1e9
                    line = str(value[1])
                except (TypeError, ValueError, IndexError):
                    self.warnings.append("dropped a Loki entry with an invalid timestamp or body")
                    continue
                if math.isfinite(ts):
                    entries.append((labels, ts, line))
        entries.sort(key=lambda e: e[1])
        return entries[:limit]

    def _record(self, labels: dict[str, str], ts: float, line: str) -> LogRecord | None:
        service = labels.get(self.serviceLabel)
        body: dict[str, Any] = {}
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                body = parsed
        except ValueError:
            pass
        service = service or body.get("service")
        if not service:
            self.warnings.append("dropped a log line without a service name")
            return None
        stamp = body.get("ts")
        if isinstance(stamp, (int, float)) and math.isfinite(stamp):
            ts = float(stamp)
        return LogRecord(
            timestamp=ts,
            service=str(service),
            severity=str(body.get("level") or labels.get("severity_text") or labels.get("level") or "INFO").upper(),
            message=str(body.get("message", line if not body else "")),
            traceId=str(body["trace_id"]) if body.get("trace_id") else None,
            attributes={k: v for k, v in body.items() if k not in _RESERVED},
        )

    async def _records(self, window: TimeWindow, service: str | None, limit: int, extra: str = "") -> list[LogRecord]:
        matcher = f'{self.serviceLabel}="{service}"' if service else f'{self.serviceLabel}=~".+"'
        seen: set[tuple[str, float, str]] = set()
        out: list[LogRecord] = []
        for labels, ts, line in await self._query("{" + matcher + "}" + extra, window, limit):
            key = (labels.get(self.serviceLabel, ""), ts, line)
            if key in seen:
                continue
            seen.add(key)
            record = self._record(labels, ts, line)
            if record:
                out.append(record)
        out.sort(key=lambda r: r.timestamp)
        return out

    async def getLogs(
        self, window: TimeWindow, service: str | None = None, minSeverity: str | None = None, limit: int = 5000
    ) -> list[LogRecord]:
        floor = _SEVERITY.get((minSeverity or "DEBUG").upper(), 0)
        records = await self._records(window, service, limit)
        return [r for r in records if _SEVERITY.get(r.severity, 1) >= floor]

    async def getChangeEvents(self, window: TimeWindow, service: str | None = None) -> list[ChangeEvent]:
        records = await self._records(window, service, 1000, ' |= "config_changed"')
        events = []
        for r in records:
            if r.attributes.get("event") != "config_changed":
                continue
            events.append(
                ChangeEvent(
                    timestamp=r.timestamp,
                    service=r.service,
                    kind="config",
                    description=r.message,
                    attributes={k: v for k, v in r.attributes.items() if k != "event"},
                )
            )
        return events

    async def getMetricSeries(
        self, window: TimeWindow, service: str | None = None, metrics: Sequence[str] | None = None
    ) -> list[MetricSeries]:
        return []

    async def getSpans(
        self, window: TimeWindow, service: str | None = None, onlyErrors: bool = False, limit: int = 5000
    ) -> list[Span]:
        return []

    async def getTrace(self, traceId: str) -> list[Span]:
        return []

    async def getServiceConfig(self, service: str) -> dict[str, str]:
        return {}
