from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from tracebackEngine.contracts import LlmError, LlmResult, LlmUsage
from tracebackEngine.inference.errors import LlmOutputError, estimateTokens
from tracebackEngine.schemas import ModelConfig

Scripted = BaseModel | dict[str, Any] | str | Exception
Handler = Callable[[str, str, type[BaseModel]], Scripted]


@dataclass
class MockCall:
    system: str
    user: str
    responseModel: type[BaseModel]
    maxGeneratedTokens: int


class MockProvider:
    """Deterministic provider for tests. Responses come from a FIFO script or a handler.

    A scripted item may be a model instance, a dict (validated), raw text (parsed as JSON, so
    malformed text exercises the failure path) or an exception (raised as is).
    """

    def __init__(self, responses: list[Scripted] | None = None, handler: Handler | None = None, model: str = "mock"):
        self.config = ModelConfig(provider="mock", model=model)
        self.script: list[Scripted] = list(responses or [])
        self.handler = handler
        self.calls: list[MockCall] = []
        self.closed = False

    def enqueue(self, *items: Scripted) -> None:
        self.script.extend(items)

    async def generateStructured(
        self,
        system: str,
        user: str,
        responseModel: type[BaseModel],
        *,
        maxGeneratedTokens: int,
        timeoutSeconds: float,
    ) -> LlmResult:
        self.calls.append(MockCall(system, user, responseModel, maxGeneratedTokens))
        if self.handler is not None:
            item = self.handler(system, user, responseModel)
        elif self.script:
            item = self.script.pop(0)
        else:
            raise LlmError("mock script exhausted")
        if isinstance(item, Exception):
            raise item
        raw = (
            item
            if isinstance(item, str)
            else (item.model_dump_json() if isinstance(item, BaseModel) else json.dumps(item))
        )
        usage = LlmUsage(promptTokens=estimateTokens(system + user), generatedTokens=estimateTokens(raw))
        try:
            parsed = item if isinstance(item, responseModel) else responseModel.model_validate_json(raw)
        except ValidationError as exc:
            raise LlmOutputError(f"mock output failed validation: {exc.error_count()} error(s)", usage, raw) from exc
        return LlmResult(parsed=parsed, usage=usage, rawText=raw)

    async def aclose(self) -> None:
        self.closed = True
