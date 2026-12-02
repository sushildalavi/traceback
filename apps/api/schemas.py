"""Request/response envelopes that exist only at the HTTP boundary."""

from __future__ import annotations

from datetime import datetime

from pydantic import Field

from tracebackEngine.schemas import Model


class Page[T](Model):
    items: list[T]
    total: int
    limit: int
    offset: int


class InvestigationSummary(Model):
    investigationId: str
    incidentId: str
    stage: str
    cancelRequested: bool
    startedAt: datetime
    completedAt: datetime | None
    outcome: str | None = None
    rootCauseService: str | None = None
    confidenceLevel: str | None = None


class StartInvestigationRequest(Model):
    maxToolCalls: int | None = Field(default=None, ge=1, le=40)
    maxModelInvocations: int | None = Field(default=None, ge=1, le=40)
    maxDurationSeconds: float | None = Field(default=None, ge=10, le=1800)


class StartInvestigationResponse(Model):
    investigationId: str
    created: bool


class FeedbackRequest(Model):
    verdict: str = Field(pattern="^(correct|incorrect|partial)$")
    comment: str | None = Field(default=None, max_length=2000)
