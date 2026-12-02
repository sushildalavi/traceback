from __future__ import annotations

from tracebackEngine.contracts import LlmError, LlmUsage


class LlmOutputError(LlmError):
    """The model answered, but not with valid JSON for the requested schema. Tokens were still spent."""

    def __init__(self, message: str, usage: LlmUsage | None = None, rawText: str = ""):
        super().__init__(message)
        self.usage = usage or LlmUsage()
        self.rawText = rawText


def estimateTokens(text: str) -> int:
    return max(1, len(text) // 4)
