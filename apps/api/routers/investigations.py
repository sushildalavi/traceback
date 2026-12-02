from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse

from apps.api.deps import Services, services
from apps.api.errors import ApiError, notFound
from apps.api.schemas import (
    FeedbackRequest,
    InvestigationSummary,
    Page,
    StartInvestigationRequest,
    StartInvestigationResponse,
)
from tracebackEngine.persistence import models as m
from tracebackEngine.persistence.repositories import TERMINAL_STAGES
from tracebackEngine.schemas import Hypothesis, InvestigationBudget, InvestigationState

router = APIRouter(prefix="/api/v1", tags=["investigations"])
Svc = Annotated[Services, Depends(services)]

_POLL_SECONDS = 0.5
_HEARTBEAT_SECONDS = 15.0


def _summary(inv: m.Investigation) -> InvestigationSummary:
    diagnosis = (inv.state or {}).get("diagnosis") or {}
    return InvestigationSummary(
        investigationId=inv.investigationId,
        incidentId=inv.incidentId,
        stage=inv.stage,
        cancelRequested=inv.cancelRequested,
        startedAt=inv.startedAt,
        completedAt=inv.completedAt,
        outcome=diagnosis.get("outcome"),
        rootCauseService=diagnosis.get("rootCauseService"),
        confidenceLevel=diagnosis.get("confidenceLevel"),
    )


async def _require(svc: Services, investigationId: str) -> m.Investigation:
    inv = await svc.investigations.get(investigationId)
    if inv is None:
        raise notFound("Investigation", investigationId)
    return inv


@router.post("/incidents/{incidentId}/investigations", status_code=202, response_model=StartInvestigationResponse)
async def startInvestigation(incidentId: str, svc: Svc, body: StartInvestigationRequest | None = None):
    if await svc.incidents.get(incidentId) is None:
        raise notFound("Incident", incidentId)
    overrides = (body or StartInvestigationRequest()).model_dump(exclude_none=True)
    budget = InvestigationBudget(**overrides)
    investigationId, created = await svc.investigations.start(incidentId, budget)
    return StartInvestigationResponse(investigationId=investigationId, created=created)


@router.get("/investigations", response_model=Page[InvestigationSummary])
async def listInvestigations(
    svc: Svc,
    incidentId: str | None = Query(None, max_length=80),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
):
    if incidentId:
        rows = await svc.investigations.listForIncident(incidentId)
        return Page(
            items=[_summary(r) for r in rows[offset : offset + limit]], total=len(rows), limit=limit, offset=offset
        )
    rows, total = await svc.investigations.listRecent(limit, offset)
    return Page(items=[_summary(r) for r in rows], total=total, limit=limit, offset=offset)


@router.get("/investigations/{investigationId}", response_model=InvestigationState)
async def getInvestigation(investigationId: str, svc: Svc):
    inv = await _require(svc, investigationId)
    if inv.state:
        return InvestigationState.model_validate(inv.state)
    return InvestigationState(investigationId=inv.investigationId, incidentId=inv.incidentId)


@router.get("/investigations/{investigationId}/hypotheses", response_model=list[Hypothesis])
async def listHypotheses(investigationId: str, svc: Svc):
    state = await getInvestigation(investigationId, svc)
    return sorted(state.hypotheses, key=lambda h: h.score, reverse=True)


@router.post("/investigations/{investigationId}/cancel", status_code=202)
async def cancelInvestigation(investigationId: str, svc: Svc):
    await _require(svc, investigationId)
    if not await svc.investigations.requestCancel(investigationId):
        raise ApiError(409, "alreadyFinished", "Investigation has already finished")
    return {"investigationId": investigationId, "cancelRequested": True}


@router.post("/investigations/{investigationId}/feedback", status_code=201)
async def submitFeedback(investigationId: str, body: FeedbackRequest, svc: Svc):
    await _require(svc, investigationId)
    feedbackId = await svc.investigations.addFeedback(investigationId, body.verdict, body.comment)
    return {"feedbackId": feedbackId}


@router.get("/investigations/{investigationId}/events")
async def streamEvents(
    investigationId: str,
    request: Request,
    svc: Svc,
    after: int = Query(0, ge=0),
    lastEventId: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
):
    """Server-Sent Events. Every event carries its persisted sequence as the SSE id, so a reconnecting
    EventSource (which sends Last-Event-ID) resumes exactly where it stopped; history is never lost."""
    await _require(svc, investigationId)
    cursor = after
    if lastEventId and lastEventId.isdigit():
        cursor = max(cursor, int(lastEventId))

    async def generate() -> AsyncIterator[str]:
        nonlocal cursor
        idle = 0.0
        yield "retry: 2000\n\n"
        while True:
            if await request.is_disconnected():
                return
            events = await svc.investigations.eventsAfter(investigationId, cursor)
            for event in events:
                cursor = event.sequence
                yield f"id: {event.sequence}\nevent: {event.kind.value}\ndata: {event.model_dump_json()}\n\n"
            if events:
                idle = 0.0
                continue
            inv = await svc.investigations.get(investigationId)
            if inv is None or inv.stage in TERMINAL_STAGES:
                # Re-check once: events written in the same transaction as the terminal stage.
                if not await svc.investigations.eventsAfter(investigationId, cursor):
                    yield f"event: end\ndata: {json.dumps({'stage': inv.stage if inv else 'deleted'})}\n\n"
                    return
                continue
            await asyncio.sleep(_POLL_SECONDS)
            idle += _POLL_SECONDS
            if idle >= _HEARTBEAT_SECONDS:
                idle = 0.0
                yield ": keep-alive\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
