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


def _rankerLabel(name: str) -> str:
    variants = {
        "-placebo": "window before the fault",
        "-offset+60s": "start 60 s late",
        "-offset-60s": "start 60 s early",
    }
    found = next((text for key, text in variants.items() if key in name), "start time as given")
    return found


def _loadRankerRuns(directory: str) -> list[dict]:
    """One row per ranker or agent result file, with the numbers the runner wrote. Nothing is recomputed."""
    rows: list[dict] = []
    for f in sorted(Path(directory).glob("rankers-*.json")):
        try:
            data = json.loads(f.read_text())
            metrics = data["results"]["signatureRanking"]
            rows.append(
                {
                    "kind": "ranker",
                    "suite": data["suite"],
                    "split": data["split"],
                    "variant": _rankerLabel(f.stem),
                    "cases": data["cases"],
                    "top1": metrics["top1"],
                    "top3": metrics["top3"],
                    "mrr": metrics["mrr"],
                    "top1Interval": metrics.get("ci95", {}).get("top1"),
                }
            )
        except (OSError, ValueError, KeyError):
            continue
    for f in sorted(Path(directory).glob("agent-*.json")):
        try:
            data = json.loads(f.read_text())
            s = data["summary"]
            rows.append(
                {
                    "kind": "agent",
                    "suite": data["suite"],
                    "split": data["split"],
                    "variant": "model decides" if "agentDecides" in f.stem else "ranker decides, model verifies",
                    "cases": s["cases"],
                    "top1": s["top1"],
                    "abstention": s["abstention"],
                    "selectiveAccuracy": s["selectiveAccuracy"],
                    "rankerTop1": s["rankerTop1"],
                }
            )
        except (OSError, ValueError, KeyError):
            continue
    unique = {(r["kind"], r["suite"], r["split"], r["variant"]): r for r in rows}  # later files win
    return list(unique.values())


@router.get("/evaluations/rankers")
async def rankerRuns(svc: Svc):
    return await asyncio.to_thread(_loadRankerRuns, svc.settings.evaluationResultsDir)


@router.get("/evaluations")
async def evaluations(svc: Svc):
    """Serves result files exactly as written by the experiment runner; nothing is computed or filled in here."""
    return await asyncio.to_thread(_loadRuns, svc.settings.evaluationResultsDir)
