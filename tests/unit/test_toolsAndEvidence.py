import pytest

from tests.investigation.syntheticTelemetry import Fault, Scenario, makeSynthetic
from tracebackEngine.contracts import LlmError
from tracebackEngine.diagnosticTools import Workspace, WorkspaceConfig, defaultRegistry, toolCatalogForPrompt
from tracebackEngine.diagnosticTools.base import ToolRejection
from tracebackEngine.diagnosticTools.contextTools import redactConfig, resolveInsideRoot
from tracebackEngine.evidence import filterClaims, verifyClaim, verifyClaims, verifyDeterministic
from tracebackEngine.evidence.semantic import JudgeResponse, lexicalSupport
from tracebackEngine.inference import MockProvider
from tracebackEngine.schemas import ActionStatus, Claim, VerificationVerdict, makeEvidenceId

EXPECTED = {
    "getServiceMetrics",
    "getAnomalousMetrics",
    "compareTimeWindows",
    "searchLogTemplates",
    "getFailedTraces",
    "getTraceDetails",
    "getDependencyGraph",
    "getServiceDependencies",
    "getDeploymentHistory",
    "getServiceConfiguration",
    "inspectSourceCode",
}


@pytest.fixture
async def ws(tmp_path):
    syn = makeSynthetic(Scenario(fault=Fault("payment", "error"), deployOnFaultService=True))
    (tmp_path / "payment").mkdir()
    (tmp_path / "payment" / "app.py").write_text("def charge():\n    raise TimeoutError('db')\n")
    return await Workspace.load(syn.source, syn.incident, repoRoot=tmp_path)


def test_registryHasElevenTools():
    reg = defaultRegistry()
    assert set(reg.names()) == EXPECTED
    cat = toolCatalogForPrompt()
    assert all(n in cat for n in EXPECTED)


async def test_everyToolReturnsEvidenceWithStableIds(ws):
    reg = defaultRegistry()
    trace = ws.spans[0].traceId
    calls = [
        ("getServiceMetrics", {"service": "payment"}),
        ("getAnomalousMetrics", {}),
        ("compareTimeWindows", {"service": "payment", "metric": "errorRate"}),
        ("searchLogTemplates", {}),
        ("getFailedTraces", {}),
        ("getTraceDetails", {"traceId": trace}),
        ("getDependencyGraph", {}),
        ("getServiceDependencies", {"service": "payment"}),
        ("getDeploymentHistory", {}),
        ("getServiceConfiguration", {"service": "payment"}),
        ("inspectSourceCode", {"path": "payment/app.py"}),
    ]
    for name, args in calls:
        first = await reg.execute(ws, name, args)
        second = await reg.execute(ws, name, args)
        assert first.status == ActionStatus.succeeded, (name, first.error)
        assert first.evidence, name
        assert [e.evidenceId for e in first.evidence] == [e.evidenceId for e in second.evidence]
        for e in first.evidence:
            assert e.sourceRef.locator and e.provenance.collectedBy == name
            assert e.evidenceId == makeEvidenceId(
                e.incidentId, e.sourceType.value, e.service, e.sourceRef.locator, e.observation
            )


async def test_badParametersAreRejectedNotExecuted(ws):
    reg = defaultRegistry()
    for name, args in [
        ("getServiceMetrics", {}),
        ("getServiceMetrics", {"service": "payment", "bogus": 1}),
        ("getFailedTraces", {"limit": 999}),
        ("nope", {}),
        ("getServiceDependencies", {"service": "payment", "direction": "x"}),
        ("getServiceMetrics", {"service": "does-not-exist"}),
    ]:
        r = await reg.execute(ws, name, args)
        assert r.status == ActionStatus.rejected and r.error and not r.evidence


async def test_configRedactsSecrets(ws):
    r = await defaultRegistry().execute(ws, "getServiceConfiguration", {"service": "payment"})
    assert "hunter2" not in str(r.data) and "hunter2" not in r.evidence[0].observation
    assert redactConfig({"apiKey": "x", "poolSize": "3"}) == {"apiKey": "[redacted]", "poolSize": "3"}


async def test_sourceInspectionBoundary(ws, tmp_path):
    reg = defaultRegistry()
    outside = tmp_path.parent / "secret.txt"
    outside.write_text("top secret")
    (tmp_path / "link").symlink_to(outside)
    for bad in ["../secret.txt", "/etc/passwd", "payment/../../secret.txt", "link", "payment", "missing.py"]:
        r = await reg.execute(ws, "inspectSourceCode", {"path": bad})
        assert r.status == ActionStatus.rejected, bad
    big = tmp_path / "big.py"
    big.write_text("x" * 300_000)
    assert (await reg.execute(ws, "inspectSourceCode", {"path": "big.py"})).status == ActionStatus.rejected
    ok = await reg.execute(ws, "inspectSourceCode", {"path": "payment/app.py", "contains": "raise"})
    assert ok.status == ActionStatus.succeeded and ok.data["lines"] == ["2:     raise TimeoutError('db')"]
    with pytest.raises(ToolRejection):
        resolveInsideRoot(tmp_path, "a\x00b")


async def test_resultSizeLimitTruncates(ws):
    r = await defaultRegistry().execute(ws, "getServiceMetrics", {"service": "payment"}, maxResultBytes=50)
    assert r.truncated and r.data["truncated"] is True


