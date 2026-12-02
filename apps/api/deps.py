from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from tracebackEngine.persistence.repositories import IncidentRepository, InvestigationRepository, JobQueue
from tracebackEngine.settings import Settings


@dataclass
class Services:
    settings: Settings
    incidents: IncidentRepository
    investigations: InvestigationRepository
    jobs: JobQueue


def services(request: Request) -> Services:
    return request.app.state.services
