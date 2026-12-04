import json

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("mcp")
pytest.importorskip("langchain_ollama")

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from apps.mcp.server import RANK_TOOL, buildServer, callTool, toolList
from evaluations.adapters.rcaeval import loadCase
from evaluations.experiments import agent as experiment
from tracebackEngine.agent.graph import MAX_CALLS_PER_TURN, Verdict, buildAgent
from tracebackEngine.diagnosticTools.registry import defaultRegistry
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.ingestion.recorded import RecordedTelemetrySource


class FakeModel(GenericFakeChatModel):
    verdict: Verdict | None  # None stands for unparseable output

    def bind_tools(self, tools, **kwargs):
        return self

    def with_structured_output(self, schema, **kwargs):
        error = None if self.verdict else ValueError("not json")
        raw = AIMessage(content="", usage_metadata={"input_tokens": 900, "output_tokens": 1, "total_tokens": 901})
        return RunnableLambda(lambda _: {"raw": raw, "parsed": self.verdict, "parsing_error": error})


@pytest.fixture
async def workspace(tmp_path):
    pandas = pytest.importorskip("pandas")
    times = list(range(1000, 1400, 5))
    after = [t >= 1200 for t in times]
    pandas.DataFrame(
        {"time": times, "pay_cpu": [90.0 if a else 5.0 for a in after], "web_cpu": [5.0] * len(times)}
    ).to_parquet(tmp_path / "metrics.parquet")
    (tmp_path / "inject_time.txt").write_text("1200")
    snapshot, incident = loadCase(tmp_path, "case_test")
    return await Workspace.load(RecordedTelemetrySource(snapshot), incident)


def model(verdict: Verdict | None, *replies: AIMessage) -> FakeModel:
    return FakeModel(messages=iter(replies), verdict=verdict)


async def test_agent_runs_tools_and_rejects_invented_evidence(workspace):
    call = AIMessage(content="", tool_calls=[{"name": "getAnomalousMetrics", "args": {}, "id": "1"}])
    verdict = Verdict(service="pay", mechanism="cpu", evidenceIds=["ev_invented"])
    state = await buildAgent(workspace, model(verdict, call, AIMessage(content="done"))).ainvoke({})
    assert [c["tool"] for c in state["toolCalls"]] == ["getAnomalousMetrics"] * 2  # the seeded call, then the model's
    assert state["outcome"] == "abstained" and "never collected" in state["reason"]


async def test_agent_abstains_without_supporting_evidence(workspace):
    verdict = Verdict(service="pay", mechanism="cpu", evidenceIds=[])
    state = await buildAgent(workspace, model(verdict, AIMessage(content="done"))).ainvoke({})
    assert state["outcome"] == "abstained"


async def test_agent_stops_at_the_step_limit(workspace):
    calls = [
        AIMessage(content="", tool_calls=[{"name": "getAnomalousMetrics", "args": {"topK": i + 1}, "id": str(i)}])
        for i in range(5)
    ]
    verdict = Verdict(service="pay", mechanism="cpu", evidenceIds=[])
    state = await buildAgent(workspace, model(verdict, *calls), maxSteps=2).ainvoke({})
    assert len(state["toolCalls"]) == 3  # the seeded call plus two steps


async def test_agent_diagnoses_with_cited_anomalous_evidence(workspace):
    result = await defaultRegistry().execute(workspace, "getAnomalousMetrics", {})
    cited = next(e.evidenceId for e in result.evidence if e.service == "pay")
    call = AIMessage(content="", tool_calls=[{"name": "getAnomalousMetrics", "args": {}, "id": "1"}])
    verdict = Verdict(service="pay", mechanism="cpu", evidenceIds=[cited])
    state = await buildAgent(workspace, model(verdict, call, AIMessage(content="done"))).ainvoke({})
    assert state["outcome"] == "diagnosed" and state["reason"] == ""
    assert state["maxPromptTokens"] == 900


async def test_agent_marks_an_unparseable_verdict_invalid(workspace):
    state = await buildAgent(workspace, model(None, AIMessage(content="done"))).ainvoke({})
    assert state["outcome"] == "invalid" and "not json" in state["reason"]


async def test_agent_replies_to_calls_over_the_per_turn_cap(workspace):
    ids = [str(i) for i in range(MAX_CALLS_PER_TURN + 2)]
    calls = AIMessage(content="", tool_calls=[{"name": "getAnomalousMetrics", "args": {}, "id": i} for i in ids])
    state = await buildAgent(workspace, model(None, calls, AIMessage(content="done"))).ainvoke({})
    assert len(state["toolCalls"]) == MAX_CALLS_PER_TURN
    assert [m.tool_call_id for m in state["messages"] if m.type == "tool"] == ids


async def test_a_raising_case_is_recorded_as_error(monkeypatch, tmp_path):
    async def fail(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(experiment, "runCase", fail)
    row = await experiment.tryCase(tmp_path, "case_test", None, 5)
    assert row["outcome"] == "error" and row["reason"] == "RuntimeError: boom" and row["service"] is None


def test_summarise_counts_each_outcome_separately():
    outcomes = [("diagnosed", "pay"), ("abstained", "pay"), ("invalid", None), ("error", None)]
    rows = [
        {"caseId": str(i), "outcome": o, "service": s, "rankerTop": "pay", "toolCalls": [], "seconds": 1.0}
        for i, (o, s) in enumerate(outcomes)
    ]
    summary = experiment.summarise(rows, {r["caseId"]: "pay" for r in rows})
    assert (summary["diagnosed"], summary["invalid"], summary["errors"]) == (1, 1, 1)
    assert summary["top1"] == 0.25 and summary["abstention"] == 0.25 and summary["selectiveAccuracy"] == 1.0


async def test_mcp_lists_and_calls_read_only_tools(workspace):
    registry = defaultRegistry().without("inspectSourceCode")
    names = [t.name for t in toolList(registry)]
    assert RANK_TOOL in names and "inspectSourceCode" not in names
    assert json.loads(await callTool(workspace, registry, RANK_TOOL, {}))
    with pytest.raises(ValueError):
        await callTool(workspace, registry, "inspectSourceCode", {})
    assert buildServer(workspace).name == "traceback"


async def test_agent_refuses_an_identical_repeat_call(workspace):
    same = [
        AIMessage(content="", tool_calls=[{"name": "getAnomalousMetrics", "args": {"topK": 3}, "id": str(i)}])
        for i in range(3)
    ]
    verdict = Verdict(service="pay", mechanism="cpu", evidenceIds=[])
    state = await buildAgent(workspace, model(verdict, *same, AIMessage(content="done"))).ainvoke({})
    assert len(state["toolCalls"]) == 2  # the seeded call, and the first of the three identical ones
    assert any("already run" in str(m.content) for m in state["messages"])
