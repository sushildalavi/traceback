from tracebackEngine.schemas import Span, TimeWindow
from tracebackEngine.topology import (
    aggregatePathEvidence,
    analyzeSymptomPropagation,
    buildServiceGraph,
    connectedGroups,
    downstream,
    isReachable,
    upstream,
)


def span(trace, sid, parent, service, start=1.0, dur=10.0, err=False, peer=None, attrs=None):
    return Span(
        traceId=trace,
        spanId=sid,
        parentSpanId=parent,
        service=service,
        operation="op",
        startTime=start,
        durationMs=dur,
        isError=err,
        peerService=peer,
        attributes=attrs or {},
    )


def chain():
    out = []
    for i in range(4):
        t = f"t{i}"
        out += [
            span(t, "a", None, "gw"),
            span(t, "b", "a", "co", err=i == 0),
            span(t, "c", "b", "pay", err=i == 0),
            span(t, "d", "c", "pay", peer="db", attrs={"db.system": "pg"}),
        ]
    return out


def test_edgesAndStats():
    g = buildServiceGraph(chain())
    assert set(g.nodes) == {"gw", "co", "pay", "db"}
    assert g.nodes["db"]["kind"] == "database"
    e = g.edges["gw", "co"]
    assert e["requestCount"] == 4 and e["errorCount"] == 1 and e["errorRate"] == 0.25
    assert e["supportingTraceIds"][0] == "t0"
    assert g.edges["pay", "db"]["requestCount"] == 4


def test_duplicateSpansCountedOnce():
    spans = chain() + chain()
    assert buildServiceGraph(spans).edges["gw", "co"]["requestCount"] == 4


def test_missingParentIsOrphanNotEdge():
    g = buildServiceGraph([span("t", "x", "ghost", "co"), span("t", "y", None, "gw")])
    assert g.graph["orphanSpans"] == 1 and g.number_of_edges() == 0


def test_cyclesAndTraversal():
    spans = [span("t", "a", None, "A"), span("t", "b", "a", "B"), span("t", "c", "b", "A")]
    g = buildServiceGraph(spans)
    assert downstream(g, "A") == {"B"} and upstream(g, "B") == {"A"}
    assert isReachable(g, "A", "B") and isReachable(g, "B", "A")


def test_peerEdgeNotDoubleCountedWhenCalleeInstrumented():
    spans = [span("t", "a", None, "A", peer="B"), span("t", "b", "a", "B")]
    g = buildServiceGraph(spans)
    assert g.edges["A", "B"]["requestCount"] == 1


def test_disconnectedComponentsAndWindow():
    spans = chain() + [span("z", "p", None, "x1"), span("z", "q", "p", "x2")]
    g = buildServiceGraph(spans)
    assert len(connectedGroups(g)) == 2
    w = TimeWindow.fromEpoch(100.0, 200.0)
    assert buildServiceGraph(chain(), w).number_of_nodes() == 0


def test_anomalousSpanCountUsesLatencyThreshold():
    spans = [span("t", "a", None, "gw"), span("t", "b", "a", "co", dur=500.0)]
    g = buildServiceGraph(spans, latencyThresholdsMs={"co": 100.0})
    assert g.edges["gw", "co"]["anomalousSpanCount"] == 1


def test_symptomPropagationFindsDeepestSource():
    g = buildServiceGraph(chain())
    a = analyzeSymptomPropagation(g, {"gw": 110.0, "co": 105.0, "pay": 100.0})
    assert a.sourceCandidates[0] == "pay"
    assert "pay" in a.explainedBy["co"] and a.describe()


def test_cycleKeepsEarliestAsSource():
    spans = [span("t", "a", None, "A"), span("t", "b", "a", "B"), span("t", "c", "b", "A")]
    g = buildServiceGraph(spans)
    a = analyzeSymptomPropagation(g, {"A": 10.0, "B": 12.0})
    assert a.sourceCandidates[0] == "A"


def test_pathEvidence():
    g = buildServiceGraph(chain())
    p = aggregatePathEvidence(g, "gw", "pay")
    assert p and p.shortestPath == ["gw", "co", "pay"] and p.errorRate > 0 and p.supportingTraceIds
    assert aggregatePathEvidence(g, "pay", "gw") is None
    assert aggregatePathEvidence(g, "gw", "gw") is None
