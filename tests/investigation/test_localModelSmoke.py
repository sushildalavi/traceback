import os
import time

import pytest

from tests.investigation.syntheticTelemetry import Fault, Scenario, makeSynthetic
from tracebackEngine.contracts import InMemoryCheckpointStore, InMemoryEventSink
from tracebackEngine.inference import OllamaProvider
from tracebackEngine.investigation import investigate
from tracebackEngine.schemas import InvestigationBudget
from tracebackEngine.settings import InferenceSettings

pytestmark = pytest.mark.localModel


async def test_realOllamaEndToEnd():
    syn = makeSynthetic(Scenario(fault=Fault("payment", "error"), deployOnFaultService=True))
    settings = InferenceSettings(
        provider="ollama",
        minFreeMemoryGb=float(os.environ.get("TRACEBACK_SMOKE_MIN_FREE_GB", "6")),
        requestTimeoutSeconds=240,
    )
    llm = OllamaProvider(settings)
    sink = InMemoryEventSink("smoke")
    started = time.perf_counter()
    try:
        state = await investigate(
            "smoke",
            syn.incident,
            syn.source,
            llm,
            sink,
            InMemoryCheckpointStore(),
            InvestigationBudget(maxDurationSeconds=900, maxModelInvocations=8, maxToolCalls=4),
        )
    finally:
        await llm.aclose()
    elapsed = time.perf_counter() - started
    d = state.diagnosis
    print(f"\nSMOKE elapsed={elapsed:.1f}s usage={state.usage.model_dump()}")
    print(
        f"SMOKE outcome={d.outcome} root={d.rootCauseService} confidence={d.confidenceLevel.value} "
        f"abstain={d.abstentionReason}"
    )
    print("SMOKE ranking", [(c.service, round(c.score, 2)) for c in d.ranking])
    print("SMOKE hypotheses", [(h.hypothesisId, h.service, h.status.value) for h in state.hypotheses])
    print("SMOKE actions", [(a.tool, a.status.value, a.error) for a in state.actions])
    print("SMOKE claims", [(c.verdict.value, c.text[:90]) for c in d.claims])
    for e in sink.events:
        if e.kind.value in ("warning", "error"):
            print("SMOKE", e.kind.value, e.summary)
    assert d is not None
    assert state.usage.modelInvocations >= 1
