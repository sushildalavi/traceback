"""Group per-service anomalies into incidents so downstream symptoms do not open separate ones."""

from __future__ import annotations

from dataclasses import dataclass, field

import networkx as nx

from tracebackEngine.topology.analysis import downstream


@dataclass
class ServiceAnomaly:
    service: str
    onset: float
    end: float
    score: float
    categories: set[str] = field(default_factory=set)
    metrics: list[str] = field(default_factory=list)
    forestFlagged: bool = False


def _related(a: ServiceAnomaly, b: ServiceAnomaly, graph: nx.DiGraph | None, tolerance: float) -> bool:
    if abs(a.onset - b.onset) > tolerance and not _overlap(a, b):
        return False
    if graph is None or a.service not in graph or b.service not in graph:
        return abs(a.onset - b.onset) <= tolerance
    # Dependency link (direct or transitive, either direction) or error propagation along an edge.
    if b.service in downstream(graph, a.service) or a.service in downstream(graph, b.service):
        return True
    shared = set(graph.predecessors(a.service)) & set(graph.predecessors(b.service))
    shared |= set(graph.successors(a.service)) & set(graph.successors(b.service))
    # Siblings through a common caller or callee that is itself affected by both.
    return bool(a.categories & b.categories) and bool(shared) and abs(a.onset - b.onset) <= tolerance


def _overlap(a: ServiceAnomaly, b: ServiceAnomaly) -> bool:
    return a.onset <= b.end and b.onset <= a.end


def groupAnomalies(
    anomalies: list[ServiceAnomaly], graph: nx.DiGraph | None, toleranceSeconds: float
) -> list[list[ServiceAnomaly]]:
    """Union-find over pairs that are close in time AND linked by dependency (or, with no
    topology available, by time alone). Unrelated simultaneous faults remain separate."""
    parent = list(range(len(anomalies)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(anomalies):
        for j in range(i + 1, len(anomalies)):
            if _related(a, anomalies[j], graph, toleranceSeconds):
                parent[find(j)] = find(i)
    groups: dict[int, list[ServiceAnomaly]] = {}
    for i, a in enumerate(anomalies):
        groups.setdefault(find(i), []).append(a)
    return sorted((sorted(g, key=lambda x: x.onset) for g in groups.values()), key=lambda g: g[0].onset)
