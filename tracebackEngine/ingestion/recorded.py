"""In-memory TelemetrySource backed by a serialized snapshot.

Used for recorded incidents, RCAEval cases and tests. Applies the normalization every
source must guarantee: ascending timestamps, duplicate removal, NaN/inf dropped,
non-finite or missing timestamps discarded rather than invented.
"""

from __future__ import annotations

import gzip
import json
import math
from collections.abc import Sequence
from pathlib import Path

from pydantic import Field

from tracebackEngine.schemas import (
    ChangeEvent,
    LogRecord,
    MetricSeries,
    Model,
    Span,
    TelemetryAvailability,
    TimeWindow,
)

_SEVERITY_ORDER = {"DEBUG": 0, "INFO": 1, "WARN": 2, "WARNING": 2, "ERROR": 3, "CRITICAL": 4, "FATAL": 4}


class TelemetrySnapshot(Model):
    metrics: list[MetricSeries] = Field(default_factory=list)
    spans: list[Span] = Field(default_factory=list)
    logs: list[LogRecord] = Field(default_factory=list)
    changeEvents: list[ChangeEvent] = Field(default_factory=list)
    serviceConfigs: dict[str, dict[str, str]] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)

    def save(self, path: Path) -> None:
        raw = self.model_dump_json().encode()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(raw) if path.suffix == ".gz" else raw)

    @classmethod
    def load(cls, path: Path) -> TelemetrySnapshot:
        raw = path.read_bytes()
        if path.suffix == ".gz":
            raw = gzip.decompress(raw)
        return cls.model_validate(json.loads(raw))


def _cleanSeries(series: MetricSeries) -> MetricSeries:
    pairs = {}
    for t, v in zip(series.timestamps, series.values, strict=True):
        if math.isfinite(t) and math.isfinite(v):
            pairs[t] = v  # later duplicate wins
    ts = sorted(pairs)
    return series.model_copy(update={"timestamps": ts, "values": [pairs[t] for t in ts]})


class RecordedTelemetrySource:
    def __init__(self, snapshot: TelemetrySnapshot):
        self._snapshot = snapshot
        self._metrics = [_cleanSeries(m) for m in snapshot.metrics]
        seen: set[tuple[str, str]] = set()
        self._spans: list[Span] = []
        for span in sorted(snapshot.spans, key=lambda s: s.startTime):
            key = (span.traceId, span.spanId)
            if key not in seen and math.isfinite(span.startTime):
                seen.add(key)
                self._spans.append(span)
        self._logs = sorted((r for r in snapshot.logs if math.isfinite(r.timestamp)), key=lambda r: r.timestamp)
        self._changes = sorted(snapshot.changeEvents, key=lambda c: c.timestamp)

    async def availability(self) -> TelemetryAvailability:
        return TelemetryAvailability(
            metrics=bool(self._metrics),
            traces=bool(self._spans),
            logs=bool(self._logs),
            changeEvents=bool(self._changes),
            notes=list(self._snapshot.notes),
        )

    async def listServices(self) -> list[str]:
        names = {m.service for m in self._metrics} | {s.service for s in self._spans}
        names |= {r.service for r in self._logs}
        return sorted(n for n in names if n)

    async def getMetricSeries(
        self, window: TimeWindow, service: str | None = None, metrics: Sequence[str] | None = None
    ) -> list[MetricSeries]:
        out = []
        for m in self._metrics:
            if (service and m.service != service) or (metrics and m.metric not in metrics):
                continue
            pairs = [
                (t, v) for t, v in zip(m.timestamps, m.values, strict=True) if window.startEpoch <= t <= window.endEpoch
            ]
            if pairs:
                out.append(m.model_copy(update={"timestamps": [p[0] for p in pairs], "values": [p[1] for p in pairs]}))
        return out

    async def getSpans(
        self, window: TimeWindow, service: str | None = None, onlyErrors: bool = False, limit: int = 5000
    ) -> list[Span]:
        out = [
            s
            for s in self._spans
            if window.startEpoch <= s.startTime <= window.endEpoch
            and (not service or s.service == service)
            and (not onlyErrors or s.isError)
        ]
        return out[:limit]

    async def getTrace(self, traceId: str) -> list[Span]:
        return [s for s in self._spans if s.traceId == traceId]

    async def getLogs(
        self, window: TimeWindow, service: str | None = None, minSeverity: str | None = None, limit: int = 5000
    ) -> list[LogRecord]:
        floor = _SEVERITY_ORDER.get((minSeverity or "DEBUG").upper(), 0)
        out = [
            r
            for r in self._logs
            if window.startEpoch <= r.timestamp <= window.endEpoch
            and (not service or r.service == service)
            and _SEVERITY_ORDER.get(r.severity.upper(), 1) >= floor
        ]
        return out[:limit]

    async def getChangeEvents(self, window: TimeWindow, service: str | None = None) -> list[ChangeEvent]:
        return [
            c
            for c in self._changes
            if window.startEpoch <= c.timestamp <= window.endEpoch and (not service or c.service == service)
        ]

    async def getServiceConfig(self, service: str) -> dict[str, str]:
        return dict(self._snapshot.serviceConfigs.get(service, {}))
