from __future__ import annotations

import re
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _envName(prefix: str):
    """camelCase field -> PREFIX_SNAKE_CASE environment variable (databaseUrl -> TRACEBACK_DATABASE_URL)."""

    def generate(field: str) -> str:
        return prefix + re.sub(r"(?<!^)(?=[A-Z])", "_", field).upper()

    return generate


class InferenceSettings(BaseSettings):
    model_config = SettingsConfigDict(
        alias_generator=_envName("TRACEBACK_LLM_"), populate_by_name=True, env_file=".env", extra="ignore"
    )

    provider: str = "ollama"  # "ollama" | "mock"; nothing is ever selected automatically
    model: str = "qwen2.5:7b-instruct"
    baseUrl: str = "http://localhost:11434"
    temperature: float = 0.0
    seed: int = 0
    contextTokens: int = 8192
    requestTimeoutSeconds: float = 120.0
    # Refuse to start a model when less than this much RAM is free (GB)
    minFreeMemoryGb: float = 6.0


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        alias_generator=_envName("TRACEBACK_"), populate_by_name=True, env_file=".env", extra="ignore"
    )

    databaseUrl: str = "postgresql+psycopg://traceback:traceback@localhost:5432/traceback"
    corsOrigins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    prometheusUrl: str = "http://localhost:9090"
    jaegerUrl: str = "http://localhost:16686"
    lokiUrl: str = "http://localhost:3100"
    labControlUrl: str = "http://localhost:8090"
    enableLabControls: bool = False  # lab endpoints refuse unless explicitly enabled (local demo only)
    artifactDir: str = "artifacts"
    groundTruthDir: str = "artifacts/groundTruth"  # written by the lab; only the lab-comparison endpoint reads it
    evaluationResultsDir: str = "evaluations/results"
    engineRanker: Literal["heuristic", "signature"] = "heuristic"  # which ranker the worker orders suspects with
    maxConcurrentInvestigations: int = 1
    jobLeaseSeconds: int = 60
    # inspectSourceCode is disabled unless this is set. Lab service code contains fault hooks, so never point
    # it at lab/ when running benchmarks or demos that compare against hidden ground truth.
    sourceRepoRoot: str = ""  # the only tree inspectSourceCode may read
