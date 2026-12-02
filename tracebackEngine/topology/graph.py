"""Service dependency graph reconstructed from trace spans (never from deployment manifests)."""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

import networkx as nx

from tracebackEngine.schemas import Span, TimeWindow

MAX_SUPPORTING_TRACES = 5


@dataclass
class _EdgeAccumulator:
    durations: list[float] = field(default_factory=list)
    errors: int = 0
    anomalous: int = 0
    errorTraces: list[str] = field(default_factory=list)
    okTraces: list[str] = field(default_factory=list)


def _percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def _nodeKind(spans: Iterable[Span]) -> str:
    for s in spans:
        if "db.system" in s.attributes or "db.statement" in s.attributes:
            return "database"
    return "external"


def buildServiceGraph(
    spans: Iterable[Span],
    window: TimeWindow | None = None,
    latencyThresholdsMs: Mapping[str, float] | None = None,
) -> nx.DiGraph:
    """Nodes are services (kind: service|database|external). Edge caller->callee carries request
    count, error rate, latency statistics, anomalous span count and supporting trace IDs.

    A span is anomalous when it is an error or slower than `latencyThresholdsMs[callee]`.
    Duplicate spans (same trace and span ID) are counted once; spans whose parent is absent
    contribute no edge but are counted in graph.graph["orphanSpans"]. Cycles are preserved.
    """
    thresholds = latencyThresholdsMs or {}
    unique: dict[tuple[str, str], Span] = {}
    for s in spans:
        if window and not (window.startEpoch <= s.startTime <= window.endEpoch):
            continue
        unique.setdefault((s.traceId, s.spanId), s)

    byId = unique
    childrenOf: dict[tuple[str, str], list[Span]] = defaultdict(list)
    orphans = 0
    for s in unique.values():
        if s.parentSpanId:
            if (s.traceId, s.parentSpanId) in byId:
                childrenOf[(s.traceId, s.parentSpanId)].append(s)
            else:
                orphans += 1

    graph: nx.DiGraph = nx.DiGraph(
        orphanSpans=orphans,
        spanCount=len(unique),
        window=window.model_dump(mode="json") if window else None,
    )
    spanCounts: dict[str, int] = defaultdict(int)
    peerSpans: dict[str, list[Span]] = defaultdict(list)
    for s in unique.values():
        spanCounts[s.service] += 1
        graph.add_node(s.service, kind="service")
        if s.peerService:
            peerSpans[s.peerService].append(s)

    acc: dict[tuple[str, str], _EdgeAccumulator] = defaultdict(_EdgeAccumulator)

    def record(caller: str, callee: str, span: Span) -> None:
        a = acc[(caller, callee)]
        a.durations.append(span.durationMs)
        isSlow = span.durationMs > thresholds.get(callee, float("inf"))
        a.errors += span.isError
        a.anomalous += span.isError or isSlow
        (a.errorTraces if span.isError else a.okTraces).append(span.traceId)

    for s in unique.values():
        parent = byId.get((s.traceId, s.parentSpanId)) if s.parentSpanId else None
        if parent is not None and parent.service != s.service:
            record(parent.service, s.service, s)

    for s in unique.values():
        if not s.peerService or s.peerService == s.service:
            continue
        # A client span toward an instrumented callee is already covered by the child-span edge.
        coveredByChild = any(c.service == s.peerService for c in childrenOf.get((s.traceId, s.spanId), []))
        if not coveredByChild:
            record(s.service, s.peerService, s)

    for service, group in peerSpans.items():
        if service not in spanCounts:
            graph.add_node(service, kind=_nodeKind(group))

    for (caller, callee), a in acc.items():
        n = len(a.durations)
        traces = list(dict.fromkeys(a.errorTraces + a.okTraces))[:MAX_SUPPORTING_TRACES]
        graph.add_edge(
            caller,
            callee,
            requestCount=n,
            errorCount=a.errors,
            errorRate=a.errors / n,
            latencyMeanMs=statistics.fmean(a.durations),
            latencyP50Ms=_percentile(a.durations, 0.5),
            latencyP95Ms=_percentile(a.durations, 0.95),
            latencyMaxMs=max(a.durations),
            anomalousSpanCount=a.anomalous,
            supportingTraceIds=traces,
        )
    for node in graph.nodes:
        graph.nodes[node]["spanCount"] = spanCounts.get(node, 0)
    return graph
