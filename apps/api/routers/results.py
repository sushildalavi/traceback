"""Diagnosis report export and benchmark results."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse

from apps.api.deps import Services, services
from apps.api.errors import ApiError, notFound
from tracebackEngine.reporting.builder import buildReport, renderMarkdown
from tracebackEngine.schemas import IncidentReport, InvestigationState

router = APIRouter(prefix="/api/v1", tags=["results"])
Svc = Annotated[Services, Depends(services)]


@router.get("/investigations/{investigationId}/report", response_model=None)
async def report(investigationId: str, svc: Svc, format: str = Query("json", pattern="^(json|markdown)$")):
    inv = await svc.investigations.get(investigationId)
    if inv is None:
        raise notFound("Investigation", investigationId)
    state = InvestigationState.model_validate(inv.state) if inv.state else None
    if state is None or state.diagnosis is None:
        raise ApiError(409, "noDiagnosis", "The investigation has not produced a diagnosis yet")
    incident = await svc.incidents.get(inv.incidentId)
    if incident is None:
        raise notFound("Incident", inv.incidentId)
    built: IncidentReport = buildReport(incident, state)
    if format == "markdown":
        return PlainTextResponse(renderMarkdown(built), media_type="text/markdown")
    return built


def _loadRuns(directory: str) -> list[dict]:
    runs = []
    for f in sorted(Path(directory).glob("*/results.json"), reverse=True):
        try:
            runs.append(json.loads(f.read_text()))
        except (OSError, json.JSONDecodeError):
            continue
    return runs


@router.get("/evaluations")
async def evaluations(svc: Svc):
    """Serves result files exactly as written by the experiment runner; nothing is computed or filled in here."""
    return await asyncio.to_thread(_loadRuns, svc.settings.evaluationResultsDir)
