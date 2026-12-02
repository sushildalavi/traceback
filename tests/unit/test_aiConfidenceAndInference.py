import json

import httpx
import numpy as np
import pytest
from pydantic import BaseModel

from tracebackEngine.confidence import (
    ConfidenceFeatures,
    areaUnderRiskCoverage,
    assessConfidence,
    brierScore,
    expectedCalibrationError,
    fitCalibrator,
    riskCoverageCurve,
    selectiveAccuracy,
    splitTrainValTest,
)
from tracebackEngine.contracts import LlmError, LlmProvider
from tracebackEngine.inference import LlmOutputError, MockProvider, OllamaProvider, buildProvider
from tracebackEngine.schemas import ConfidenceLevel
from tracebackEngine.settings import InferenceSettings


def strong(**kw):
    base = dict(
        independentSources=0.75,
        verifiedFraction=1.0,
        rankingMargin=0.6,
        anomalyStrength=1.0,
        temporalConsistency=1.0,
        contradictionLoad=0.0,
        missingTelemetry=0.0,
        completeness=1.0,
        supportedClaims=2,
    )
    return ConfidenceFeatures(**{**base, **kw})


def test_confidenceLevelsAndCaps():
    a = assessConfidence(strong())
    assert a.level == ConfidenceLevel.high and a.calibratedProbability is None
    assert assessConfidence(strong(supportedClaims=0)).level == ConfidenceLevel.none
    assert assessConfidence(strong(contradictionLoad=0.5)).level == ConfidenceLevel.low
    assert assessConfidence(strong(degraded=True)).level == ConfidenceLevel.low
    assert assessConfidence(strong(independentSources=0.25)).level == ConfidenceLevel.medium
    assert assessConfidence(strong(missingTelemetry=0.7)).level == ConfidenceLevel.low
    weak = ConfidenceFeatures(supportedClaims=1)
    assert assessConfidence(weak).level in (ConfidenceLevel.none, ConfidenceLevel.low)


def test_metrics():
    assert brierScore([1, 0], [1, 0]) == 0
    assert brierScore([0.5, 0.5], [1, 0]) == pytest.approx(0.25)
    assert expectedCalibrationError([0.9] * 10, [1] * 9 + [0]) == pytest.approx(0.0)
    assert expectedCalibrationError([1.0] * 4, [0] * 4) == pytest.approx(1.0)
    curve = riskCoverageCurve([0.9, 0.8, 0.1], [1, 1, 0])
    assert curve[0] == (pytest.approx(1 / 3), 0.0) and curve[-1][1] == pytest.approx(1 / 3)
    assert selectiveAccuracy([0.9, 0.8, 0.1], [1, 1, 0], 2 / 3) == 1.0
    assert selectiveAccuracy([0.9, 0.8, 0.1], [1, 1, 0], 1.0) == pytest.approx(2 / 3)
    assert areaUnderRiskCoverage([0.9, 0.1], [1, 0]) < areaUnderRiskCoverage([0.1, 0.9], [1, 0])
    assert riskCoverageCurve([], []) == []


def test_splitsAreDisjointAndStratified():
    y = [1] * 50 + [0] * 50
    tr, va, te = splitTrainValTest(y, seed=3)
    assert not (set(tr) & set(va) or set(tr) & set(te) or set(va) & set(te))
    assert len(tr) + len(va) + len(te) == 100
    for idx in (tr, va, te):
        assert 0.3 < np.mean(np.asarray(y)[idx]) < 0.7


def test_calibratorFitAndProbability():
    rng = np.random.default_rng(0)
    x = rng.normal(size=(300, 8))
    y = (x[:, 0] + 0.3 * rng.normal(size=300) > 0).astype(int)
    cal, report = fitCalibrator(x, y, seed=1)
    assert report.trainSize + report.validationSize + report.testSize == 300
    assert report.testBrier < 0.25 and report.testEce < 0.2
    f = strong()
    p = assessConfidence(f, cal).calibratedProbability
    assert p is not None and 0.0 <= p <= 1.0
    with pytest.raises(ValueError):
        fitCalibrator(x, np.zeros(300, dtype=int))


class Out(BaseModel):
    answer: str


