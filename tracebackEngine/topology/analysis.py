from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

import networkx as nx

PATH_CUTOFF = 6


def downstream(graph: nx.DiGraph, service: str) -> set[str]:
    """Transitive dependencies of `service` (what it calls). Cycle safe."""
    return set(nx.descendants(graph, service)) if service in graph else set()


def upstream(graph: nx.DiGraph, service: str) -> set[str]:
    """Transitive callers of `service`. A failure in `service` can propagate to these."""
    return set(nx.ancestors(graph, service)) if service in graph else set()


def isReachable(graph: nx.DiGraph, caller: str, callee: str) -> bool:
    return caller in graph and callee in graph and nx.has_path(graph, caller, callee)


def connectedGroups(graph: nx.DiGraph) -> list[set[str]]:
    return [set(c) for c in nx.weakly_connected_components(graph)]


@dataclass
class PropagationLink:
    callee: str
    caller: str
    onsetGapSeconds: float
    errorRate: float
    path: list[str]


@dataclass
class PropagationAnalysis:
    links: list[PropagationLink] = field(default_factory=list)
    sourceCandidates: list[str] = field(default_factory=list)  # anomalous with no anomalous dependency
    explainedBy: dict[str, list[str]] = field(default_factory=dict)  # symptom -> anomalous dependencies

    def describe(self) -> list[str]:
        return [
            f"{link.caller} depends on {link.callee} (path {' -> '.join(link.path)}); "
            f"{link.callee} deviated {link.onsetGapSeconds:+.0f}s relative to {link.caller}"
            for link in self.links
        ]


def analyzeSymptomPropagation(
    graph: nx.DiGraph, onsets: Mapping[str, float], toleranceSeconds: float = 30.0
) -> PropagationAnalysis:
    """Given anomalous services and their onset times, find caller<-callee pairs consistent with
    propagation: both anomalous, the caller depends (transitively) on the callee, and the callee
    did not start deviating later than the caller by more than the tolerance.
    """
    anomalous = [s for s in onsets if s in graph]
    analysis = PropagationAnalysis()
    for caller in anomalous:
        for callee in downstream(graph, caller) & set(anomalous):
            gap = onsets[caller] - onsets[callee]  # positive: callee deviated first
            if gap < -toleranceSeconds:
                continue
            path = nx.shortest_path(graph, caller, callee)
            rate = graph.edges[path[-2], path[-1]].get("errorRate", 0.0)
            analysis.links.append(PropagationLink(callee, caller, gap, rate, path))
            analysis.explainedBy.setdefault(caller, []).append(callee)
    explained = set(analysis.explainedBy)
    analysis.sourceCandidates = sorted(
        (s for s in anomalous if s not in explained or _mutuallyExplained(s, analysis)),
        key=lambda s: onsets[s],
    )
    return analysis


def _mutuallyExplained(service: str, analysis: PropagationAnalysis) -> bool:
    # In a cycle every member "explains" every other; keep the earliest instead of dropping all.
    deps = analysis.explainedBy.get(service, [])
    return bool(deps) and all(service in analysis.explainedBy.get(d, []) for d in deps)


@dataclass
class PathEvidence:
    source: str
    target: str
    pathCount: int
    shortestPath: list[str]
    requestCount: int
    errorRate: float
    anomalousSpanCount: int
    supportingTraceIds: list[str]


def aggregatePathEvidence(graph: nx.DiGraph, source: str, target: str) -> PathEvidence | None:
    """Aggregate edge statistics over all simple paths (bounded depth) from source to target."""
    if source not in graph or target not in graph or source == target:
        return None
    paths = list(nx.all_simple_paths(graph, source, target, cutoff=PATH_CUTOFF))
    if not paths:
        return None
    edges = {(a, b) for p in paths for a, b in zip(p, p[1:], strict=False)}
    requests = sum(graph.edges[e]["requestCount"] for e in edges)
    errors = sum(graph.edges[e]["errorCount"] for e in edges)
    traces: list[str] = []
    for e in sorted(edges):
        traces.extend(graph.edges[e]["supportingTraceIds"])
    return PathEvidence(
        source=source,
        target=target,
        pathCount=len(paths),
        shortestPath=min(paths, key=len),
        requestCount=requests,
        errorRate=errors / requests if requests else 0.0,
        anomalousSpanCount=sum(graph.edges[e]["anomalousSpanCount"] for e in edges),
        supportingTraceIds=list(dict.fromkeys(traces))[:5],
    )
