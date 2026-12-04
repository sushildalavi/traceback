"""Runtime state shared by every lab service.

Two kinds of mutable state, deliberately different in what they reveal:

* operational config: ordinary settings (peer URLs, timeouts, retry counts, pool timeouts). Visible
  at GET /config and every change is logged as a `config_changed` event, as in any real system.
* behaviour overrides ("faults"): in-process misbehaviour hooks. Never visible in /config, never
  logged by the control path, never exported as a metric label.

Both are time-bounded: an override carries a TTL (capped at MAX_TTL_SECONDS) and the service reverts
it on its own, so a dead controller cannot leave a fault behind. All /internal endpoints refuse
unless TRACEBACK_ENABLE_LAB_CONTROLS=true.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from lab.common.structuredLog import logEvent

MAX_TTL_SECONDS = 600.0


class ServiceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


def controlsEnabled() -> bool:
    return os.environ.get("TRACEBACK_ENABLE_LAB_CONTROLS", "").lower() == "true"


class RuntimeState[C: ServiceConfig]:
    def __init__(self, baseline: C, onFaultsChanged: Callable[[], Awaitable[None]] | None = None):
        self._baseline = baseline
        self.config: C = baseline.model_copy()
        self.faults: dict[str, Any] = {}
        self._configExpiry: float | None = None
        self._faultExpiry: float | None = None
        self._onFaultsChanged = onFaultsChanged

    def configIsBaseline(self) -> bool:
        return self.config == self._baseline

    def fault(self, name: str, default: Any = None) -> Any:
        return self.faults.get(name, default)

    async def _faultsChanged(self) -> None:
        if self._onFaultsChanged:
            await self._onFaultsChanged()

    def _applyConfig(self, new: C) -> None:
        old = self.config.model_dump()
        changes = {k: [old[k], v] for k, v in new.model_dump().items() if old[k] != v}
        self.config = new
        if changes:
            logEvent(logging.WARNING, "configuration reloaded", event="config_changed", changes=changes)

    async def setConfig(self, values: dict[str, Any], ttlSeconds: float) -> None:
        merged = {**self.config.model_dump(), **values}
        self._applyConfig(type(self.config)(**merged))
        self._configExpiry = time.monotonic() + min(ttlSeconds, MAX_TTL_SECONDS)

    async def setFaults(self, faults: dict[str, Any], ttlSeconds: float) -> None:
        self.faults = dict(faults)
        self._faultExpiry = time.monotonic() + min(ttlSeconds, MAX_TTL_SECONDS)
        await self._faultsChanged()

    async def reset(self) -> None:
        self._applyConfig(self._baseline.model_copy())
        self._configExpiry = None
        self.faults = {}
        self._faultExpiry = None
        await self._faultsChanged()

    async def reapExpired(self) -> None:
        now = time.monotonic()
        if self._configExpiry is not None and now >= self._configExpiry:
            self._applyConfig(self._baseline.model_copy())
            self._configExpiry = None
        if self._faultExpiry is not None and now >= self._faultExpiry:
            self.faults = {}
            self._faultExpiry = None
            await self._faultsChanged()

    async def reaperLoop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            await self.reapExpired()


class ConfigUpdate(BaseModel):
    values: dict[str, Any]
    ttlSeconds: float = 300.0


class FaultUpdate(BaseModel):
    faults: dict[str, Any]
    ttlSeconds: float = 300.0


def internalRouter(state: RuntimeState[Any]) -> APIRouter:
    router = APIRouter(prefix="/internal")

    def guard() -> None:
        if not controlsEnabled():
            raise HTTPException(status_code=403, detail="lab controls are disabled")

    @router.put("/config")
    async def putConfig(update: ConfigUpdate) -> dict[str, Any]:
        guard()
        try:
            await state.setConfig(update.values, update.ttlSeconds)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return state.config.model_dump()

    @router.put("/faults")
    async def putFaults(update: FaultUpdate) -> dict[str, Any]:
        guard()
        await state.setFaults(update.faults, update.ttlSeconds)
        return {"active": sorted(state.faults)}

    @router.get("/state")
    async def getState() -> dict[str, Any]:
        guard()
        return {
            "faultsActive": sorted(state.faults),
            "configDiffersFromBaseline": not state.configIsBaseline(),
        }

    @router.post("/reset")
    async def reset() -> dict[str, str]:
        guard()
        await state.reset()
        return {"status": "baseline"}

    return router
