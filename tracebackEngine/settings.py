from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class InferenceSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TRACEBACK_LLM_", env_file=".env", extra="ignore")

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
    model_config = SettingsConfigDict(env_prefix="TRACEBACK_", env_file=".env", extra="ignore")

    databaseUrl: str = "postgresql+psycopg://traceback:traceback@localhost:5432/traceback"
    corsOrigins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    prometheusUrl: str = "http://localhost:9090"
    jaegerUrl: str = "http://localhost:16686"
    lokiUrl: str = "http://localhost:3100"
    labControlUrl: str = "http://localhost:8090"
    enableLabControls: bool = False  # lab endpoints refuse unless explicitly enabled (local demo only)
    artifactDir: str = "artifacts"
    maxConcurrentInvestigations: int = 1
    jobLeaseSeconds: int = 60
    sourceRepoRoot: str = "lab"  # the only tree inspectSourceCode may read
