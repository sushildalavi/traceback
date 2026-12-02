"""Read-only analysis views over an incident's telemetry (topology, metrics, traces) and live overview."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from apps.api.deps import Services, services
from apps.api.errors import ApiError, notFound
from tracebackEngine.anomalies.detection import detectIncidents
from tracebackEngine.ingestion.snapshot import captureSnapshot
from tracebackEngine.persistence.telemetryResolver import openLiveSource, openTelemetrySource, snapshotPath
from tracebackEngine.schemas import IncidentRecord, MetricSeries, Span, TimeWindow, utcNow
from tracebackEngine.telemetry import TelemetryError, TelemetrySource
from tracebackEngine.topology.graph import buildServiceGraph

router = APIRouter(prefix="/api/v1", tags=["analysis"])
Svc = Annotated[Services, Depends(services)]

MAX_CHART_POINTS = 240


async def _incidentSource(svc: Services, incidentId: str) -> tuple[IncidentRecord, TelemetrySource]:
    incident = await svc.incidents.get(incidentId)
    if incident is None:
        raise notFound("Incident", incidentId)
    try:
        return incident, openTelemetrySource(svc.settings, incident)
    except TelemetryError as exc:
        raise ApiError(409, "telemetryUnavailable", str(exc)) from exc


def _downsample(series: MetricSeries) -> dict:
    n = len(series.timestamps)
    step = max(1, n // MAX_CHART_POINTS)
    return {
        "service": series.service,
        "metric": series.metric,
        "unit": series.unit,
        "timestamps": series.timestamps[::step],
        "values": series.values[::step],
    }


@router.get("/incidents/{incidentId}/topology")
async def topology(incidentId: str, svc: Svc):
    incident, source = await _incidentSource(svc, incidentId)
    try:
        spans = await source.getSpans(incident.window, limit=20000)
    except TelemetryError as exc:
        raise ApiError(502, "telemetryError", str(exc)) from exc
    if not spans:
        return {"nodes": [], "edges": [], "window": incident.window, "note": "No spans in this incident window."}
    graph = buildServiceGraph(spans, incident.window)
    affected = set(incident.affectedServices)
    nodes = []
    for name, data in graph.nodes(data=True):
        inbound = [d for _, _, d in graph.in_edges(name, data=True)]
        requests = sum(d["requestCount"] for d in inbound) or data.get("spanCount", 0)
        errors = sum(d["errorCount"] for d in inbound)
        nodes.append(
            {
                "id": name,
                "kind": data.get("kind", "service"),
                "requestCount": requests,
                "errorRate": (errors / requests) if requests else 0.0,
                "p95Ms": max((d["latencyP95Ms"] for d in inbound), default=None),
                "anomalous": name in affected,
            }
        )
    edges = [
        {
            "source": u,
            "target": v,
            "requestCount": d["requestCount"],
            "errorRate": d["errorRate"],
            "p95Ms": d["latencyP95Ms"],
            "anomalousSpans": d["anomalousSpanCount"],
            "traceIds": d["supportingTraceIds"],
        }
        for u, v, d in graph.edges(data=True)
    ]
    note = f"{graph.graph['orphanSpans']} spans had no parent in the data" if graph.graph.get("orphanSpans") else None
    return {"nodes": nodes, "edges": edges, "window": incident.window, "note": note}


@router.get("/incidents/{incidentId}/metrics")
async def metrics(incidentId: str, svc: Svc, service: str | None = Query(None, max_length=120)):
    incident, source = await _incidentSource(svc, incidentId)
    # Show some healthy lead-in before the incident so the shift is visible.
    lead = timedelta(seconds=max(60.0, incident.window.durationSeconds))
    window = TimeWindow(start=incident.window.start - lead, end=incident.window.end + lead / 2)
    targets = [service] if service else incident.affectedServices
    try:
        out: list[MetricSeries] = []
        for name in targets:
            out.extend(await source.getMetricSeries(window, service=name))
    except TelemetryError as exc:
        raise ApiError(502, "telemetryError", str(exc)) from exc
    return [_downsample(m) for m in out]


@router.get("/incidents/{incidentId}/traces/{traceId}")
async def trace(incidentId: str, traceId: str, svc: Svc) -> list[Span]:
    _, source = await _incidentSource(svc, incidentId)
    try:
        spans = await source.getTrace(traceId)
    except TelemetryError as exc:
        raise ApiError(502, "telemetryError", str(exc)) from exc
    if not spans:
        raise notFound("Trace", traceId)
    return spans


@router.post("/incidents/detect")
async def detect(svc: Svc, minutes: int = Query(15, ge=3, le=60)):
    """Run detection over the last minutes of live telemetry and freeze each finding's telemetry so it
    stays investigable after backend retention expires."""
    end = utcNow()
    window = TimeWindow(start=end - timedelta(minutes=minutes), end=end)
    source = openLiveSource(svc.settings)
    try:
        found = await detectIncidents(source, window)
        snapshot = await captureSnapshot(source, window) if found else None
    except TelemetryError as exc:
        raise ApiError(502, "telemetryError", f"Live telemetry is unavailable: {exc}") from exc
    finally:
        await source.aclose()
    incidents = []
    for incident in found:
        ref = f"{incident.incidentId}.json.gz"
        path = snapshotPath(svc.settings, ref)
        assert snapshot is not None
        snapshot.save(path)
        incident = incident.model_copy(update={"telemetryRef": f"snapshot:{ref}", "origin": "lab"})
        await svc.incidents.upsert(incident)
        incidents.append(incident)
    return {"incidents": incidents}


def _health(errorRate: float | None, p95: float | None) -> str:
    if errorRate is None:
        return "unknown"
    if errorRate > 0.5:
        return "down"
    return "degraded" if errorRate > 0.05 or (p95 or 0) > 2000 else "healthy"


@router.get("/overview")
async def overview(svc: Svc):
    incidents, _ = await svc.incidents.list(limit=100, offset=0, status="open")
    active = len(incidents) + len((await svc.incidents.list(limit=100, offset=0, status="investigating"))[0])
    source = openLiveSource(svc.settings)
    try:
        availability = await source.availability()
        end = time.time()
        window = TimeWindow.fromEpoch(end - 120, end)
        health = []
        if availability.metrics:
            byService: dict[str, dict[str, float]] = {}
            for s in await source.getMetricSeries(window):
                if s.values:
                    byService.setdefault(s.service, {})[s.metric] = s.values[-1]
            for name, m in sorted(byService.items()):
                rate = m.get("requestRate")
                err = m.get("errorRate")
                p95 = m.get("latencyP95Ms")
                health.append(
                    {
                        "name": name,
                        "health": _health(err, p95),
                        "errorRate": err,
                        "p95Ms": p95,
                        "requestsPerSecond": rate,
                    }
                )
        return {
            "services": health,
            "telemetry": availability.model_dump(),
            "liveSource": availability.metrics or availability.traces or availability.logs,
            "activeIncidents": active,
        }
    except TelemetryError as exc:
        return {
            "services": [],
            "telemetry": {"metrics": False, "traces": False, "logs": False, "changeEvents": False, "notes": [str(exc)]},
            "liveSource": False,
            "activeIncidents": active,
        }
    finally:
        await source.aclose()
