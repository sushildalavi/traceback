"""Read-only telemetry access contract.

The investigation engine only ever talks to a TelemetrySource. Live adapters
(Prometheus/Jaeger/Loki), recorded incident snapshots and the RCAEval adapter all
implement it, which is what lets the engine analyse recorded incidents with the
laboratory switched off. A source MUST NOT expose scenario labels or fault-injection
commands; service names and attributes are passed through untouched, never rewritten
with hidden metadata.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from tracebackEngine.schemas import (
    ChangeEvent,
    LogRecord,
    MetricSeries,
    Span,
    TelemetryAvailability,
    TimeWindow,
)


class TelemetryError(Exception):
    """Source unreachable, timed out, or returned an invalid payload."""


@runtime_checkable
class TelemetrySource(Protocol):
    async def availability(self) -> TelemetryAvailability: ...

    async def listServices(self) -> list[str]: ...

    async def getMetricSeries(
        self, window: TimeWindow, service: str | None = None, metrics: Sequence[str] | None = None
    ) -> list[MetricSeries]: ...

    async def getSpans(
        self, window: TimeWindow, service: str | None = None, onlyErrors: bool = False, limit: int = 5000
    ) -> list[Span]: ...

    async def getTrace(self, traceId: str) -> list[Span]: ...

    async def getLogs(
        self,
        window: TimeWindow,
        service: str | None = None,
        minSeverity: str | None = None,
        limit: int = 5000,
    ) -> list[LogRecord]: ...

    async def getChangeEvents(self, window: TimeWindow, service: str | None = None) -> list[ChangeEvent]: ...

    async def getServiceConfig(self, service: str) -> dict[str, str]: ...
