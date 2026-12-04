from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx

from lab.faultScenarios.scenarios import Action

SERVICE_URLS = {
    "gateway": os.environ.get("GATEWAY_URL", "http://127.0.0.1:8080"),
    "checkout": os.environ.get("CHECKOUT_URL", "http://127.0.0.1:8081"),
    "inventory": os.environ.get("INVENTORY_URL", "http://127.0.0.1:8082"),
    "payment": os.environ.get("PAYMENT_URL", "http://127.0.0.1:8083"),
}


class ServiceControl:
    def __init__(self, urls: dict[str, str] | None = None, client: httpx.AsyncClient | None = None):
        self.urls = urls or SERVICE_URLS
        self._client = client or httpx.AsyncClient(timeout=10.0)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def apply(self, action: Action, ttlSeconds: float) -> None:
        path, key = ("/internal/config", "values") if action.kind == "config" else ("/internal/faults", "faults")
        response = await self._client.put(
            f"{self.urls[action.service]}{path}", json={key: action.payload, "ttlSeconds": ttlSeconds}
        )
        response.raise_for_status()

    async def resetAll(self) -> None:
        responses = await asyncio.gather(*(self._client.post(f"{u}/internal/reset") for u in self.urls.values()))
        for response in responses:
            response.raise_for_status()

    async def verifyBaseline(self) -> list[str]:
        """Names of services still carrying an override after reset (empty list means clean)."""
        problems: list[str] = []
        for name, url in self.urls.items():
            state = (await self._client.get(f"{url}/internal/state")).json()
            if state["faultsActive"] or state["configDiffersFromBaseline"]:
                problems.append(name)
        return problems

    async def environmentConfig(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for name, url in self.urls.items():
            out[name] = (await self._client.get(f"{url}/config")).json()
        return out
