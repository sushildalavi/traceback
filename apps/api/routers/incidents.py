from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from apps.api.deps import Services, services
from apps.api.errors import notFound
from apps.api.schemas import Page
from tracebackEngine.schemas import EvidenceRecord, IncidentRecord

router = APIRouter(prefix="/api/v1", tags=["incidents"])
Svc = Annotated[Services, Depends(services)]


@router.get("/incidents", response_model=Page[IncidentRecord])
async def listIncidents(
    svc: Svc,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    status: str | None = Query(None, pattern="^(open|investigating|diagnosed|abstained|closed)$"),
    severity: str | None = Query(None, pattern="^(low|medium|high|critical)$"),
    q: str | None = Query(None, max_length=100),
):
    items, total = await svc.incidents.list(limit=limit, offset=offset, status=status, severity=severity, query=q)
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get("/incidents/{incidentId}", response_model=IncidentRecord)
async def getIncident(incidentId: str, svc: Svc):
    incident = await svc.incidents.get(incidentId)
    if incident is None:
        raise notFound("Incident", incidentId)
    return incident


@router.get("/incidents/{incidentId}/evidence", response_model=Page[EvidenceRecord])
async def listEvidence(
    incidentId: str,
    svc: Svc,
    service: str | None = Query(None, max_length=120),
    sourceType: str | None = Query(None, pattern="^(metric|log|trace|deployment|config|source|topology|derived)$"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    if await svc.incidents.get(incidentId) is None:
        raise notFound("Incident", incidentId)
    items, total = await svc.investigations.evidenceFor(
        incidentId, service=service, sourceType=sourceType, limit=limit, offset=offset
    )
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get("/evidence/{evidenceId}", response_model=EvidenceRecord)
async def getEvidence(evidenceId: str, svc: Svc):
    record = await svc.investigations.evidenceById(evidenceId)
    if record is None:
        raise notFound("Evidence", evidenceId)
    return record
