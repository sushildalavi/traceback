from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import UTC, datetime

from tracebackEngine.anomalies.config import DetectionConfig
from tracebackEngine.anomalies.grouping import ServiceAnomaly, groupAnomalies
from tracebackEngine.anomalies.isolation import ForestAssessment, assessService
from tracebackEngine.anomalies.scoring import SeriesAssessment, assessSeries
from tracebackEngine.anomalies.signals import fetchSpansBalanced, loadSignals, splitWindow
from tracebackEngine.schemas import IncidentRecord, MetricSeries, Severity, TimeWindow
from tracebackEngine.telemetry import TelemetrySource
from tracebackEngine.topology.graph import buildServiceGraph


def resolveWindows(window: TimeWindow, config: DetectionConfig) -> tuple[TimeWindow, TimeWindow]:
    if config.baselineWindow is not None:
        return config.baselineWindow, TimeWindow(start=config.baselineWindow.end, end=window.end)
    return splitWindow(window, config.baselineFraction)


def assessAllSeries(
    signals: list[MetricSeries], baseline: TimeWindow, config: DetectionConfig
) -> list[SeriesAssessment]:
    return [
        assessSeries(s.service, s.metric, s.timestamps, s.values, baseline.endEpoch, config, baseline.startEpoch)
        for s in signals
    ]


def _severity(anomalies: list[ServiceAnomaly]) -> Severity:
    score = max(a.score for a in anomalies)
    if "errors" in {c for a in anomalies for c in a.categories} and (len(anomalies) >= 3 or score >= 25):
        return Severity.critical
    if score >= 25 or len(anomalies) >= 3:
        return Severity.high
    return Severity.medium if score >= 10 or len(anomalies) >= 2 else Severity.low


def _symptomText(a: SeriesAssessment) -> str:
    return (
        f"{a.service}: {a.metric} {a.baselineMedian:.4g} -> {a.runMedian:.4g} "
        f"(robust z {a.score:.1f}, {a.category})"
    )


async def detectIncidents(
    source: TelemetrySource, window: TimeWindow, config: DetectionConfig | None = None
) -> list[IncidentRecord]:
    """Detect incidents in `window`. The leading `baselineFraction` (or config.baselineWindow) is
    treated as healthy reference; only the remainder can contain incidents."""
    config = config or DetectionConfig()
    baseline, test = resolveWindows(window, config)
    spans = await fetchSpansBalanced(source, window, config.maxSpans)
    signals = await loadSignals(source, window, spans, config.bucketSeconds)
    assessments = assessAllSeries(signals, baseline, config)

    bySvc: dict[str, list[SeriesAssessment]] = defaultdict(list)
    for a in assessments:
        if a.isAnomalous and a.isSymptom and a.onset is not None and a.end is not None:
            bySvc[a.service].append(a)

    forest: dict[str, ForestAssessment] = {}
    if config.useIsolationForest:
        perService: dict[str, list[MetricSeries]] = defaultdict(list)
        for s in signals:
            perService[s.service].append(s)
        forest = {svc: assessService(svc, ss, baseline, test, config) for svc, ss in perService.items()}

    anomalies: list[ServiceAnomaly] = []
    texts: dict[str, list[str]] = defaultdict(list)
    for service in sorted(set(bySvc) | {s for s, f in forest.items() if f.isAnomalous}):
        found = sorted(bySvc.get(service, []), key=lambda a: a.onset or 0.0)
        f = forest.get(service)
        onsets = [a.onset for a in found if a.onset is not None]
        ends = [a.end for a in found if a.end is not None]
        if f and f.isAnomalous and f.onset is not None and f.end is not None:
            onsets.append(f.onset)
            ends.append(f.end)
        anomalies.append(
            ServiceAnomaly(
                service=service,
                onset=min(onsets),
                end=max(ends),
                score=max([a.score for a in found] + [10.0 * f.anomalousFraction if f and f.isAnomalous else 0.0]),
                categories={a.category for a in found},
                metrics=[a.metric for a in found],
                forestFlagged=bool(f and f.isAnomalous),
            )
        )
        texts[service] = [_symptomText(a) for a in found]
        if f and f.isAnomalous and not found:
            texts[service].append(f"{service}: unusual joint behaviour of {', '.join(f.features or [])}")

    graph = buildServiceGraph([s for s in spans if s.startTime >= test.startEpoch], test) if spans else None
    incidents: list[IncidentRecord] = []
    for group in groupAnomalies(anomalies, graph, config.groupingToleranceSeconds):
        start = max(window.startEpoch, min(a.onset for a in group) - config.incidentPaddingSeconds)
        end = min(window.endEpoch, max(a.end for a in group) + config.incidentPaddingSeconds)
        services = [a.service for a in group]
        key = f"{start:.0f}|{','.join(sorted(services))}"
        incidents.append(
            IncidentRecord(
                incidentId="inc_" + hashlib.sha256(key.encode()).hexdigest()[:12],
                title=f"Degradation detected across {len(services)} service(s): {', '.join(services)}",
                window=TimeWindow.fromEpoch(start, end),
                affectedServices=services,
                severity=_severity(group),
                detectedAt=datetime.fromtimestamp(end, UTC),
                origin=config.origin,
                symptoms=[t for a in group for t in texts[a.service]],
            )
        )
    return incidents

