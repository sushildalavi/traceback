from __future__ import annotations

import numpy as np
import pandas as pd

from evaluations.adapters.rcaeval import loadCase
from tracebackEngine.ingestion import RecordedTelemetrySource

INJECT = 1_705_733_346


def writeCase(directory, *, withTraces=True, withLogs=True):
    times = np.arange(INJECT - 600, INJECT + 300)
    pd.DataFrame(
        {
            "time": times,
            "frontend_cpu": np.linspace(0, 1, len(times)),
            "emailservice_latency-50": np.full(len(times), np.nan),
            "emailservice_mem": np.ones(len(times)),
        }
    ).to_parquet(directory / "metrics.parquet")
    (directory / "inject_time.txt").write_text(str(INJECT))
    if withTraces:
        rows = [
            ("t1", "s1", "", "frontendservice", "Convert", "front/op", (INJECT + 1) * 10**6, 5000),
            ("t1", "s2", "s1", "emailservice", "Send", "email/op", (INJECT + 1) * 10**6 + 100, 2000),
            ("t2", None, None, "emailservice", "Send", "email/op", (INJECT + 2) * 10**6, 2000),
        ]
        pd.DataFrame(
            rows,
            columns=[
                "traceID",
                "spanID",
                "parentSpanID",
                "serviceName",
                "methodName",
                "operationName",
                "startTime",
                "duration",
            ],
        ).astype({"startTime": "Int64", "duration": "Int64"}).to_parquet(directory / "traces.parquet")
    if withLogs:
        pd.DataFrame(
            {
                "timestamp": [INJECT + 1, INJECT + 2],
                "container_name": ["emailservice", "frontend"],
                "message": ["connection refused while sending", "request ok"],
            }
        ).to_parquet(directory / "logs.parquet")


async def test_loadCaseConvertsAllModalitiesWithoutLabels(tmp_path):
    writeCase(tmp_path)
    snapshot, incident = loadCase(tmp_path, "case_x")
    assert {(m.service, m.metric) for m in snapshot.metrics} == {
        ("frontend", "cpu"),
        ("emailservice", "mem"),
    }  # all-NaN series dropped
    spans = {s.spanId: s for s in snapshot.spans}
    assert set(spans) == {"s1", "s2"}  # span without an id discarded
    assert spans["s1"].service == "frontend" and spans["s1"].parentSpanId is None
    assert spans["s2"].parentSpanId == "s1" and spans["s2"].durationMs == 2.0
    assert spans["s1"].startTime == INJECT + 1 and not spans["s1"].isError
    assert [(r.service, r.severity) for r in snapshot.logs] == [("emailservice", "ERROR"), ("frontend", "INFO")]
    assert incident.incidentId == "case_x" and incident.window.startEpoch == INJECT
    assert incident.affectedServices == ["frontend"] and incident.origin == "rcaeval"
    dump = (snapshot.model_dump_json() + incident.model_dump_json()).lower()
    assert "disk" not in dump and "rootcause" not in dump
    availability = await RecordedTelemetrySource(snapshot).availability()
    assert availability.metrics and availability.traces and availability.logs


def test_loadCaseHandlesMissingModalities(tmp_path):
    writeCase(tmp_path, withTraces=False, withLogs=False)
    snapshot, _ = loadCase(tmp_path, "case_y")
    assert snapshot.spans == [] and snapshot.logs == [] and snapshot.metrics
    assert any("traces not provided" in n for n in snapshot.notes) and any(
        "logs not provided" in n for n in snapshot.notes
    )


def test_loadCaseSamplesWholeTracesDeterministically(tmp_path):
    writeCase(tmp_path, withTraces=False, withLogs=False)
    rows = [
        (f"t{i}", f"s{i}{j}", "", "emailservice", "m", "op", (INJECT + i) * 10**6, 10)
        for i in range(50)
        for j in range(2)
    ]
    pd.DataFrame(
        rows,
        columns=[
            "traceID",
            "spanID",
            "parentSpanID",
            "serviceName",
            "methodName",
            "operationName",
            "startTime",
            "duration",
        ],
    ).astype({"startTime": "Int64", "duration": "Int64"}).to_parquet(tmp_path / "traces.parquet")
    first, _ = loadCase(tmp_path, "c", maxSpans=40, seed=2)
    second, _ = loadCase(tmp_path, "c", maxSpans=40, seed=2)
    assert len(first.spans) == 40 and [s.spanId for s in first.spans] == [s.spanId for s in second.spans]
    perTrace: dict[str, int] = {}
    for s in first.spans:
        perTrace[s.traceId] = perTrace.get(s.traceId, 0) + 1
    assert set(perTrace.values()) == {2}
