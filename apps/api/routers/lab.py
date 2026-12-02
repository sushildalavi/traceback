"""Laboratory proxy and post-hoc ground-truth comparison.

Controls are refused unless TRACEBACK_ENABLE_LAB_CONTROLS=true. Ground truth lives in a directory the
investigation engine never reads; it is revealed only after the incident has a finished investigation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends

from apps.api.deps import Services, services
from apps.api.errors import ApiError, notFound
from tracebackEngine.schemas import IncidentRecord

router = APIRouter(prefix="/api/v1/lab", tags=["lab"])
Svc = Annotated[Services, Depends(services)]

DEFAULT_TIMINGS = {"baselineSeconds": 60.0, "faultSeconds": 90.0, "recoverySeconds": 30.0, "rps": 8.0}
MAX_FAULT_SECONDS = 600


def _requireEnabled(svc: Services) -> None:
    if not svc.settings.enableLabControls:
        raise ApiError(403, "labDisabled", "Laboratory controls are disabled (set TRACEBACK_ENABLE_LAB_CONTROLS=true)")


async def _call(svc: Services, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    _requireEnabled(svc)
    try:
        async with httpx.AsyncClient(base_url=svc.settings.labControlUrl, timeout=15) as client:
            res = await client.request(method, path, json=body)
    except httpx.HTTPError as exc:
        raise ApiError(502, "labUnreachable", "The laboratory control service is not reachable") from exc
    if res.status_code >= 400:
        detail = (
            res.json().get("detail", res.text)
            if res.headers.get("content-type", "").startswith("application/json")
            else res.text
        )
        raise ApiError(res.status_code if res.status_code in (403, 404, 409) else 502, "labError", str(detail))
    return res.json()


@router.get("/status")
async def status(svc: Svc):
    if not svc.settings.enableLabControls:
        return {
            "enabled": False,
            "reachable": False,
            "scenarios": [],
            "run": None,
            "note": "Laboratory controls are disabled. Start the demo with `make demo`.",
        }
    try:
        scenarios = await _call(svc, "GET", "/scenarios")
    except ApiError as exc:
        if exc.code == "labUnreachable":
            return {"enabled": True, "reachable": False, "scenarios": [], "run": None, "note": None}
        raise
    try:
        run = await _call(svc, "GET", "/runs/current")
    except ApiError:
        run = None
    return {
        "enabled": True,
        "reachable": True,
        "scenarios": [
            {"id": s["scenarioId"], "title": s["scenarioId"], "description": s["description"]} for s in scenarios
        ],
        "run": run,
        "note": None,
    }


@router.post("/scenarios/{scenarioId}/start", status_code=202)
async def start(scenarioId: str, svc: Svc):
    return await _call(svc, "POST", "/runs", {"scenarioId": scenarioId, **DEFAULT_TIMINGS})


@router.post("/reset")
async def reset(svc: Svc):
    return await _call(svc, "POST", "/reset")


def _truthFiles(directory: str) -> list[dict[str, Any]]:
    out = []
    for f in sorted(Path(directory).glob("run_*.json")):
        try:
            out.append(json.loads(f.read_text()))
        except (OSError, json.JSONDecodeError):
            continue
    return out


def _matchTruth(incident: IncidentRecord, truths: list[dict[str, Any]]) -> dict[str, Any] | None:
    start, end = incident.window.startEpoch, incident.window.endEpoch
    best, bestOverlap = None, 0.0
    for t in truths:
        overlap = min(end, t["faultEnd"]) - max(start, t["faultStart"])
        if overlap > bestOverlap:
            best, bestOverlap = t, overlap
    return best


@router.get("/groundTruth/{incidentId}")
async def groundTruth(incidentId: str, svc: Svc):
    incident = await svc.incidents.get(incidentId)
    if incident is None:
        raise notFound("Incident", incidentId)
    runs = await svc.investigations.listForIncident(incidentId)
    done = [r for r in runs if r.stage == "completed"]
    if not done:
        raise ApiError(409, "investigationNotFinished", "Ground truth is revealed only after an investigation finishes")
    truth = _matchTruth(incident, _truthFiles(svc.settings.groundTruthDir))
    if truth is None or not truth.get("rootCauses"):
        return {"available": False}
    primary = next((c for c in truth["rootCauses"] if c.get("role") == "primary"), truth["rootCauses"][0])
    diagnosis = (done[0].state or {}).get("diagnosis") or {}
    answered = diagnosis.get("rootCauseService")
    return {
        "available": True,
        "scenarioId": truth["scenarioId"],
        "rootCauseService": primary["service"],
        "component": primary["component"],
        "faultType": primary["faultType"],
        "matches": None if answered is None else answered == primary["service"],
    }
