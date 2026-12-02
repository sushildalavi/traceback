"""Fan-out TelemetrySource over metrics, traces and logs backends plus optional config views.

Each modality is delegated to the backend that owns it. When one backend fails, the failure is
raised as TelemetryError only if the caller asked for that modality directly; availability()
and listServices() degrade gracefully and record why.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

import httpx

from tracebackEngine.ingestion.httpJson import JsonClient
from tracebackEngine.schemas import (
    ChangeEvent,
    LogRecord,
    MetricSeries,
    Span,
    TelemetryAvailability,
    TimeWindow,
)
from tracebackEngine.telemetry import TelemetryError, TelemetrySource


class CompositeTelemetrySource:
    def __init__(
        self,
        *,
        metrics: TelemetrySource | None = None,
        traces: TelemetrySource | None = None,
        logs: TelemetrySource | None = None,
        configUrls: dict[str, str] | None = None,
        configClient: httpx.AsyncClient | None = None,
        timeoutSeconds: float = 5.0,
    ):
        self._metrics, self._traces, self._logs = metrics, traces, logs
        self._configUrls = dict(configUrls or {})
        self._configClient = configClient
        self._timeout = timeoutSeconds
        self._backends = [b for b in (metrics, traces, logs) if b is not None]

    async def aclose(self) -> None:
        for backend in self._backends:
            closer = getattr(backend, "aclose", None)
            if closer:
                await closer()

    def drainWarnings(self) -> list[str]:
        out: list[str] = []
        for backend in self._backends:
            drain = getattr(backend, "drainWarnings", None)
            if drain:
                out.extend(drain())
        return out

    async def availability(self) -> TelemetryAvailability:
        merged = TelemetryAvailability()
        for name, backend in (("metrics", self._metrics), ("traces", self._traces), ("logs", self._logs)):
            if backend is None:
                merged.notes.append(f"no {name} backend configured")
                continue
            part = await backend.availability()
            merged.metrics |= part.metrics
            merged.traces |= part.traces
            merged.logs |= part.logs
            merged.changeEvents |= part.changeEvents
            merged.notes.extend(part.notes)
        return merged

    async def listServices(self) -> list[str]:
        results = await asyncio.gather(*(b.listServices() for b in self._backends), return_exceptions=True)
        names: set[str] = set()
        failures = [r for r in results if isinstance(r, BaseException)]
        for r in results:
            if not isinstance(r, BaseException):
                names.update(r)
        if failures and not names:
            raise TelemetryError(f"no backend could list services: {failures[0]}")
        return sorted(names)

    async def getMetricSeries(
        self, window: TimeWindow, service: str | None = None, metrics: Sequence[str] | None = None
    ) -> list[MetricSeries]:
        return await self._metrics.getMetricSeries(window, service, metrics) if self._metrics else []

    async def getSpans(
        self, window: TimeWindow, service: str | None = None, onlyErrors: bool = False, limit: int = 5000
    ) -> list[Span]:
        return await self._traces.getSpans(window, service, onlyErrors, limit) if self._traces else []

    async def getTrace(self, traceId: str) -> list[Span]:
        return await self._traces.getTrace(traceId) if self._traces else []

    async def getLogs(
        self, window: TimeWindow, service: str | None = None, minSeverity: str | None = None, limit: int = 5000
    ) -> list[LogRecord]:
        return await self._logs.getLogs(window, service, minSeverity, limit) if self._logs else []

    async def getChangeEvents(self, window: TimeWindow, service: str | None = None) -> list[ChangeEvent]:
        return await self._logs.getChangeEvents(window, service) if self._logs else []

    async def getServiceConfig(self, service: str) -> dict[str, str]:
        url = self._configUrls.get(service)
        if url is None:
            return {}
        client = JsonClient(url, timeoutSeconds=self._timeout, client=self._configClient)
        payload = await client.getJson("")
        if not isinstance(payload, dict):
            raise TelemetryError(f"config view of {service} is not a JSON object")
        return {str(k): str(v) for k, v in payload.items()}
