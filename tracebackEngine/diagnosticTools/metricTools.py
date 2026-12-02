from __future__ import annotations

from typing import Any

import numpy as np
from pydantic import Field

from tracebackEngine.anomalies.scoring import SeriesAssessment
from tracebackEngine.diagnosticTools.base import DiagnosticTool, ToolInput, ToolOutput, ToolRejection, evidenceFor
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.schemas import EvidenceRecord, SourceType


class MetricsOutput(ToolOutput):
    rows: list[dict[str, Any]] = []


def _requireService(ws: Workspace, service: str) -> None:
    if service not in ws.knownServices():
        raise ToolRejection(f"unknown service {service!r}; known: {', '.join(sorted(ws.knownServices()))}")


def _stats(ws: Workspace, a: SeriesAssessment) -> dict[str, Any]:
    inc = ws.windowValues(a.service, a.metric, ws.incidentWindow)
    base = ws.windowValues(a.service, a.metric, ws.baselineWindow)
    return {
        "service": a.service,
        "metric": a.metric,
        "category": a.category,
        "baselineMedian": float(np.median(base)) if base.size else None,
        "incidentMedian": float(np.median(inc)) if inc.size else None,
        "incidentMax": float(inc.max()) if inc.size else None,
        "robustScore": round(a.score, 2),
        "isAnomalous": a.isAnomalous,
        "onsetEpoch": a.onset,
        "limitations": a.limitations,
    }


def _fmt(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.4g}"


def _finding(ws: Workspace, a: SeriesAssessment) -> str:
    if a.isAnomalous and a.isSymptom:
        return "anomalous"
    # One healthy metric does not clear a service whose other metrics deviate.
    siblingAnomalous = any(x.isAnomalous and x.isSymptom for x in ws.assessmentsFor(a.service))
    return "info" if siblingAnomalous else "normal"


def metricEvidence(ws: Workspace, tool: str, a: SeriesAssessment) -> EvidenceRecord:
    st = _stats(ws, a)
    verdict = "deviates from its baseline" if a.isAnomalous else "is within its baseline range"
    text = (
        f"{a.service} {a.metric} {verdict}: median {_fmt(st['incidentMedian'])} during the incident window vs "
        f"{_fmt(st['baselineMedian'])} baseline (peak {_fmt(st['incidentMax'])}, robust score {a.score:.1f})"
    )
    return evidenceFor(
        ws,
        tool,
        SourceType.metric,
        a.service,
        f"metric:{a.service}:{a.metric}@{ws.incidentWindow.startEpoch:.0f}-{ws.incidentWindow.endEpoch:.0f}",
        text,
        finding=_finding(ws, a),
        anomalyScore=a.score,
        timestamp=a.onset,
        interval=ws.incidentWindow,
        attributes={
            k: v
            for k, v in st.items()
            if k in ("metric", "category", "baselineMedian", "incidentMedian", "incidentMax")
        },
    )


class ServiceMetricsInput(ToolInput):
    service: str
    metrics: list[str] | None = Field(default=None, description="metric names; all when omitted")


class GetServiceMetrics(DiagnosticTool[ServiceMetricsInput]):
    name = "getServiceMetrics"
    description = "Metric summaries (incident vs baseline) for one service."
    inputModel = ServiceMetricsInput
    outputModel = MetricsOutput

    async def run(self, ws: Workspace, params: ServiceMetricsInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        _requireService(ws, params.service)
        found = [a for a in ws.assessmentsFor(params.service) if not params.metrics or a.metric in params.metrics]
        found.sort(key=lambda a: -a.score)
        out = MetricsOutput(
            summary=f"{len(found)} metric(s) for {params.service}; {sum(a.isAnomalous for a in found)} anomalous",
            rows=[_stats(ws, a) for a in found],
        )
        return out, [metricEvidence(ws, self.name, a) for a in found[: self.maxEvidence]]


class AnomalousMetricsInput(ToolInput):
    service: str | None = None
    topK: int = Field(default=5, ge=1, le=20)


class GetAnomalousMetrics(DiagnosticTool[AnomalousMetricsInput]):
    name = "getAnomalousMetrics"
    description = "Highest-scoring anomalous metrics, optionally for one service."
    inputModel = AnomalousMetricsInput
    outputModel = MetricsOutput

    async def run(self, ws: Workspace, params: AnomalousMetricsInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        if params.service:
            _requireService(ws, params.service)
        pool = [
            a
            for a in ws.assessments
            if a.isAnomalous and a.isSymptom and (not params.service or a.service == params.service)
        ]
        pool.sort(key=lambda a: -a.score)
        top = pool[: params.topK]
        evidence = [metricEvidence(ws, self.name, a) for a in top]
        if params.service and not top:
            # Absence of anomalies is itself evidence and can contradict a hypothesis about this service.
            quiet = sorted(ws.assessmentsFor(params.service), key=lambda a: -a.score)[:1]
            evidence = [metricEvidence(ws, self.name, a) for a in quiet]
        return (
            MetricsOutput(summary=f"{len(pool)} anomalous metric(s)", rows=[_stats(ws, a) for a in top]),
            evidence,
        )


class CompareInput(ToolInput):
    service: str
    metric: str


class CompareTimeWindows(DiagnosticTool[CompareInput]):
    name = "compareTimeWindows"
    description = "Compare one metric between the pre-incident baseline window and the incident window."
    inputModel = CompareInput
    outputModel = MetricsOutput

    async def run(self, ws: Workspace, params: CompareInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        _requireService(ws, params.service)
        match = [a for a in ws.assessmentsFor(params.service) if a.metric == params.metric]
        if not match:
            names = sorted(a.metric for a in ws.assessmentsFor(params.service))
            raise ToolRejection(f"no metric {params.metric!r} for {params.service}; available: {', '.join(names)}")
        a = match[0]
        row = _stats(ws, a)
        base = ws.windowValues(a.service, a.metric, ws.baselineWindow)
        inc = ws.windowValues(a.service, a.metric, ws.incidentWindow)
        row["baselineP95"] = float(np.percentile(base, 95)) if base.size else None
        row["incidentP95"] = float(np.percentile(inc, 95)) if inc.size else None
        summary = (
            f"{params.service} {params.metric}: baseline median {_fmt(row['baselineMedian'])}, "
            f"incident median {_fmt(row['incidentMedian'])}"
        )
        return MetricsOutput(summary=summary, rows=[row]), [metricEvidence(ws, self.name, a)]
