from __future__ import annotations

from collections import defaultdict
from typing import Any

import networkx as nx
from pydantic import Field

from tracebackEngine.diagnosticTools.base import DiagnosticTool, ToolInput, ToolOutput, ToolRejection, evidenceFor
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.schemas import EvidenceRecord, SourceType, Span
from tracebackEngine.topology.analysis import downstream, upstream

MAX_TRACE_SPANS = 40


def errorOrigins(spans: list[Span]) -> list[Span]:
    """Error spans with no erroring child: where a failure first appears in the call chain."""
    parents = {(s.traceId, s.parentSpanId) for s in spans if s.isError and s.parentSpanId}
    return [s for s in spans if s.isError and (s.traceId, s.spanId) not in parents]


def selfTimes(spans: list[Span]) -> dict[str, float]:
    """Self time (own duration minus direct children) per span ID; clamps at zero."""
    childTotal: dict[tuple[str, str], float] = defaultdict(float)
    for s in spans:
        if s.parentSpanId:
            childTotal[(s.traceId, s.parentSpanId)] += s.durationMs
    return {s.spanId: max(0.0, s.durationMs - childTotal.get((s.traceId, s.spanId), 0.0)) for s in spans}


class FailedTracesInput(ToolInput):
    service: str | None = None
    limit: int = Field(default=5, ge=1, le=10)


class FailedTracesOutput(ToolOutput):
    originCounts: dict[str, int] = {}
    traces: list[dict[str, Any]] = []


