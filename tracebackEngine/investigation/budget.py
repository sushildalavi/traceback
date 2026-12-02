from __future__ import annotations

import time

from pydantic import BaseModel

from tracebackEngine.contracts import LlmError, LlmProvider, LlmResult, LlmUsage
from tracebackEngine.inference.errors import LlmOutputError
from tracebackEngine.schemas import InvestigationBudget, InvestigationState, ModelConfig


class BudgetExhausted(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class BudgetGuard:
    """Tracks consumption against an InvestigationBudget and records it in the checkpointed state.

    maxPromptTokens / maxGeneratedTokens bound a single model call (prompt size via context
    selection, output via num_predict); the run-wide cap is that value times maxModelInvocations.
    """

    def __init__(self, budget: InvestigationBudget, state: InvestigationState):
        self.budget = budget
        self.state = state
        self._origin = time.monotonic() - state.usage.elapsedSeconds

    def elapsed(self) -> float:
        value = time.monotonic() - self._origin
        self.state.usage.elapsedSeconds = value
        return value

    def remainingSeconds(self) -> float:
        return self.budget.maxDurationSeconds - self.elapsed()

    def exhaust(self, reason: str) -> BudgetExhausted:
        self.state.usage.exhaustedReason = self.state.usage.exhaustedReason or reason
        return BudgetExhausted(reason)

    def checkTime(self) -> None:
        if self.remainingSeconds() <= 0:
            raise self.exhaust("maxDurationSeconds")

    def checkModel(self) -> None:
        u, b = self.state.usage, self.budget
        self.checkTime()
        if u.modelInvocations >= b.maxModelInvocations:
            raise self.exhaust("maxModelInvocations")
        if u.promptTokens >= b.maxPromptTokens * b.maxModelInvocations:
            raise self.exhaust("maxPromptTokens")
        if u.generatedTokens >= b.maxGeneratedTokens * b.maxModelInvocations:
            raise self.exhaust("maxGeneratedTokens")

    def checkTool(self) -> None:
        self.checkTime()
        if self.state.usage.toolCalls >= self.budget.maxToolCalls:
            raise self.exhaust("maxToolCalls")

    def modelCallsLeft(self) -> int:
        return self.budget.maxModelInvocations - self.state.usage.modelInvocations

    def account(self, usage: LlmUsage) -> None:
        self.state.usage.promptTokens += usage.promptTokens
        self.state.usage.generatedTokens += usage.generatedTokens


class BudgetedLlm:
    """LlmProvider facade that charges every call to the guard (used for claim judging)."""

    def __init__(self, llm: LlmProvider, guard: BudgetGuard, timeoutSeconds: float, maxCalls: int | None = None):
        self._llm, self._guard, self._timeout, self._maxCalls = llm, guard, timeoutSeconds, maxCalls
        self._calls = 0
        self.config: ModelConfig = llm.config

    async def generateStructured(
        self, system: str, user: str, responseModel: type[BaseModel], *, maxGeneratedTokens: int, timeoutSeconds: float
    ) -> LlmResult:
        if self._maxCalls is not None and self._calls >= self._maxCalls:
            raise LlmError("judge call allowance used")
        try:
            self._guard.checkModel()
        except BudgetExhausted as exc:
            raise LlmError(f"budget exhausted: {exc.reason}") from exc
        self._calls += 1
        self._guard.state.usage.modelInvocations += 1
        timeout = min(self._timeout, timeoutSeconds, max(1.0, self._guard.remainingSeconds()))
        try:
            result = await self._llm.generateStructured(
                system,
                user,
                responseModel,
                maxGeneratedTokens=min(maxGeneratedTokens, self._guard.budget.maxGeneratedTokens),
                timeoutSeconds=timeout,
            )
        except LlmOutputError as exc:
            self._guard.account(exc.usage)
            raise
        self._guard.account(result.usage)
        return result

    async def aclose(self) -> None:  # lifecycle belongs to the caller
        return None
