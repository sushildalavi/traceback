from __future__ import annotations

from pydantic import Field

from tracebackEngine.schemas import Model, TimeWindow


class DetectionConfig(Model):
    """All detection thresholds. Defaults are deliberately conservative: a healthy traffic spike
    must not open an incident, so traffic metrics alone never qualify as a symptom."""

    baselineWindow: TimeWindow | None = None  # explicit healthy reference; otherwise the leading fraction
    baselineFraction: float = Field(default=0.4, gt=0.0, lt=1.0)
    bucketSeconds: float = Field(default=15.0, gt=0.0)
    zThreshold: float = 5.0
    minConsecutive: int = Field(default=3, ge=1)
    minBaselinePoints: int = Field(default=8, ge=3)
    minTestPoints: int = Field(default=3, ge=1)
    relativeScaleFloor: float = 0.1  # scale >= this fraction of |baseline median| (zero-MAD guard)
    absoluteScaleFloor: float = 1e-6
    minRelativeChange: float = 0.25  # a statistically large but practically tiny shift is not an anomaly
    minAbsoluteChange: dict[str, float] = Field(default_factory=lambda: {"errors": 0.02})
    useIsolationForest: bool = True
    forestMinSamples: int = 20
    forestQuantile: float = 0.01
    forestMargin: float = 0.02
    forestMinFraction: float = 0.6
    useChangePoints: bool = True
    changePointPenalty: float = 3.0
    groupingToleranceSeconds: float = 90.0
    incidentPaddingSeconds: float = 30.0
    maxSpans: int = 20000
    origin: str = "lab"