class GetFailedTraces(DiagnosticTool[FailedTracesInput]):
    name = "getFailedTraces"
    description = "Traces containing error spans, with the service where each error originates."
    inputModel = FailedTracesInput
    outputModel = FailedTracesOutput

    async def run(self, ws: Workspace, params: FailedTracesInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        errored = [s for s in ws.spans if s.isError]
        if params.service:
            traceIds = {s.traceId for s in errored if s.service == params.service}
            errored = [s for s in errored if s.traceId in traceIds]
        byTrace: dict[str, list[Span]] = defaultdict(list)
        for s in errored:
            byTrace[s.traceId].append(s)
        everything = {s.traceId for s in errored}
        scope = [s for s in ws.spans if s.traceId in everything]
        origins = errorOrigins(scope)
        counts: dict[str, int] = defaultdict(int)
        for o in origins:
            counts[o.peerService or o.service] += 1
        perOrigin: dict[str, list[Span]] = defaultdict(list)
        for o in origins:
            perOrigin[o.peerService or o.service].append(o)
        picked: list[Span] = []
        pools = [sorted(v, key=lambda s: s.startTime) for _, v in sorted(perOrigin.items(), key=lambda kv: -len(kv[1]))]
        while len(picked) < params.limit and any(pools):
            for p in pools:
                if p and len(picked) < params.limit:
                    picked.append(p.pop(0))
        evidence = []
        rows = []
        for o in picked:
            chain = [s.service for s in sorted(byTrace[o.traceId], key=lambda s: s.startTime)]
            chain = list(dict.fromkeys(chain))
            origin = o.peerService or o.service
            total = counts[origin]
            text = (
                f"trace {o.traceId}: error originates at {origin} ({o.operation}, {o.durationMs:.0f} ms); "
                f"errors seen in {' -> '.join(chain)}; {total} of {len(origins)} failed traces originate at {origin}"
            )
            rows.append({"traceId": o.traceId, "origin": origin, "chain": chain})
            evidence.append(
                evidenceFor(
                    ws,
                    self.name,
                    SourceType.trace,
                    origin,
                    f"trace:{o.traceId}",
                    text,
                    finding="anomalous",
                    anomalyScore=20.0 * total / len(origins),
                    timestamp=o.startTime,
                    attributes={
                        "traceId": o.traceId,
                        "originShare": total / len(origins),
                        "failedTraces": len(origins),
                    },
                )
            )
        summary = f"{len(byTrace)} failed trace(s); error origins: " + (
            ", ".join(f"{k}={v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])) or "none"
        )
        return FailedTracesOutput(summary=summary, originCounts=dict(counts), traces=rows), evidence


class TraceDetailsInput(ToolInput):
    traceId: str = Field(min_length=1, max_length=128)


class TraceDetailsOutput(ToolOutput):
    spans: list[dict[str, Any]] = []


class GetTraceDetails(DiagnosticTool[TraceDetailsInput]):
    name = "getTraceDetails"
    description = "Full span tree of one trace with durations, self time and errors."
    inputModel = TraceDetailsInput
    outputModel = TraceDetailsOutput

    async def run(self, ws: Workspace, params: TraceDetailsInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        spans = await ws.source.getTrace(params.traceId)
        if not spans:
            raise ToolRejection(f"trace {params.traceId!r} not found")
        spans = sorted(spans, key=lambda s: s.startTime)[:MAX_TRACE_SPANS]
        own = selfTimes(spans)
        rows = [
            {
                "service": s.service,
                "operation": s.operation,
                "durationMs": round(s.durationMs, 1),
                "selfMs": round(own[s.spanId], 1),
                "isError": s.isError,
                "parent": s.parentSpanId,
            }
            for s in spans
        ]
        origins = errorOrigins(spans)
        slowest = max(spans, key=lambda s: own[s.spanId])
        focus = (origins[0].peerService or origins[0].service) if origins else slowest.service
        text = f"trace {params.traceId}: " + "; ".join(
            f"{r['service']} {r['operation']} {r['durationMs']} ms "
            f"(self {r['selfMs']} ms{', ERROR' if r['isError'] else ''})"
            for r in rows
        )
        ev = evidenceFor(
            ws,
            self.name,
            SourceType.trace,
            focus,
            f"trace:{params.traceId}:detail",
            text,
            finding="anomalous" if origins else "info",
            timestamp=spans[0].startTime,
            attributes={"traceId": params.traceId, "selfTimeService": slowest.service},
        )
        return TraceDetailsOutput(summary=f"{len(spans)} span(s); focus service {focus}", spans=rows), [ev]


class GraphInput(ToolInput):
    topK: int = Field(default=6, ge=1, le=20)


class GraphOutput(ToolOutput):
    edges: list[dict[str, Any]] = []
    orphanSpans: int = 0


def edgeRow(graph: nx.DiGraph, a: str, b: str) -> dict[str, Any]:
    d = graph.edges[a, b]
    return {
        "caller": a,
        "callee": b,
        "requests": d["requestCount"],
        "errorRate": round(d["errorRate"], 4),
        "p95Ms": round(d["latencyP95Ms"], 1),
        "anomalousSpans": d["anomalousSpanCount"],
        "traces": d["supportingTraceIds"],
    }


def edgeText(row: dict[str, Any]) -> str:
    return (
        f"dependency {row['caller']} -> {row['callee']}: {row['requests']} requests, error rate "
        f"{row['errorRate']:.3f}, p95 {row['p95Ms']} ms, {row['anomalousSpans']} anomalous span(s)"
    )


def _requireGraph(ws: Workspace) -> nx.DiGraph:
    if ws.graph is None:
        raise ToolRejection("no dependency graph available (traces missing or graph analysis disabled)")
    return ws.graph


class GetDependencyGraph(DiagnosticTool[GraphInput]):
    name = "getDependencyGraph"
    description = "Service dependency graph reconstructed from traces, edges ranked by anomalous spans."
    inputModel = GraphInput
    outputModel = GraphOutput

    async def run(self, ws: Workspace, params: GraphInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        graph = _requireGraph(ws)
        rows = sorted(
            (edgeRow(graph, a, b) for a, b in graph.edges),
            key=lambda r: (-r["anomalousSpans"], -r["errorRate"]),
        )
        evidence = [
            evidenceFor(
                ws,
                self.name,
                SourceType.topology,
                r["callee"],
                f"edge:{r['caller']}->{r['callee']}",
                edgeText(r),
                finding="anomalous" if r["anomalousSpans"] else "info",
                attributes={"caller": r["caller"], "errorRate": r["errorRate"], "traces": r["traces"]},
            )
            for r in rows[: params.topK]
        ]
        out = GraphOutput(
            summary=f"{graph.number_of_nodes()} node(s), {graph.number_of_edges()} edge(s)",
            edges=rows[: self.maxEvidence * 2],
            orphanSpans=int(graph.graph.get("orphanSpans", 0)),
        )
        return out, evidence


class ServiceDependenciesInput(ToolInput):
    service: str
    direction: str = Field(default="both", pattern="^(upstream|downstream|both)$")


class GetServiceDependencies(DiagnosticTool[ServiceDependenciesInput]):
    name = "getServiceDependencies"
    description = "What a service calls (downstream) and who calls it (upstream), with edge statistics."
    inputModel = ServiceDependenciesInput
    outputModel = GraphOutput

    async def run(self, ws: Workspace, params: ServiceDependenciesInput) -> tuple[ToolOutput, list[EvidenceRecord]]:
        graph = _requireGraph(ws)
        if params.service not in graph:
            raise ToolRejection(f"service {params.service!r} not in dependency graph")
        rows: list[dict[str, Any]] = []
        if params.direction in ("downstream", "both"):
            rows += [edgeRow(graph, params.service, c) for c in graph.successors(params.service)]
        if params.direction in ("upstream", "both"):
            rows += [edgeRow(graph, c, params.service) for c in graph.predecessors(params.service)]
        text = (
            f"{params.service} calls [{', '.join(sorted(downstream(graph, params.service))) or 'nothing'}] "
            f"and is called by [{', '.join(sorted(upstream(graph, params.service))) or 'nothing'}] (transitive)"
        )
        ev = [
            evidenceFor(
                ws, self.name, SourceType.topology, params.service, f"deps:{params.service}", text, finding="info"
            ),
            *[
                evidenceFor(
                    ws,
                    self.name,
                    SourceType.topology,
                    r["callee"],
                    f"edge:{r['caller']}->{r['callee']}",
                    edgeText(r),
                    finding="anomalous" if r["anomalousSpans"] else "info",
                    attributes={"caller": r["caller"], "errorRate": r["errorRate"]},
                )
                for r in rows[: self.maxEvidence - 1]
            ],
        ]
        return GraphOutput(summary=text, edges=rows, orphanSpans=int(graph.graph.get("orphanSpans", 0))), ev
