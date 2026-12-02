"""A MockProvider handler that behaves like a competent model, reading evidence IDs from the prompt."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel

from tracebackEngine.evidence.semantic import JudgeResponse
from tracebackEngine.investigation.llmSchemas import (
    ClaimProposal,
    ConclusionResponse,
    HypothesesResponse,
    HypothesisProposal,
    StepResponse,
)

_EVIDENCE_LINE = re.compile(r"^\[(ev_[0-9a-f]{16})\] (\S+) \| (\S+) \| (\w+):", re.MULTILINE)


def evidenceInPrompt(user: str) -> list[tuple[str, str, str, str]]:
    return _EVIDENCE_LINE.findall(user)


def idsFor(user: str, service: str, finding: str | None = "anomalous", limit: int = 3) -> list[str]:
    rows = [r for r in evidenceInPrompt(user) if r[1] == service and (finding is None or r[3] == finding)]
    return [r[0] for r in rows[:limit]]


class ScriptedModel:
    """Callable handler for MockProvider. `steps` is the list of tool calls to request, in order."""

    def __init__(
        self,
        rootCause: str,
        hypotheses: list[str] | None = None,
        steps: list[tuple[str, dict[str, Any]]] | None = None,
    ):
        self.rootCause = rootCause
        self.hypothesisServices = hypotheses or [rootCause]
        self.steps = list(steps or [])

    def __call__(self, system: str, user: str, responseModel: type[BaseModel]) -> BaseModel:
        if responseModel is HypothesesResponse:
            return HypothesesResponse(
                hypotheses=[
                    HypothesisProposal(service=s, mechanism=f"{s} is degraded and its callers inherit the failure.")
                    for s in self.hypothesisServices
                ]
            )
        if responseModel is StepResponse:
            if not self.steps:
                return StepResponse(action="conclude", justification="Evidence is sufficient.")
            tool, args = self.steps.pop(0)
            return StepResponse(action="callTool", tool=tool, arguments=args, justification=f"Check {tool}.")
        if responseModel is ConclusionResponse:
            ids = idsFor(user, self.rootCause)
            hypId = self._hypothesisId(user)
            return ConclusionResponse(
                selectedHypothesisId=hypId,
                mechanism=f"{self.rootCause} degraded and propagated errors to its callers.",
                claims=[
                    ClaimProposal(
                        text=f"{self.rootCause} shows anomalous behaviour.", evidenceIds=ids[:2], kind="observed"
                    )
                ],
                recommendedNextSteps=["Review recent changes to the affected service."],
            )
        if responseModel is JudgeResponse:
            return JudgeResponse(verdict="supported", rationale="cited evidence matches")
        raise AssertionError(f"unexpected response model {responseModel}")

    def _hypothesisId(self, user: str) -> str:
        for m in re.finditer(r"- (h\d+) service=(\S+)", user):
            if m.group(2) == self.rootCause:
                return m.group(1)
        return "h1"
