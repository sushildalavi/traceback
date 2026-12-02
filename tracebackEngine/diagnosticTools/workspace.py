"""Telemetry loaded and analysed once per investigation; every tool and the ranker read from it."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import networkx as nx
import numpy as np

from tracebackEngine.anomalies.config import DetectionConfig
from tracebackEngine.anomalies.detection import assessAllSeries
from tracebackEngine.anomalies.scoring import SeriesAssessment
from tracebackEngine.anomalies.signals import fetchLogsBalanced, fetchSpansBalanced, loadSignals
from tracebackEngine.logIntelligence.analysis import LogAnalysis, analyzeLogs
from tracebackEngine.schemas import (
    ChangeEvent,
    IncidentRecord,
    LogRecord,
    MetricSeries,
    Model,
    Span,
    TelemetryAvailability,
    TimeWindow,
)
from tracebackEngine.telemetry import TelemetrySource
from tracebackEngine.topology.graph import buildServiceGraph


class WorkspaceConfig(Model):
    detection: DetectionConfig = DetectionConfig()
    baselineSeconds: float = 600.0
    maxLogs: int = 4000
    useGraph: bool = True
    useLogTemplates: bool = True
    slowSpanFactor: float = 1.5  # a span is "slow" above this multiple of its service's baseline p95
    systemName: str = "recorded"  # SourceReference.system for evidence collected from this source


@dataclass
class Workspace:
    source: TelemetrySource
    incident: IncidentRecord
    config: WorkspaceConfig
    baselineWindow: TimeWindow
    incidentWindow: TimeWindow
    availability: TelemetryAvailability
    services: list[str]
    series: dict[tuple[str, str], MetricSeries]
    assessments: list[SeriesAssessment]
    spans: list[Span]
    baselineSpans: list[Span]
    graph: nx.DiGraph | None
    logs: list[LogRecord]
    logAnalysis: LogAnalysis | None
    changes: list[ChangeEvent]
    repoRoot: Path | None = None
    limitations: list[str] = field(default_factory=list)

    @classmethod
    async def load(
        cls,
        source: TelemetrySource,
        incident: IncidentRecord,
        config: WorkspaceConfig | None = None,
        repoRoot: Path | None = None,
    ) -> Workspace:
        cfg = config or WorkspaceConfig()
        inc = incident.window
        baseline = TimeWindow.fromEpoch(inc.startEpoch - cfg.baselineSeconds, inc.startEpoch)
        combined = TimeWindow.fromEpoch(baseline.startEpoch, inc.endEpoch)
        availability = await source.availability()
        services = await source.listServices()
        allSpans = await fetchSpansBalanced(source, combined, cfg.detection.maxSpans)
        signals = await loadSignals(source, combined, allSpans, cfg.detection.bucketSeconds)
        assessments = assessAllSeries(signals, baseline, cfg.detection)
        spans = [s for s in allSpans if s.startTime >= inc.startEpoch]
        baselineSpans = [s for s in allSpans if s.startTime < inc.startEpoch]

        graph = None
        if cfg.useGraph and spans:
            graph = buildServiceGraph(spans, inc, _latencyThresholds(baselineSpans, cfg.slowSpanFactor))

        logs: list[LogRecord] = []
        logAnalysis = None
        if cfg.useLogTemplates and availability.logs:
            baseLogs = await fetchLogsBalanced(source, baseline, cfg.maxLogs // 2)
            logs = await fetchLogsBalanced(source, inc, cfg.maxLogs // 2)
            logAnalysis = analyzeLogs(baseLogs, logs, inc, baseline)

        limitations = list(availability.notes)
        for kind, present in (
            ("metrics", availability.metrics),
            ("traces", availability.traces),
            ("logs", availability.logs),
        ):
            if not present:
                limitations.append(f"no {kind} available")
        if not any(a.baselinePoints >= cfg.detection.minBaselinePoints for a in assessments):
            limitations.append("no usable baseline window before the incident")
        return cls(
            source=source,
            incident=incident,
            config=cfg,
            baselineWindow=baseline,
            incidentWindow=inc,
            availability=availability,
            services=services,
            series={(s.service, s.metric): s for s in signals},
            assessments=assessments,
            spans=spans,
            baselineSpans=baselineSpans,
            graph=graph,
            logs=logs,
            logAnalysis=logAnalysis,
            changes=await source.getChangeEvents(TimeWindow.fromEpoch(inc.startEpoch - 3600.0, inc.endEpoch)),
            repoRoot=repoRoot,
            limitations=limitations,
        )

    def assessmentsFor(self, service: str) -> list[SeriesAssessment]:
        return [a for a in self.assessments if a.service == service]

    def windowValues(self, service: str, metric: str, window: TimeWindow) -> np.ndarray:
        s = self.series.get((service, metric))
        if s is None:
            return np.array([])
        t = np.asarray(s.timestamps)
        return np.asarray(s.values)[(t >= window.startEpoch) & (t < window.endEpoch)]

    def anomalousSymptoms(self) -> list[SeriesAssessment]:
        return [a for a in self.assessments if a.isAnomalous and a.isSymptom]

    def serviceOnsets(self) -> dict[str, float]:
        onsets: dict[str, float] = {}
        for a in self.anomalousSymptoms():
            if a.onset is not None:
                onsets[a.service] = min(a.onset, onsets.get(a.service, a.onset))
        return onsets

    def knownServices(self) -> set[str]:
        names = set(self.services)
        if self.graph is not None:
            names |= set(self.graph.nodes)
        return names


def _latencyThresholds(baselineSpans: list[Span], factor: float) -> dict[str, float]:
    by: dict[str, list[float]] = {}
    for s in baselineSpans:
        by.setdefault(s.service, []).append(s.durationMs)
    return {svc: float(np.percentile(d, 95)) * factor for svc, d in by.items() if len(d) >= 20}
