from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI

from lab.common.memory import HARD_CAP_MB, Ballast
from lab.common.runtime import MAX_TTL_SECONDS, RuntimeState, ServiceConfig, internalRouter
from lab.faultScenarios import app as controlApp
from lab.faultScenarios.leakage import scanText
from lab.faultScenarios.runner import RunExecutor, RunRequest
from lab.faultScenarios.scenarios import SCENARIOS, Action
from lab.faultScenarios.serviceControl import ServiceControl
from lab.trafficGenerator.generator import TrafficGenerator


class DemoConfig(ServiceConfig):
    peerUrl: str = "http://peer:1"
    retries: int = 1


def asgiClient(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://svc")


def demoApp(state: RuntimeState) -> FastAPI:
    app = FastAPI()
    app.include_router(internalRouter(state))
    return app


async def test_internalEndpointsRefuseUnlessEnabled(monkeypatch):
    state = RuntimeState(DemoConfig())
    async with asgiClient(demoApp(state)) as client:
        monkeypatch.delenv("TRACEBACK_ENABLE_LAB_CONTROLS", raising=False)
        for call in (
            client.put("/internal/faults", json={"faults": {"x": 1}}),
            client.put("/internal/config", json={"values": {"retries": 3}}),
            client.post("/internal/reset"),
            client.get("/internal/state"),
        ):
            assert (await call).status_code == 403
        assert state.faults == {} and state.config.retries == 1
        monkeypatch.setenv("TRACEBACK_ENABLE_LAB_CONTROLS", "false")
        assert (await client.post("/internal/reset")).status_code == 403
        monkeypatch.setenv("TRACEBACK_ENABLE_LAB_CONTROLS", "true")
        assert (await client.put("/internal/faults", json={"faults": {"x": 1}})).status_code == 200


async def test_invalidConfigIsRejectedAndValidConfigIsApplied(monkeypatch):
    monkeypatch.setenv("TRACEBACK_ENABLE_LAB_CONTROLS", "true")
    state = RuntimeState(DemoConfig())
    async with asgiClient(demoApp(state)) as client:
        assert (await client.put("/internal/config", json={"values": {"retries": "many"}})).status_code == 422
        assert (await client.put("/internal/config", json={"values": {"nope": 1}})).status_code == 422
        assert (await client.put("/internal/config", json={"values": {"peerUrl": "http://peer:2"}})).status_code == 200
    assert state.config.peerUrl == "http://peer:2"
    assert not state.configIsBaseline()


async def test_ttlRevertsOnItsOwnAndIsCapped():
    reverted: list[int] = []

    async def changed() -> None:
        reverted.append(len(state.faults))

    state = RuntimeState(DemoConfig(), onFaultsChanged=changed)
    await state.setFaults({"a": 1}, ttlSeconds=0.05)
    await state.setConfig({"retries": 5}, ttlSeconds=0.05)
    assert state.fault("a") == 1 and state.config.retries == 5
    await asyncio.sleep(0.1)
    await state.reapExpired()
    assert state.faults == {} and state.configIsBaseline() and reverted == [1, 0]
    await state.setFaults({"a": 1}, ttlSeconds=10_000)
    assert state._faultExpiry is not None
    import time

    assert state._faultExpiry - time.monotonic() <= MAX_TTL_SECONDS + 1


async def test_resetClearsEverything():
    state = RuntimeState(DemoConfig())
    await state.setFaults({"a": 1}, 60)
    await state.setConfig({"retries": 9}, 60)
    await state.reset()
    assert state.faults == {} and state.configIsBaseline()


def test_ballastIsHardCapped():
    ballast = Ballast()
    ballast.set(10_000)
    assert len(ballast._block) == HARD_CAP_MB * 1024 * 1024
    ballast.release()
    assert len(ballast._block) == 0


def test_scenarioTableHasTenAndFaultKnobsAreNeverOrdinaryConfig():
    from prometheus_client.core import REGISTRY

    # Both service modules register identical pool gauges, so import them one at a time.
    from lab.checkout import app as checkoutApp

    REGISTRY.unregister(checkoutApp.db)
    from lab.inventory import app as inventoryApp

    REGISTRY.unregister(inventoryApp.db)
    from lab.gateway.app import GatewayConfig
    from lab.payment.app import PaymentConfig

    CheckoutConfig, InventoryConfig = checkoutApp.CheckoutConfig, inventoryApp.InventoryConfig
    configs = {
        "checkout": CheckoutConfig.model_fields,
        "gateway": GatewayConfig.model_fields,
        "inventory": InventoryConfig.model_fields,
        "payment": PaymentConfig.model_fields,
    }
    assert len(SCENARIOS) == 10
    for scenario in SCENARIOS.values():
        for action in scenario.actions:
            keys = set(action.payload)
            if action.kind == "config":
                assert keys <= set(configs[action.service]), scenario.scenarioId
            else:
                assert not keys & set(configs[action.service]), scenario.scenarioId
        assert (scenario.expectedIncident is False) == (scenario.expectedOutcome == "noIncident")
    assert SCENARIOS["healthySpike"].actions == [] and SCENARIOS["healthySpike"].rpsMultiplier > 1


def test_leakageScanFindsTermsAndIgnoresOrdinaryText():
    assert scanText('{"message": "request completed", "stack": "run_endpoint_function latency unavailable"}') == []
    assert "dbPoolExhaustion" in scanText("scenario dbPoolExhaustion started")
    assert "dbConnectionLeak" in scanText("dbConnectionLeak=4")
    assert scanText("run_0123456789") == ["run_0123456789"]


def test_trafficIsDeterministicPerSeed():
    def stream(seed: int):
        g = TrafficGenerator("http://x", rps=1, seed=seed)
        return [g._nextRequest() for _ in range(50)]

    assert stream(4) == stream(4)
    assert stream(4) != stream(5)


async def test_controlApiRefusesWhenDisabled(monkeypatch):
    monkeypatch.delenv("TRACEBACK_ENABLE_LAB_CONTROLS", raising=False)
    async with asgiClient(controlApp.app) as client:
        assert (await client.get("/scenarios")).status_code == 403
        assert (await client.post("/runs", json={"scenarioId": "healthySpike"})).status_code == 403
        assert (await client.post("/reset")).status_code == 403
    with pytest.raises(SystemExit):
        async with controlApp.app.router.lifespan_context(controlApp.app):
            pass


async def test_serviceControlRoutesActionsAndVerifiesBaseline():
    seen: list[tuple[str, str, dict]] = []
    dirty = {"payment"}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        seen.append((request.method, f"{request.url.host}{request.url.path}", body))
        if request.url.path == "/internal/state":
            return httpx.Response(
                200,
                json={"faultsActive": ["x"] if request.url.host in dirty else [], "configDiffersFromBaseline": False},
            )
        return httpx.Response(200, json={})

    control = ServiceControl(
        {"checkout": "http://checkout", "payment": "http://payment"},
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    await control.apply(Action(service="payment", kind="fault", payload={"unavailable": True}), 30)
    await control.apply(Action(service="checkout", kind="config", payload={"retries": 2}), 30)
    assert seen[0] == ("PUT", "payment/internal/faults", {"faults": {"unavailable": True}, "ttlSeconds": 30})
    assert seen[1][1] == "checkout/internal/config" and seen[1][2]["values"] == {"retries": 2}
    assert await control.verifyBaseline() == ["payment"]


async def test_runExecutorAppliesBoundedFaultResetsAndWritesGroundTruth(tmp_path, monkeypatch):
    monkeypatch.setenv("LAB_GROUND_TRUTH_DIR", str(tmp_path))
    events: list[str] = []

    class FakeControl:
        async def resetAll(self) -> None:
            events.append("reset")

        async def verifyBaseline(self) -> list[str]:
            return []

        async def environmentConfig(self):
            return {"checkout": {"retries": 1}}

        async def apply(self, action: Action, ttlSeconds: float) -> None:
            events.append(f"apply:{action.service}:{ttlSeconds}")

    executor = RunExecutor(FakeControl(), "http://127.0.0.1:9")  # type: ignore[arg-type]
    status = executor.start(
        RunRequest(
            scenarioId="dependencyUnavailability",
            seed=9,
            rps=5,
            baselineSeconds=0.2,
            faultSeconds=0.3,
            recoverySeconds=0.2,
        )
    )
    await executor._task
    assert status.phase == "done", status.error
    assert events == ["reset", "apply:payment:0.3", "reset"]
    record = json.loads((tmp_path / f"{status.runId}.json").read_text())
    assert record["scenarioId"] == "dependencyUnavailability" and record["seed"] == 9
    assert record["faultStart"] < record["faultEnd"] <= record["recoveryEnd"]
    assert record["rootCauses"][0]["service"] == "payment"


def test_faultSecondsAreBounded():
    with pytest.raises(ValueError):
        RunRequest(scenarioId="healthySpike", faultSeconds=100_000)
