"""Shared JSON-over-HTTP helper for the live telemetry sources.

Every failure mode of a backend (unreachable, timeout, non-200, non-JSON, wrong shape) becomes a
TelemetryError. Nothing is ever substituted for a failed read.
"""

from __future__ import annotations

from typing import Any

import httpx

from tracebackEngine.telemetry import TelemetryError


class JsonClient:
    def __init__(self, baseUrl: str, *, timeoutSeconds: float = 10.0, client: httpx.AsyncClient | None = None):
        self.baseUrl = baseUrl.rstrip("/")
        self._owned = client is None
        self._client = client or httpx.AsyncClient(timeout=timeoutSeconds)
        self.timeoutSeconds = timeoutSeconds

    async def aclose(self) -> None:
        if self._owned:
            await self._client.aclose()

    async def getJson(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.baseUrl}{path}"
        try:
            response = await self._client.get(url, params=params, timeout=self.timeoutSeconds)
        except httpx.TimeoutException as exc:
            raise TelemetryError(f"timeout reading {url}") from exc
        except httpx.HTTPError as exc:
            raise TelemetryError(f"cannot reach {url}: {exc.__class__.__name__}") from exc
        if response.status_code != 200:
            raise TelemetryError(f"{url} returned HTTP {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except ValueError as exc:
            raise TelemetryError(f"{url} returned a body that is not JSON") from exc

    async def getText(self, path: str) -> str:
        url = f"{self.baseUrl}{path}"
        try:
            response = await self._client.get(url, timeout=self.timeoutSeconds)
        except httpx.HTTPError as exc:
            raise TelemetryError(f"cannot reach {url}: {exc.__class__.__name__}") from exc
        if response.status_code != 200:
            raise TelemetryError(f"{url} returned HTTP {response.status_code}")
        return response.text


def asDict(payload: Any, what: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise TelemetryError(f"{what}: expected a JSON object")
    return payload


def toFloat(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