async def test_missingTelemetryToolsDegradeToRejection():
    syn = makeSynthetic(Scenario(fault=Fault("payment", "error"), withSpans=False, withLogs=False))
    w = await Workspace.load(syn.source, syn.incident, WorkspaceConfig())
    reg = defaultRegistry()
    assert (await reg.execute(w, "getDependencyGraph", {})).status == ActionStatus.rejected
    assert (await reg.execute(w, "searchLogTemplates", {})).status == ActionStatus.rejected
    assert (await reg.execute(w, "getAnomalousMetrics", {})).status == ActionStatus.succeeded


async def test_graphDisabledWorkspaceHasNoGraph():
    syn = makeSynthetic(Scenario(fault=Fault("payment", "error")))
    w = await Workspace.load(syn.source, syn.incident, WorkspaceConfig(useGraph=False, useLogTemplates=False))
    assert w.graph is None and w.logAnalysis is None


# ------------------------------------------------------------------ verification


async def evidenceStore(ws):
    reg = defaultRegistry()
    r = await reg.execute(ws, "getAnomalousMetrics", {"service": "payment"})
    t = await reg.execute(ws, "getFailedTraces", {})
    return {e.evidenceId: e for e in r.evidence + t.evidence}


async def test_fabricatedIdsRejected(ws):
    store = await evidenceStore(ws)
    claim = Claim(text="payment errors", evidenceIds=["ev_deadbeefdeadbeef"])
    out = await verifyClaim(claim, store, ws.incident.incidentId, ws.knownServices())
    assert out.verdict == VerificationVerdict.invalidCitation
    kept, removed = filterClaims([out])
    assert not kept and removed


async def test_citationAloneIsNotSupport(ws):
    store = await evidenceStore(ws)
    eid = next(iter(store))
    unrelated = Claim(text="The cache eviction policy caused heap fragmentation", evidenceIds=[eid], kind="inferred")
    out = await verifyClaim(unrelated, store, ws.incident.incidentId, ws.knownServices())
    assert out.verdict != VerificationVerdict.supported
    kept, _ = filterClaims([out])
    assert kept and "uncertain" in kept[0].verificationNotes[-1]
    observed = unrelated.model_copy(update={"kind": "observed"})
    out2 = await verifyClaim(observed, store, ws.incident.incidentId, ws.knownServices())
    assert filterClaims([out2])[0] == []


async def test_groundedClaimSupportedAndNumbersChecked(ws):
    store = await evidenceStore(ws)
    rec = next(e for e in store.values() if e.sourceType.value == "metric")
    good = Claim(text=rec.observation, evidenceIds=[rec.evidenceId], kind="observed")
    assert (
        await verifyClaim(good, store, ws.incident.incidentId, ws.knownServices())
    ).verdict == VerificationVerdict.supported
    badNumber = Claim(text=f"{rec.service} errorRate reached 97.5 percent", evidenceIds=[rec.evidenceId])
    det = verifyDeterministic(badNumber, store, ws.incident.incidentId, ws.knownServices())
    assert det.verdict == VerificationVerdict.insufficient and "numbers" in det.notes[0]


async def test_ownershipServiceAndTimestampChecks(ws):
    store = await evidenceStore(ws)
    rec = next(e for e in store.values() if e.sourceType.value == "metric")
    wrongIncident = verifyDeterministic(Claim(text="x", evidenceIds=[rec.evidenceId]), store, "inc_other", [])
    assert wrongIncident.verdict == VerificationVerdict.invalidCitation
    svc = verifyDeterministic(
        Claim(text="inventory is failing", evidenceIds=[rec.evidenceId]),
        store,
        ws.incident.incidentId,
        ws.knownServices(),
    )
    assert svc.verdict == VerificationVerdict.insufficient and "inventory" in svc.notes[0]
    ts = verifyDeterministic(
        Claim(text=f"{rec.service} degraded at 2001-01-01T00:00:00Z", evidenceIds=[rec.evidenceId]),
        store,
        ws.incident.incidentId,
        ws.knownServices(),
    )
    assert ts.verdict == VerificationVerdict.insufficient and "timestamp" in ts.notes[0]
    assert (
        verifyDeterministic(Claim(text="x", evidenceIds=[]), store, "i", []).verdict == VerificationVerdict.insufficient
    )


async def test_directionConflictIsContradiction(ws):
    reg = defaultRegistry()
    r = await reg.execute(ws, "getAnomalousMetrics", {"service": "inventory"})
    store = {e.evidenceId: e for e in r.evidence}
    claim = Claim(text="inventory is failing with elevated errors", evidenceIds=list(store))
    out = await verifyClaim(claim, store, ws.incident.incidentId, ws.knownServices())
    assert out.verdict == VerificationVerdict.contradicted


async def test_llmJudgeCannotSupportUngroundedClaim(ws):
    store = await evidenceStore(ws)
    eid = next(iter(store))
    claim = Claim(text="Kernel scheduler starvation explains everything", evidenceIds=[eid])
    judge = MockProvider([JudgeResponse(verdict="supported", rationale="fine")])
    out = await verifyClaim(claim, store, ws.incident.incidentId, ws.knownServices(), judge)
    assert out.verdict == VerificationVerdict.insufficient


async def test_judgeUnavailableFallsBackToLexical(ws):
    store = await evidenceStore(ws)
    rec = next(e for e in store.values() if e.sourceType.value == "metric")
    judge = MockProvider([LlmError("down")])
    out = await verifyClaims(
        [Claim(text=rec.observation, evidenceIds=[rec.evidenceId], kind="observed")],
        store,
        ws.incident.incidentId,
        ws.knownServices(),
        judge,
    )
    assert out[0].verdict == VerificationVerdict.supported and "unavailable" in out[0].verificationNotes[-1]


def test_lexicalSupportBounds():
    assert lexicalSupport("", []) == 0.0
