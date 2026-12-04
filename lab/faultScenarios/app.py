"""Fault control API. Refuses to start (and to answer) unless TRACEBACK_ENABLE_LAB_CONTROLS=true."""

from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException

from lab.common.runtime import controlsEnabled
from lab.faultScenarios.runner import RunExecutor, RunRequest, RunStatus
from lab.faultScenarios.scenarios import SCENARIOS
from lab.faultScenarios.serviceControl import ServiceControl


def requireControls() -> None:
    if not controlsEnabled():
        raise HTTPException(status_code=403, detail="lab controls are disabled")


control = ServiceControl()
executor = RunExecutor(control, os.environ.get("GATEWAY_URL", "http://127.0.0.1:8080"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not controlsEnabled():
        sys.exit("TRACEBACK_ENABLE_LAB_CONTROLS is not 'true'; refusing to start the fault control API")
    yield
    await executor.cancelAndReset()
    await control.aclose()


app = FastAPI(title="lab control", lifespan=lifespan, dependencies=[Depends(requireControls)])


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/scenarios")
async def scenarios() -> list[dict[str, Any]]:
    return [{"scenarioId": s.scenarioId, "description": s.description} for s in SCENARIOS.values()]


@app.post("/runs", status_code=202)
async def startRun(request: RunRequest) -> RunStatus:
    if request.scenarioId not in SCENARIOS:
        raise HTTPException(status_code=404, detail=f"unknown scenario {request.scenarioId}")
    if executor.busy:
        raise HTTPException(status_code=409, detail="a run is already in progress")
    return executor.start(request)


@app.get("/runs/current")
async def currentRun() -> RunStatus:
    if executor.status is None:
        raise HTTPException(status_code=404, detail="no run yet")
    return executor.status


@app.post("/reset")
async def reset() -> dict[str, Any]:
    problems = await executor.cancelAndReset()
    if problems:
        raise HTTPException(status_code=500, detail=f"services not at baseline: {problems}")
    return {"status": "baseline"}
