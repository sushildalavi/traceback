"""Freeze a live incident window into a TelemetrySnapshot (recorded file)."""

from __future__ import annotations

from tracebackEngine.ingestion.recorded import TelemetrySnapshot
from tracebackEngine.schemas import ChangeEvent, LogRecord, MetricSeries, Span, TimeWindow
from tracebackEngine.telemetry import TelemetryError, TelemetrySource


async def captureSnapshot(
    source: TelemetrySource, window: TimeWindow, *, spanLimit: int = 20000, logLimit: int = 20000
) -> TelemetrySnapshot:
    """A modality that cannot be read is left empty and named in `notes`; nothing is invented."""
    notes: list[str] = []
    services: list[str] = []
    try:
        services = await source.listServices()
    except TelemetryError as exc:
        notes.append(f"service listing failed: {exc}")
    availability = await source.availability()
    notes.extend(availability.notes)

    metrics: list[MetricSeries] = []
    spans: list[Span] = []
    logs: list[LogRecord] = []
    changes: list[ChangeEvent] = []
    configs: dict[str, dict[str, str]] = {}

    try:
        metrics = await source.getMetricSeries(window)
    except TelemetryError as exc:
        notes.append(f"metrics missing: {exc}")
    try:
        spans = await source.getSpans(window, limit=spanLimit)
    except TelemetryError as exc:
        notes.append(f"traces missing: {exc}")
    try:
        logs = await source.getLogs(window, limit=logLimit)
    except TelemetryError as exc:
        notes.append(f"logs missing: {exc}")
    try:
        changes = await source.getChangeEvents(window)
    except TelemetryError as exc:
        notes.append(f"change events missing: {exc}")
    for name in services:
        try:
            config = await source.getServiceConfig(name)
        except TelemetryError as exc:
            notes.append(f"config of {name} missing: {exc}")
            continue
        if config:
            configs[name] = config

    drain = getattr(source, "drainWarnings", None)
    if drain:
        notes.extend(drain())
    return TelemetrySnapshot(
        metrics=metrics, spans=spans, logs=logs, changeEvents=changes, serviceConfigs=configs, notes=sorted(set(notes))
    )
