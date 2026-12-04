"""Convert one prepared RCAEval case into the engine's inputs.

Output is a TelemetrySnapshot plus an IncidentRecord. Neither carries a label: the case id is
anonymous, the raw directory is named by that id, and service-level ground truth is only available
through evaluations.adapters.labels (used by scorers, never by an engine run).

Conversion choices, all recorded in the snapshot notes:
  * metrics: wide parquet columns `<service>_<metric>` become one MetricSeries per column (units are
    not provided by the dataset).
  * traces: microsecond start/duration become epoch seconds / milliseconds. The dataset has no error
    status (statusCode is constant 0), so `isError` is never set. Whole traces are sampled with a
    seeded permutation when a case exceeds `maxSpans`.
  * logs: the dataset has no severity. Lines matching an error keyword are marked ERROR, others INFO;
    this is a keyword heuristic. Error-like lines are kept first, the rest is a seeded sample.
  * a missing modality yields an empty list and a note, never synthetic data.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from tracebackEngine.ingestion.recorded import TelemetrySnapshot
from tracebackEngine.schemas import IncidentRecord, LogRecord, MetricSeries, Severity, Span, TimeWindow

_ERROR_LINE = re.compile(r"\b(?:error|exception|fail(?:ed|ure|ing)?|fatal|panic|timeout|refused|unavailable)\b", re.I)
USER_FACING_SERVICES = ("frontend",)


def readInjectTime(caseDir: Path) -> float:
    return float((caseDir / "inject_time.txt").read_text().strip())


def _metricSeries(frame: pd.DataFrame) -> list[MetricSeries]:
    times = frame["time"].astype(float).to_numpy()
    out: list[MetricSeries] = []
    for column in frame.columns:
        if column == "time" or "_" not in column:
            continue
        service, metric = column.rsplit("_", 1)
        values = frame[column].astype(float).to_numpy()
        keep = np.isfinite(values) & np.isfinite(times)
        if keep.any():
            out.append(
                MetricSeries(
                    service=service, metric=metric, timestamps=times[keep].tolist(), values=values[keep].tolist()
                )
            )
    return out


def _normalizeService(name: str, known: set[str]) -> str:
    if name not in known and name.endswith("service") and name[: -len("service")] in known:
        return name[: -len("service")]
    return name


def _spans(frame: pd.DataFrame, known: set[str], maxSpans: int, seed: int) -> tuple[list[Span], str | None]:
    frame = frame.dropna(subset=["traceID", "spanID", "serviceName", "startTime", "duration"])
    note = None
    if len(frame) > maxSpans:
        traces = frame["traceID"].unique()
        order = np.random.default_rng(seed).permutation(len(traces))
        counts = frame.groupby("traceID").size().reindex(traces).to_numpy()
        cumulative = np.cumsum(counts[order])
        chosen = set(traces[order[: int(np.searchsorted(cumulative, maxSpans, side="right"))]])
        frame = frame[frame["traceID"].isin(chosen)]
        note = f"traces sampled by whole trace to {len(frame)} spans (seed {seed})"
    parents = frame["parentSpanID"].where(frame["parentSpanID"].notna() & (frame["parentSpanID"] != ""), None)
    spans = [
        Span(
            traceId=str(t),
            spanId=str(s),
            parentSpanId=None if p is None or p is pd.NA else str(p),
            service=_normalizeService(str(svc), known),
            operation=str(op) if op is not None and op is not pd.NA else str(m),
            startTime=float(start) / 1e6,
            durationMs=float(dur) / 1000.0,
            attributes={},
        )
        for t, s, p, svc, op, m, start, dur in zip(
            frame["traceID"],
            frame["spanID"],
            parents,
            frame["serviceName"],
            frame["operationName"],
            frame["methodName"],
            frame["startTime"],
            frame["duration"],
            strict=True,
        )
    ]
    return spans, note


def _logs(frame: pd.DataFrame, known: set[str], maxLogs: int, seed: int) -> tuple[list[LogRecord], str | None]:
    frame = frame.dropna(subset=["timestamp", "container_name", "message"])
    isError = frame["message"].astype(str).str.contains(_ERROR_LINE)
    errors, rest = frame[isError], frame[~isError]
    note = None
    if len(frame) > maxLogs:
        keepErrors = errors.sample(n=min(len(errors), maxLogs // 2), random_state=seed)
        keepRest = rest.sample(n=min(len(rest), maxLogs - len(keepErrors)), random_state=seed)
        frame = pd.concat([keepErrors, keepRest]).sort_values("timestamp")
        isError = frame["message"].astype(str).str.contains(_ERROR_LINE)
        note = f"logs sampled to {len(frame)} lines, error-like lines first (seed {seed})"
    records = [
        LogRecord(
            timestamp=float(ts),
            service=_normalizeService(str(svc), known),
            severity="ERROR" if bad else "INFO",
            message=str(msg),
        )
        for ts, svc, msg, bad in zip(
            frame["timestamp"], frame["container_name"], frame["message"], isError, strict=True
        )
    ]
    return records, note


def loadCase(
    caseDir: Path, caseId: str, *, maxSpans: int = 20000, maxLogs: int = 20000, seed: int = 0, metricsOnly: bool = False
) -> tuple[TelemetrySnapshot, IncidentRecord]:
    notes = ["RCAEval case; log severity is a keyword heuristic; trace error status is not provided by the dataset"]
    metrics: list[MetricSeries] = []
    spans: list[Span] = []
    logs: list[LogRecord] = []

    if (caseDir / "metrics.parquet").exists():
        metrics = _metricSeries(pd.read_parquet(caseDir / "metrics.parquet"))
    else:
        notes.append("metrics not provided for this case")
    known = {m.service for m in metrics}
    if not metricsOnly and (caseDir / "traces.parquet").exists():
        spans, note = _spans(pd.read_parquet(caseDir / "traces.parquet"), known, maxSpans, seed)
        notes += [note] if note else []
    else:
        notes.append("traces not provided for this case")
    if not metricsOnly and (caseDir / "logs.parquet").exists():
        logs, note = _logs(pd.read_parquet(caseDir / "logs.parquet"), known, maxLogs, seed)
        notes += [note] if note else []
    else:
        notes.append("logs not provided for this case")

    injectTime = readInjectTime(caseDir)
    lastSeen = max(
        [t for m in metrics for t in m.timestamps[-1:]]
        + [s.startTime + s.durationMs / 1000 for s in spans[-1:]]
        + [r.timestamp for r in logs[-1:]]
        + [injectTime + 60],
    )
    services = sorted(known | {s.service for s in spans} | {r.service for r in logs})
    incident = IncidentRecord(
        incidentId=caseId,
        title="Degraded behaviour after a change in system health",
        window=TimeWindow.fromEpoch(injectTime, lastSeen),
        affectedServices=[s for s in USER_FACING_SERVICES if s in services],
        severity=Severity.medium,
        detectedAt=datetime.fromtimestamp(injectTime, UTC),
        origin="rcaeval",
        telemetryRef=f"rcaeval:{caseId}",
    )
    return TelemetrySnapshot(metrics=metrics, spans=spans, logs=logs, notes=notes), incident


def loadSplit(preparedDir: Path, split: str) -> list[str]:
    manifest = json.loads((preparedDir / "manifest.json").read_text())
    return list(manifest["splits"][split])
