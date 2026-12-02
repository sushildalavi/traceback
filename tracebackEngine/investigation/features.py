"""Per-candidate features for the interpretable ranker. All features are in [0, 1]."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field

from tracebackEngine.diagnosticTools.traceTools import errorOrigins, selfTimes
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.schemas import Span
from tracebackEngine.topology.analysis import downstream

PRECEDENCE_TAU_SECONDS = 45.0
EDGE_ANOMALY_FRACTION_FOR_SEVERITY = 0.15


@dataclass
class CandidateFeatures:
    service: str
    values: dict[str, float] = field(default_factory=dict)
    notes: dict[str, str] = field(default_factory=dict)


def attribution(span: Span) -> str:
    """Time and errors on a client span toward an uninstrumented peer belong to the peer."""
    return span.peerService or span.service


def _excessSelfTime(ws: Workspace) -> dict[str, float]:
    base = selfTimes(ws.baselineSpans) if ws.baselineSpans else {}
    perService: dict[str, list[float]] = defaultdict(list)
    for s in ws.baselineSpans:
        perService[attribution(s)].append(base[s.spanId])
    medians = {k: sorted(v)[len(v) // 2] for k, v in perService.items() if v}
    if not medians:
        return {}
    own = selfTimes(ws.spans)
    excess: dict[str, float] = defaultdict(float)
    for s in ws.spans:
        who = attribution(s)
        if who in medians:
            excess[who] += max(0.0, own[s.spanId] - medians[who])
    return excess


def _edgeSeverity(ws: Workspace, node: str) -> float:
    if ws.graph is None or node not in ws.graph:
        return 0.0
    fractions = [
        d["anomalousSpanCount"] / d["requestCount"]
        for _, _, d in ws.graph.in_edges(node, data=True)
        if d["requestCount"]
    ]
    return min(1.0, max(fractions, default=0.0) / EDGE_ANOMALY_FRACTION_FOR_SEVERITY) if fractions else 0.0


def _mentions(service: str, text: str) -> bool:
    return bool(re.search(rf"(?<![\w-]){re.escape(service)}(?![\w-])", text))


def extractFeatures(ws: Workspace, useGraph: bool = True) -> list[CandidateFeatures]:
    """One feature vector per service that shows any anomaly signal."""
    graph = ws.graph if useGraph else None
    onsets = ws.serviceOnsets()
    best: dict[str, float] = defaultdict(float)
    for a in ws.anomalousSymptoms():
        best[a.service] = max(best[a.service], a.score)
    candidates = set(best)
    own = {a.service for a in ws.assessments}
    if ws.graph is not None:
        candidates |= {n for n in ws.graph.nodes if n not in own and _edgeSeverity(ws, n) >= 0.5}
    if not candidates:
        return []

    anomalous = set(candidates)
    firstOnset = min(onsets.values(), default=0.0)
    origins = errorOrigins(ws.spans) if useGraph else []
    originShare: dict[str, float] = defaultdict(float)
    for o in origins:
        originShare[attribution(o)] += 1.0 / len(origins)
    excess = _excessSelfTime(ws)
    totalExcess = sum(excess.values())
    totalSelf = sum(selfTimes(ws.spans).values()) if ws.spans else 0.0
    latencyAttributable = totalExcess >= 0.05 * totalSelf > 0

    log = ws.logAnalysis
    propagationTotal = sum(log.propagation.values()) if log else 0
    mentionCounts: dict[str, int] = defaultdict(int)
    if log:
        for t in log.abnormal():
            for other in ws.knownServices() - {t.service}:
                if _mentions(other, t.template):
                    mentionCounts[other] += t.incidentCount
    mentionTotal = sum(mentionCounts.values())

    inc = ws.incident.window
    out: list[CandidateFeatures] = []
    for service in sorted(candidates):
        f = CandidateFeatures(service)
        v = f.values
        severity = math.tanh(best[service] / 10.0) if service in best else _edgeSeverity(ws, service)
        v["anomalySeverity"] = severity
        v["temporalPrecedence"] = (
            math.exp(-(onsets[service] - firstOnset) / PRECEDENCE_TAU_SECONDS) if service in onsets else 0.0
        )
        others = anomalous - {service}
        if graph is not None and service in graph:
            reaching = {o for o in others if service in downstream(graph, o)}
            v["reachability"] = len(reaching) / len(others) if others else 1.0
            explainers = [
                d
                for d in downstream(graph, service) & others
                if d not in onsets or service not in onsets or onsets[d] <= onsets[service] + PRECEDENCE_TAU_SECONDS
            ]
            v["contradictions"] = 1.0 if explainers else 0.0
            if explainers:
                f.notes["contradictions"] = (
                    f"its dependency {', '.join(sorted(explainers))} is also anomalous and deviated no later"
                )
            v["errorPropagation"] = originShare.get(service, 0.0)
        else:
            v["reachability"] = v["contradictions"] = v["errorPropagation"] = 0.0
        v["traceEvidence"] = excess.get(service, 0.0) / totalExcess if latencyAttributable and totalExcess else 0.0
        if log:
            origin = sum(c for (o, _), c in log.propagation.items() if o == service)
            originPart = origin / propagationTotal if propagationTotal else 0.0
            mentionPart = mentionCounts.get(service, 0) / mentionTotal if mentionTotal else 0.0
            v["logEvidence"] = min(1.0, 0.5 * log.serviceScore(service) + 0.3 * originPart + 0.2 * mentionPart)
        else:
            v["logEvidence"] = 0.0
        v["changeEvents"] = max(
            (
                math.exp(-max(0.0, inc.startEpoch - c.timestamp) / 900.0)
                for c in ws.changes
                if c.service == service and -60.0 <= inc.startEpoch - c.timestamp <= 3600.0
            ),
            default=0.0,
        )
        present = [
            any(a.service == service for a in ws.assessments),
            any(attribution(s) == service for s in ws.spans),
            bool(log and any(t.service == service for t in log.templates)),
        ]
        v["dataCompleteness"] = sum(present) / len(present)
        out.append(f)
    return out
