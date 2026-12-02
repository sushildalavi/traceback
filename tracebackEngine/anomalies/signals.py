"""Collect per-service metric signals, falling back to span-derived signals when metrics are absent."""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from tracebackEngine.schemas import LogRecord, MetricSeries, Span, TimeWindow
from tracebackEngine.telemetry import TelemetrySource

SPAN_REQUEST_RATE = "spanRequestRate"
SPAN_ERROR_RATE = "spanErrorRate"
SPAN_LATENCY_P95 = "spanLatencyP95Ms"


def splitWindow(window: TimeWindow, fraction: float) -> tuple[TimeWindow, TimeWindow]:
    cut = window.startEpoch + fraction * window.durationSeconds
    return TimeWindow.fromEpoch(window.startEpoch, cut), TimeWindow.fromEpoch(cut, window.endEpoch)


async def fetchSpansBalanced(source: TelemetrySource, window: TimeWindow, limit: int, chunks: int = 4) -> list[Span]:
    """Fetch in time chunks so a source that truncates by start time cannot hide the late window."""
    step = window.durationSeconds / chunks
    out: dict[tuple[str, str], Span] = {}
    for i in range(chunks):
        part = TimeWindow.fromEpoch(window.startEpoch + i * step, window.startEpoch + (i + 1) * step)
        for s in await source.getSpans(part, limit=max(1, limit // chunks)):
            out.setdefault((s.traceId, s.spanId), s)
    return list(out.values())


async def fetchLogsBalanced(
    source: TelemetrySource, window: TimeWindow, limit: int, chunks: int = 4
) -> list[LogRecord]:
    step = window.durationSeconds / chunks
    out: list[LogRecord] = []
    for i in range(chunks):
        part = TimeWindow.fromEpoch(window.startEpoch + i * step, window.startEpoch + (i + 1) * step)
        out.extend(await source.getLogs(part, limit=max(1, limit // chunks)))
    return out


def spanSignals(spans: list[Span], window: TimeWindow, bucketSeconds: float) -> list[MetricSeries]:
    """Request rate, error rate and p95 latency per service and time bucket, from spans alone."""
    buckets: dict[tuple[str, int], list[Span]] = defaultdict(list)
    for s in spans:
        buckets[(s.service, int((s.startTime - window.startEpoch) // bucketSeconds))].append(s)
    perService: dict[str, list[tuple[float, float, float, float]]] = defaultdict(list)
    for (service, index), group in buckets.items():
        t = window.startEpoch + (index + 0.5) * bucketSeconds
        durations = np.array([g.durationMs for g in group])
        errors = sum(g.isError for g in group)
        perService[service].append(
            (t, len(group) / bucketSeconds, errors / len(group), float(np.percentile(durations, 95)))
        )
    series: list[MetricSeries] = []
    for service, rows in perService.items():
        rows.sort()
        ts = [r[0] for r in rows]
        for column, name in ((1, SPAN_REQUEST_RATE), (2, SPAN_ERROR_RATE), (3, SPAN_LATENCY_P95)):
            series.append(MetricSeries(service=service, metric=name, timestamps=ts, values=[r[column] for r in rows]))
    return series


async def loadSignals(
    source: TelemetrySource, window: TimeWindow, spans: list[Span], bucketSeconds: float
) -> list[MetricSeries]:
    """Metrics when the source has them; span-derived series for services without metrics."""
    metrics = [m for m in await source.getMetricSeries(window) if m.values]
    covered = {m.service for m in metrics}
    derived = [s for s in spanSignals(spans, window, bucketSeconds) if s.service not in covered]
    return metrics + derived


def alignedMatrix(
    series: list[MetricSeries], window: TimeWindow, bucketSeconds: float
) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """Bucket-mean every series onto a shared grid; rows with any gap are dropped."""
    n = max(1, math.ceil(window.durationSeconds / bucketSeconds))
    names = [s.metric for s in series]
    grid = np.full((n, len(series)), np.nan)
    for col, s in enumerate(series):
        t = np.asarray(s.timestamps)
        v = np.asarray(s.values)
        idx = ((t - window.startEpoch) // bucketSeconds).astype(int)
        for b in np.unique(idx[(idx >= 0) & (idx < n)]):
            grid[b, col] = v[idx == b].mean()
    times = window.startEpoch + (np.arange(n) + 0.5) * bucketSeconds
    keep = ~np.isnan(grid).any(axis=1)
    return times[keep], grid[keep], names