async def test_mockProviderScriptAndFailures():
    p = MockProvider([Out(answer="a"), {"answer": "b"}, '{"answer": "c"}', "not json", LlmError("down")])
    assert isinstance(p, LlmProvider)
    kw = dict(maxGeneratedTokens=10, timeoutSeconds=1)
    assert (await p.generateStructured("s", "u", Out, **kw)).parsed.answer == "a"
    assert (await p.generateStructured("s", "u", Out, **kw)).parsed.answer == "b"
    r = await p.generateStructured("s", "u", Out, **kw)
    assert r.parsed.answer == "c" and r.usage.promptTokens > 0
    with pytest.raises(LlmOutputError):
        await p.generateStructured("s", "u", Out, **kw)
    with pytest.raises(LlmError):
        await p.generateStructured("s", "u", Out, **kw)
    with pytest.raises(LlmError):
        await p.generateStructured("s", "u", Out, **kw)
    assert len(p.calls) == 6


def settings(**kw):
    return InferenceSettings(provider="ollama", baseUrl="http://ollama.test", **kw)


def provider(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://ollama.test")

    async def noSleep(_: float) -> None:
        return None

    return OllamaProvider(
        settings(), client=client, memoryProbe=kw.pop("memoryProbe", lambda: 32.0), sleep=noSleep, **kw
    )


def okHandler(chatBody=None, tags=None, ps=None, record=None):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/tags":
            return httpx.Response(200, json={"models": tags if tags is not None else [{"name": "qwen2.5:7b-instruct"}]})
        if req.url.path == "/api/ps":
            return httpx.Response(200, json={"models": ps or []})
        if record is not None:
            record.append(json.loads(req.content))
        return httpx.Response(
            200,
            json=chatBody
            or {
                "message": {"content": '{"answer": "hi"}'},
                "prompt_eval_count": 11,
                "eval_count": 3,
                "done_reason": "stop",
            },
        )

    return handler


async def test_ollamaRequestShapeAndTokenAccounting():
    sent = []
    p = provider(okHandler(record=sent))
    r = await p.generateStructured("sys", "usr", Out, maxGeneratedTokens=77, timeoutSeconds=5)
    assert r.parsed.answer == "hi" and (r.usage.promptTokens, r.usage.generatedTokens) == (11, 3)
    body = sent[0]
    assert body["format"]["properties"]["answer"] and body["stream"] is False
    assert body["options"]["num_predict"] == 77 and body["options"]["seed"] == 0 and "num_ctx" in body["options"]
    assert body["messages"][0]["role"] == "system"


async def test_ollamaFailureModes():
    def refuse(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(LlmError, match="not reachable"):
        await provider(refuse).generateStructured("s", "u", Out, maxGeneratedTokens=5, timeoutSeconds=1)
    with pytest.raises(LlmError, match="not installed"):
        await provider(okHandler(tags=[])).generateStructured("s", "u", Out, maxGeneratedTokens=5, timeoutSeconds=1)
    with pytest.raises(LlmError, match="memory"):
        await provider(okHandler(), memoryProbe=lambda: 1.0).generateStructured(
            "s", "u", Out, maxGeneratedTokens=5, timeoutSeconds=1
        )
    bad = {"message": {"content": "garbage"}, "prompt_eval_count": 5, "eval_count": 2}
    with pytest.raises(LlmOutputError) as exc:
        await provider(okHandler(chatBody=bad)).generateStructured(
            "s", "u", Out, maxGeneratedTokens=5, timeoutSeconds=1
        )
    assert exc.value.usage.promptTokens == 5
    cut = {"message": {"content": '{"ans'}, "done_reason": "length", "eval_count": 5}
    with pytest.raises(LlmOutputError, match="truncated"):
        await provider(okHandler(chatBody=cut)).generateStructured(
            "s", "u", Out, maxGeneratedTokens=5, timeoutSeconds=1
        )


async def test_ollamaRetriesTransientErrorsThenSucceeds():
    calls = {"n": 0}
    base = okHandler()

    def flaky(req):
        if req.url.path == "/api/chat":
            calls["n"] += 1
            if calls["n"] < 3:
                return httpx.Response(503)
        return base(req)

    r = await provider(flaky).generateStructured("s", "u", Out, maxGeneratedTokens=5, timeoutSeconds=1)
    assert r.parsed.answer == "hi" and calls["n"] == 3


async def test_loadedModelSkipsMemoryCheck():
    p = provider(okHandler(ps=[{"name": "qwen2.5:7b-instruct"}]), memoryProbe=lambda: 0.1)
    assert (await p.generateStructured("s", "u", Out, maxGeneratedTokens=5, timeoutSeconds=1)).parsed.answer == "hi"


def test_factoryNeverFallsBackToPaidProvider():
    assert isinstance(buildProvider(InferenceSettings(provider="mock")), MockProvider)
    assert isinstance(buildProvider(InferenceSettings(provider="ollama")), OllamaProvider)
    with pytest.raises(ValueError, match="Unsupported"):
        buildProvider(InferenceSettings(provider="openai"))
