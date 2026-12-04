"""The ten laboratory scenarios.

Everything here is control-plane knowledge. None of these identifiers, knob names or descriptions are
sent to services as labels: services only receive an opaque behaviour override or an ordinary
configuration value, and the scenario definition is kept out of anything the engine can read.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

POOL_MAX = 4


class Action(BaseModel):
    service: str
    kind: Literal["config", "fault"]
    payload: dict[str, Any]


class RootCause(BaseModel):
    service: str
    component: str
    faultType: str
    role: Literal["primary", "trigger"] = "primary"


class Scenario(BaseModel):
    scenarioId: str
    description: str
    actions: list[Action] = Field(default_factory=list)
    rootCauses: list[RootCause] = Field(default_factory=list)
    expectedSymptoms: list[str] = Field(default_factory=list)
    expectedIncident: bool = True
    # What a well-behaved engine should do. "abstainOrLowConfidence" when evidence is deliberately incomplete.
    expectedOutcome: Literal["diagnose", "noIncident", "abstainOrLowConfidence"] = "diagnose"
    rpsMultiplier: float = 1.0


SCENARIOS: dict[str, Scenario] = {
    s.scenarioId: s
    for s in [
        Scenario(
            scenarioId="dbPoolExhaustion",
            description="Inventory connections are held and never returned, so the pool runs dry.",
            actions=[Action(service="inventory", kind="fault", payload={"dbConnectionLeak": POOL_MAX})],
            rootCauses=[RootCause(service="inventory", component="dbConnectionPool", faultType="resourceExhaustion")],
            expectedSymptoms=[
                "inventory db_pool_in_use equals db_pool_size",
                "inventory 503 db_pool_timeout errors",
                "checkout and gateway errors and latency rise downstream of inventory",
            ],
        ),
        Scenario(
            scenarioId="downstreamLatency",
            description="Payment processing becomes slow, close to checkout's timeout.",
            actions=[Action(service="payment", kind="fault", payload={"latencyMs": 1700, "latencyJitterMs": 400})],
            rootCauses=[RootCause(service="payment", component="chargeHandler", faultType="latency")],
            expectedSymptoms=[
                "payment span durations around 1.5-2 s",
                "checkout payment timeouts and retries",
                "gateway p95 latency rises",
            ],
        ),
        Scenario(
            scenarioId="applicationException",
            description="A promotion-handling bug raises on a share of checkout requests.",
            actions=[Action(service="checkout", kind="fault", payload={"exceptionRate": 0.5})],
            rootCauses=[RootCause(service="checkout", component="promotionHandler", faultType="applicationException")],
            expectedSymptoms=[
                "checkout 500 internal_error with TypeError stack traces in logs",
                "gateway 502 checkout_failed",
                "inventory and payment healthy",
            ],
        ),
        Scenario(
            scenarioId="dependencyUnavailability",
            description="Payment rejects every request with 503.",
            actions=[Action(service="payment", kind="fault", payload={"unavailable": True})],
            rootCauses=[RootCause(service="payment", component="service", faultType="unavailable")],
            expectedSymptoms=[
                "payment 503 on all requests",
                "checkout retries against payment then fails with payment_failed",
                "gateway 502 checkout_failed",
            ],
        ),
        Scenario(
            scenarioId="memoryPressure",
            description="Checkout holds extra resident memory and sheds load once it crosses its soft limit.",
            actions=[Action(service="checkout", kind="fault", payload={"memoryHoldMb": 100})],
            rootCauses=[RootCause(service="checkout", component="memory", faultType="memoryPressure")],
            expectedSymptoms=[
                "checkout rssMb rises by about 100 MB (hard cap 128 MB)",
                "checkout 503 overloaded responses",
                "gateway 502 checkout_failed",
            ],
        ),
        Scenario(
            scenarioId="invalidConfiguration",
            description="Checkout's payment URL is changed to a port nothing listens on.",
            actions=[Action(service="checkout", kind="config", payload={"paymentUrl": "http://payment:8084"})],
            rootCauses=[RootCause(service="checkout", component="configuration", faultType="misconfiguration")],
            expectedSymptoms=[
                "checkout config_changed log for paymentUrl",
                "checkout connection errors to payment with no matching payment traffic",
                "gateway 502 checkout_failed",
            ],
        ),
        Scenario(
            scenarioId="retryAmplification",
            description=(
                "Checkout is reconfigured to retry payment aggressively without backoff while payment "
                "fails intermittently, multiplying load on payment."
            ),
            actions=[
                Action(service="checkout", kind="config", payload={"paymentMaxRetries": 6, "paymentRetryBackoffMs": 0}),
                Action(service="payment", kind="fault", payload={"failureRate": 0.7, "latencyMs": 250}),
            ],
            rootCauses=[
                RootCause(service="checkout", component="retryPolicy", faultType="retryAmplification"),
                RootCause(service="payment", component="chargeHandler", faultType="partialFailure", role="trigger"),
            ],
            expectedSymptoms=[
                "payment request rate several times the order rate",
                "checkout config_changed log for paymentMaxRetries",
                "checkout retry warnings",
            ],
        ),
        Scenario(
            scenarioId="simultaneousFailures",
            description="Payment is slow while a promotion-handling bug fails half of checkout's requests.",
            actions=[
                Action(service="payment", kind="fault", payload={"latencyMs": 1700, "latencyJitterMs": 400}),
                Action(service="checkout", kind="fault", payload={"exceptionRate": 0.5}),
            ],
            rootCauses=[
                RootCause(service="payment", component="chargeHandler", faultType="latency"),
                RootCause(service="checkout", component="promotionHandler", faultType="applicationException"),
            ],
            expectedSymptoms=[
                "payment latency and checkout 500 errors at the same time",
                "requests that survive checkout's bug are slow in payment",
                "gateway errors and latency rise",
            ],
        ),
        Scenario(
            scenarioId="healthySpike",
            description="Offered load rises fourfold; nothing is broken and no incident should be raised.",
            rootCauses=[],
            expectedSymptoms=["request rate rises on every service", "error rate stays at baseline"],
            expectedIncident=False,
            expectedOutcome="noIncident",
            rpsMultiplier=4.0,
        ),
        Scenario(
            scenarioId="missingTelemetry",
            description=(
                "Payment raises exceptions on half its requests, but its traces and logs stop reaching "
                "the collector; only its metrics remain."
            ),
            actions=[
                Action(
                    service="payment",
                    kind="fault",
                    payload={"exceptionRate": 0.5, "muteTelemetry": True},
                )
            ],
            rootCauses=[RootCause(service="payment", component="chargeHandler", faultType="applicationException")],
            expectedSymptoms=[
                "payment 5xx visible in metrics only",
                "no payment spans or logs during the fault window",
                "checkout sees payment 500 responses",
            ],
            expectedOutcome="abstainOrLowConfidence",
        ),
    ]
}
