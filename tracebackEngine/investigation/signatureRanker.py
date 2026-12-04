"""Rank services by how far each kind of metric moved, with a model fitted on labelled incidents.

The heuristic features compress every deviation through tanh, so a large shift and an enormous one
look the same. Here each metric family keeps its own log-scaled deviation, both in absolute terms and
relative to the largest deviation of that family within the incident.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from sklearn.linear_model import LogisticRegression

from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.schemas import CandidateScore

METRICS = ("cpu", "mem", "diskio", "socket", "latency-50", "latency-90", "error", "workload")
FEATURE_NAMES = tuple(f"{m}.{d}.{k}" for k in ("size", "share") for m in METRICS for d in ("up", "down"))
# The instrumented lab and the benchmark name the same signals differently.
METRIC_ALIASES = {
    "cpuCores": "cpu",
    "rssMb": "mem",
    "latencyP50Ms": "latency-50",
    "latencyP95Ms": "latency-90",
    "errorRate": "error",
    "requestRate": "workload",
}
FORMAT_VERSION = 1
DEFAULT_MODEL = Path(__file__).parent / "models" / "signatureRanker.json"
_MIN_POINTS = 5


def signatureFeatures(ws: Workspace) -> dict[str, list[float]]:
    """One vector per service that has at least one of the known metric families."""
    sizes: dict[str, np.ndarray] = {}
    for service, rawMetric in sorted(ws.series):
        metric = METRIC_ALIASES.get(rawMetric, rawMetric)
        if metric not in METRICS:
            continue
        before = ws.windowValues(service, rawMetric, ws.baselineWindow)
        after = ws.windowValues(service, rawMetric, ws.incidentWindow)
        if before.size < _MIN_POINTS or after.size < _MIN_POINTS:
            continue
        median = float(np.median(before))
        spread = float(np.subtract(*np.percentile(before, [75, 25])))
        scale = max(spread, float(before.std()), 0.01 * abs(median), 1e-9)
        row = sizes.setdefault(service, np.zeros(2 * len(METRICS)))
        i = 2 * METRICS.index(metric)
        row[i] = np.log1p(max((float(np.percentile(after, 90)) - median) / scale, 0.0))
        row[i + 1] = np.log1p(max((median - float(np.percentile(after, 10))) / scale, 0.0))
    if not sizes:
        return {}
    loudest = np.maximum(np.max(list(sizes.values()), axis=0), 1e-9)
    return {s: [float(x) for x in (*row, *(row / loudest))] for s, row in sizes.items()}


class SignatureRanker:
    def __init__(self, coefficients: list[float], trainedCases: int):
        self.coefficients = np.asarray(coefficients, dtype=float)
        self.trainedCases = trainedCases

    def rank(self, features: dict[str, list[float]]) -> list[CandidateScore]:
        scored = []
        for service, values in features.items():
            parts = self.coefficients * np.asarray(values)
            scored.append((float(parts.sum()), service, parts))
        scored.sort(key=lambda x: (-x[0], x[1]))
        out = []
        for rank, (score, service, parts) in enumerate(scored, 1):
            top = np.argsort(-np.abs(parts))[:3]
            contributions = {FEATURE_NAMES[i]: round(float(parts[i]), 6) for i in np.flatnonzero(parts)}
            out.append(
                CandidateScore(
                    service=service,
                    score=round(score, 6),
                    rank=rank,
                    featureContributions=contributions,
                    rationale=[f"{FEATURE_NAMES[i]} contributes {parts[i]:+.2f} (signature)" for i in top if parts[i]],
                )
            )
        return out

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": FORMAT_VERSION,
            "featureNames": list(FEATURE_NAMES),
            "coefficients": self.coefficients.tolist(),
            "trainedCases": self.trainedCases,
        }
        path.write_text(json.dumps(payload, indent=2))

    @classmethod
    def load(cls, path: Path) -> SignatureRanker:
        data = json.loads(path.read_text())
        if data.get("version") != FORMAT_VERSION or data.get("featureNames") != list(FEATURE_NAMES):
            raise ValueError("saved ranker does not match the current feature set; refit it")
        return cls(data["coefficients"], int(data["trainedCases"]))


def fitSignatureRanker(examples: list[tuple[dict[str, list[float]], str]]) -> SignatureRanker:
    """Fit on (features, gold service) pairs from development cases only."""
    usable = [(f, gold) for f, gold in examples if gold in f]
    if not usable:
        raise ValueError("no example has its gold service among the candidates")
    x = np.asarray([v for f, _ in usable for v in f.values()])
    y = np.asarray([int(s == gold) for f, gold in usable for s in f])
    model = LogisticRegression(C=0.1, class_weight="balanced", max_iter=5000).fit(x, y)
    return SignatureRanker([float(c) for c in model.coef_[0]], len(usable))
