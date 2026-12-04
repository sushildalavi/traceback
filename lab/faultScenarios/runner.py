"""Executes one scenario run: reset, baseline, bounded fault, revert, recovery, ground truth."""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Literal

from pydantic import BaseModel, Field

from lab.faultScenarios.groundTruth import GroundTruth, TelemetryRefs, writeGroundTruth
from lab.faultScenarios.scenarios import SCENARIOS, Scenario
from lab.faultScenarios.serviceControl import ServiceControl
from lab.trafficGenerator.generator import TrafficGenerator

MAX_FAULT_SECONDS = 600.0


class RunRequest(BaseModel):
    scenarioId: str
    seed: int = 1
    rps: float = Field(default=8.0, gt=0, le=50)
    baselineSeconds: float = Field(default=60.0, ge=0, le=900)
    faultSeconds: float = Field(default=120.0, gt=0, le=MAX_FAULT_SECONDS)
    recoverySeconds: float = Field(default=30.0, ge=0, le=900)


class RunStatus(BaseModel):
    runId: str
    scenarioId: str
    phase: Literal["resetting", "baseline", "fault", "recovery", "done", "failed", "cancelled"] = "resetting"
    error: str | None = None
    groundTruthPath: str | None = None


class RunExecutor:
    def __init__(self, control: ServiceControl, gatewayUrl: str):
        self.control = control
        self.gatewayUrl = gatewayUrl
        self.status: RunStatus | None = None
        self._task: asyncio.Task | None = None
        self._generator: TrafficGenerator | None = None

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self, request: RunRequest) -> RunStatus:
        scenario = SCENARIOS[request.scenarioId]
        self.status = RunStatus(runId="run_" + uuid.uuid4().hex[:10], scenarioId=scenario.scenarioId)
        self._task = asyncio.create_task(self._execute(request, scenario, self.status))
        return self.status

    async def cancelAndReset(self) -> list[str]:
        """Stop any run, drop every override, and report services that are still not at baseline."""
        if self._generator:
            self._generator.stop()
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            if self.status and self.status.phase not in ("done", "failed"):
                self.status.phase = "cancelled"
        await self.control.resetAll()
        return await self.control.verifyBaseline()

    async def _execute(self, request: RunRequest, scenario: Scenario, status: RunStatus) -> None:
        generator = TrafficGenerator(self.gatewayUrl, rps=request.rps, seed=request.seed)
        self._generator = generator
        total = request.baselineSeconds + request.faultSeconds + request.recoverySeconds
        traffic = None
        try:
            await self.control.resetAll()
            if problems := await self.control.verifyBaseline():
                raise RuntimeError(f"services not at baseline before run: {problems}")
            environment = await self.control.environmentConfig()
            status.phase = "baseline"
            baselineStart = time.time()
            traffic = asyncio.create_task(generator.run(total + 2))
            await asyncio.sleep(request.baselineSeconds)

            status.phase = "fault"
            faultStart = time.time()
            generator.multiplier = scenario.rpsMultiplier
            for action in scenario.actions:
                await self.control.apply(action, ttlSeconds=request.faultSeconds)
            await asyncio.sleep(request.faultSeconds)

            faultEnd = time.time()
            await self.control.resetAll()
            generator.multiplier = 1.0
            status.phase = "recovery"
            await asyncio.sleep(request.recoverySeconds)
            recoveryEnd = time.time()
            generator.stop()
            stats = await traffic

            record = GroundTruth(
                runId=status.runId,
                scenarioId=scenario.scenarioId,
                seed=request.seed,
                workload={**stats.model_dump(), "requested": request.model_dump()},
                baselineStart=baselineStart,
                faultStart=faultStart,
                faultEnd=faultEnd,
                recoveryEnd=recoveryEnd,
                rootCauses=scenario.rootCauses,
                faultTypes=sorted({rc.faultType for rc in scenario.rootCauses}),
                expectedSymptoms=scenario.expectedSymptoms,
                expectedIncident=scenario.expectedIncident,
                expectedOutcome=scenario.expectedOutcome,
                environmentConfig=environment,
                telemetryRefs=TelemetryRefs(
                    prometheusUrl=os.environ.get("PROMETHEUS_URL", "http://127.0.0.1:9090"),
                    jaegerUrl=os.environ.get("JAEGER_URL", "http://127.0.0.1:16686"),
                    lokiUrl=os.environ.get("LOKI_URL", "http://127.0.0.1:3100"),
                    windowStart=baselineStart,
                    windowEnd=recoveryEnd,
                ),
            )
            status.groundTruthPath = str(writeGroundTruth(record))
            status.phase = "done"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            status.phase, status.error = "failed", f"{type(exc).__name__}: {exc}"
            generator.stop()
            if traffic:
                await asyncio.gather(traffic, return_exceptions=True)
            await self.control.resetAll()
