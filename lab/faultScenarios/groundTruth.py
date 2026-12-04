"""Ground truth records. Written to a directory the engine's tools cannot read."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from lab.faultScenarios.scenarios import RootCause


class TelemetryRefs(BaseModel):
    prometheusUrl: str
    jaegerUrl: str
    lokiUrl: str
    windowStart: float
    windowEnd: float


class GroundTruth(BaseModel):
    runId: str
    scenarioId: str
    seed: int
    workload: dict[str, Any]
    baselineStart: float
    faultStart: float
    faultEnd: float
    recoveryEnd: float
    rootCauses: list[RootCause]
    faultTypes: list[str]
    expectedSymptoms: list[str]
    expectedIncident: bool
    expectedOutcome: str
    environmentConfig: dict[str, dict[str, Any]]
    telemetryRefs: TelemetryRefs


def groundTruthDir() -> Path:
    return Path(os.environ.get("LAB_GROUND_TRUTH_DIR", "artifacts/groundTruth"))


def writeGroundTruth(record: GroundTruth) -> Path:
    directory = groundTruthDir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record.runId}.json"
    path.write_text(json.dumps(record.model_dump(), indent=2))
    return path
