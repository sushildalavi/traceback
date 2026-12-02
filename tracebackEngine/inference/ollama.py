from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from tracebackEngine.contracts import LlmError, LlmResult, LlmUsage
from tracebackEngine.inference.errors import LlmOutputError
from tracebackEngine.inference.system import freeMemoryGb
from tracebackEngine.schemas import ModelConfig
from tracebackEngine.settings import InferenceSettings

_RETRYABLE_STATUS = {429, 502, 503, 504}


class OllamaProvider:
    """Local Ollama /api/chat with schema-constrained JSON output.

    Transport-level failures (connection reset, timeouts, 5xx) are retried with exponential
    backoff here; invalid model output is not, because the investigation loop owns that retry
    budget. Asyncio cancellation propagates untouched.
    """

    def __init__(
        self,
        settings: InferenceSettings,
        client: httpx.AsyncClient | None = None,
        memoryProbe: Callable[[], float | None] = freeMemoryGb,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        transportRetries: int = 2,
        backoffSeconds: float = 0.5,
    ):
        self._settings = settings
        self._client = client or httpx.AsyncClient(base_url=settings.baseUrl)
        self._ownsClient = client is None
        self._memoryProbe = memoryProbe
        self._sleep = sleep
        self._transportRetries = transportRetries
        self._backoff = backoffSeconds
        self._ready = False
        self.config = ModelConfig(
            provider="ollama",
            model=settings.model,
            temperature=settings.temperature,
            seed=settings.seed,
            contextTokens=settings.contextTokens,
        )

    async def _request(
        self,
        method: str,
        path: str,
        timeout: float,  # noqa: ASYNC109 - passed to httpx per request
        **kwargs: Any,
    ) -> httpx.Response:
        attempt = 0
        while True:
            try:
                response = await self._client.request(method, path, timeout=timeout, **kwargs)
                if response.status_code in _RETRYABLE_STATUS and attempt < self._transportRetries:
                    raise httpx.TransportError(f"HTTP {response.status_code}")
                return response
            except httpx.ConnectError as exc:
                if attempt >= self._transportRetries:
                    raise LlmError(f"Ollama is not reachable at {self._settings.baseUrl}: {exc}") from exc
            except httpx.TimeoutException as exc:
                if attempt >= self._transportRetries:
                    raise LlmError(f"Ollama request timed out after {timeout:.0f}s") from exc
            except httpx.TransportError as exc:
                if attempt >= self._transportRetries:
                    raise LlmError(f"Ollama transport error: {exc}") from exc
            await self._sleep(self._backoff * (2**attempt))
            attempt += 1

    async def _ensureReady(self, timeout: float) -> None:  # noqa: ASYNC109
        if self._ready:
            return
        tags = await self._request("GET", "/api/tags", timeout=min(timeout, 10.0))
        if tags.status_code != 200:
            raise LlmError(f"Ollama /api/tags returned HTTP {tags.status_code}")
        names = {m.get("name") for m in tags.json().get("models", [])}
        if self._settings.model not in names:
            raise LlmError(
                f"Model {self._settings.model!r} is not installed in Ollama; run `ollama pull {self._settings.model}`"
            )
        loaded = await self._request("GET", "/api/ps", timeout=min(timeout, 10.0))
        running = {m.get("name") for m in loaded.json().get("models", [])} if loaded.status_code == 200 else set()
        if self._settings.model not in running:
            free = self._memoryProbe()
            if free is not None and free < self._settings.minFreeMemoryGb:
                raise LlmError(
                    f"Only {free:.1f} GB memory available; {self._settings.minFreeMemoryGb:.1f} GB required to load "
                    f"{self._settings.model}. Close other applications or lower TRACEBACK_LLM_MINFREEMEMORYGB."
                )
        self._ready = True

    async def generateStructured(
        self,
        system: str,
        user: str,
        responseModel: type[BaseModel],
        *,
        maxGeneratedTokens: int,
        timeoutSeconds: float,
    ) -> LlmResult:
        timeout = min(timeoutSeconds, self._settings.requestTimeoutSeconds)
        await self._ensureReady(timeout)
        payload = {
            "model": self._settings.model,
            "stream": False,
            "format": responseModel.model_json_schema(),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {
                "temperature": self._settings.temperature,
                "seed": self._settings.seed,
                "num_ctx": self._settings.contextTokens,
                "num_predict": maxGeneratedTokens,
            },
        }
        response = await self._request("POST", "/api/chat", timeout=timeout, json=payload)
        if response.status_code == 404:
            self._ready = False
            raise LlmError(f"Ollama does not have model {self._settings.model!r}")
        if response.status_code != 200:
            raise LlmError(f"Ollama /api/chat returned HTTP {response.status_code}: {response.text[:200]}")
        body = response.json()
        usage = LlmUsage(
            promptTokens=int(body.get("prompt_eval_count", 0)), generatedTokens=int(body.get("eval_count", 0))
        )
        raw = str(body.get("message", {}).get("content", ""))
        if body.get("done_reason") == "length":
            raise LlmOutputError("model output was truncated at the token limit", usage, raw)
        try:
            parsed = responseModel.model_validate(json.loads(raw))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise LlmOutputError(f"model output is not valid {responseModel.__name__} JSON", usage, raw) from exc
        return LlmResult(parsed=parsed, usage=usage, rawText=raw)

    async def aclose(self) -> None:
        if self._ownsClient:
            await self._client.aclose()
