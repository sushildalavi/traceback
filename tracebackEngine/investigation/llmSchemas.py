"""Structured outputs requested from the language model. Extra keys are ignored, not trusted."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LlmModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _stripBrackets(value: Any) -> Any:
    """Models often echo IDs as shown in the prompt, i.e. "[ev_...]"; the brackets are formatting only."""
    if isinstance(value, list):
        return [v.strip().strip("[]").strip() if isinstance(v, str) else v for v in value]
    return value


class HypothesisProposal(LlmModel):
    service: str
    mechanism: str = Field(description="one or two sentences: what failed and how it produces the symptoms")
    missingInformation: list[str] = Field(default_factory=list)
    proposedChecks: list[str] = Field(default_factory=list)


class HypothesesResponse(LlmModel):
    hypotheses: list[HypothesisProposal] = Field(min_length=1, max_length=6)


class Assessment(LlmModel):
    hypothesisId: str
    relation: Literal["supports", "contradicts", "neutral"]
    evidenceIds: list[str] = Field(default_factory=list)
    reason: str = ""

    _normalizeIds = field_validator("evidenceIds", mode="before")(_stripBrackets)


class StepResponse(LlmModel):
    assessments: list[Assessment] = Field(default_factory=list)
    action: Literal["callTool", "conclude"]
    tool: str = ""
    arguments: dict[str, Any] = Field(default_factory=dict)
    justification: str = ""

    @field_validator("arguments", mode="before")
    @classmethod
    def _decodeArguments(cls, v: Any) -> Any:
        if isinstance(v, str):
            try:
                return json.loads(v) if v.strip() else {}
            except json.JSONDecodeError:
                return {"_unparsed": v}
        return {} if v is None else v


class ClaimProposal(LlmModel):
    text: str
    evidenceIds: list[str] = Field(default_factory=list)
    kind: Literal["observed", "inferred"] = "inferred"

    _normalizeIds = field_validator("evidenceIds", mode="before")(_stripBrackets)


class ConclusionResponse(LlmModel):
    selectedHypothesisId: str
    mechanism: str
    claims: list[ClaimProposal] = Field(min_length=1, max_length=8)
    missingInformation: list[str] = Field(default_factory=list)
    recommendedNextSteps: list[str] = Field(default_factory=list)
