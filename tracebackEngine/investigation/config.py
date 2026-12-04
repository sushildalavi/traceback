from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, model_validator

from tracebackEngine.diagnosticTools.workspace import WorkspaceConfig
from tracebackEngine.schemas import Model

DEFAULT_WEIGHTS: dict[str, float] = {
    "anomalySeverity": 1.0,
    "temporalPrecedence": 0.5,
    "reachability": 0.8,
    "errorPropagation": 1.0,
    "logEvidence": 0.5,
    "traceEvidence": 0.6,
    "contradictions": -0.9,
    "changeEvents": 0.4,
    "dataCompleteness": 0.2,
}


class EngineConfig(Model):
    """Ablation switches and tunables. Defaults are the full system."""

    useGraph: bool = True  # topology features and graph tools
    iterative: bool = True  # tool-using loop; False = single pass over the initial evidence
    useLogTemplates: bool = True  # Drain3 log features and the searchLogTemplates tool
    verifyEvidence: bool = True  # claim verification; False = a citation to an existing ID counts as support
    allowAbstain: bool = True  # False = always return the best explanation
    semanticContext: bool = False  # embedding-based context selection when sentence-transformers is installed

    ranker: Literal["heuristic", "learned", "signature"] = "heuristic"
    learnedRankerPath: str | None = None  # JSON from LearnedRanker.save; required when ranker == "learned"
    signatureRankerPath: str | None = None  # None = the model shipped with the engine

    weights: dict[str, float] = Field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    workspace: WorkspaceConfig = Field(default_factory=WorkspaceConfig)
    maxHypotheses: int = 4
    maxRejections: int = 3  # rejected tool requests tolerated before the loop stops
    minToolCallsBeforeStop: int = 1
    judgeReserve: int = 2  # model invocations kept back for claim verification
    sufficiencyMargin: float = 0.25
    fallbackMargin: float = 0.3  # ranking margin needed to diagnose without a language model
    llmTimeoutSeconds: float = 120.0
    repoRoot: str | None = None
    calibrator: Any = Field(default=None, exclude=True)  # fitted LogisticCalibrator, optional

    @model_validator(mode="after")
    def _learnedNeedsPath(self) -> EngineConfig:
        if self.ranker == "learned" and not self.learnedRankerPath:
            raise ValueError("ranker='learned' requires learnedRankerPath")
        return self
