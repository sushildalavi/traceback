"""PostgreSQL implementations of the engine's EventSink and CheckpointStore contracts."""

from __future__ import annotations

from typing import Any

from tracebackEngine.persistence.repositories import InvestigationRepository
from tracebackEngine.schemas import InvestigationEvent, InvestigationState


class PgEventSink:
    def __init__(self, repo: InvestigationRepository, investigationId: str):
        self.repo = repo
        self.investigationId = investigationId

    async def emit(self, kind: str, summary: str, data: dict[str, Any] | None = None) -> InvestigationEvent:
        return await self.repo.appendEvent(self.investigationId, kind, summary, data or {})

    async def isCancelled(self) -> bool:
        return await self.repo.isCancelRequested(self.investigationId)


class PgCheckpointStore:
    def __init__(self, repo: InvestigationRepository):
        self.repo = repo

    async def load(self, investigationId: str) -> InvestigationState | None:
        return await self.repo.loadState(investigationId)

    async def save(self, state: InvestigationState) -> None:
        await self.repo.saveState(state)
