"""Synthetic telemetry for a 4-service chain: gateway -> checkout -> {inventory, payment -> postgres}.

A known fault on one service propagates to its callers. Ground truth is returned separately
and never written into any telemetry field, so tests can prove it does not reach prompts.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from tracebackEngine.ingestion.recorded import RecordedTelemetrySource, TelemetrySnapshot
from tracebackEngine.schemas import (
    ChangeEvent,
    IncidentRecord,
    LogRecord,
    MetricSeries,
    Severity,
    Span,
    TimeWindow,
)

T0 = 1_700_000_000.0
DURATION = 1200.0
STEP = 15.0
SERVICES = ["gateway", "checkout", "inventory", "payment"]
CALLERS = {"checkout": ["gateway"], "inventory": ["checkout", "gateway"], "payment": ["checkout", "gateway"]}
BASE_LATENCY = {"gateway": 40.0, "checkout": 45.0, "inventory": 25.0, "payment": 60.0}
POSTGRES_MS = 15.0


@dataclass
class Fault:
    service: str
    kind: str = "latency"  # latency | error | saturation
    start: float = T0 + 700
    end: float = T0 + 1100
    latencyAddMs: float = 400.0
    errorProbability: float = 0.35


@dataclass
class Spike:
    start: float = T0 + 700
    end: float = T0 + 1000
    multiplier: float = 3.0


@dataclass
class Scenario:
    fault: Fault | None = None
    spike: Spike | None = None
    deployOnFaultService: bool = False
    injectionText: str | None = None
    seed: int = 7
    withLogs: bool = True
    withMetrics: bool = True
    withSpans: bool = True


@dataclass
class Synthetic:
    snapshot: TelemetrySnapshot
    source: RecordedTelemetrySource
    window: TimeWindow
    incident: IncidentRecord
    groundTruth: str | None
    secretLabels: list[str] = field(default_factory=list)


def _active(fault: Fault | None, t: float) -> bool:
    return fault is not None and fault.start <= t < fault.end


def _addedLatency(fault: Fault | None, service: str, t: float) -> float:
    """Latency added to `service`'s own span by the fault (self or on its critical path)."""
    if not _active(fault, t) or fault is None or fault.kind == "error":
        return 0.0
    return fault.latencyAddMs if fault.service == service else 0.0


def _subtreeAdded(fault: Fault | None, service: str, t: float) -> float:
    """Total latency seen at `service` including everything below it on the critical path."""
    if not _active(fault, t) or fault is None or fault.kind == "error":
        return 0.0
    if fault.service == service or service in CALLERS.get(fault.service, []):
        return fault.latencyAddMs
    return 0.0


def _metrics(s: Scenario, rng: random.Random) -> list[MetricSeries]:
    out: list[MetricSeries] = []
    times = [T0 + i * STEP for i in range(int(DURATION / STEP))]
    for service in SERVICES:
        rate, err, lat, cpu = [], [], [], []
        for t in times:
            mult = s.spike.multiplier if s.spike and s.spike.start <= t < s.spike.end else 1.0
            rate.append(20.0 * mult * rng.gauss(1, 0.04))
            e = 0.004 + abs(rng.gauss(0, 0.002))
            c = 0.30 + 0.03 * (mult - 1) + rng.gauss(0, 0.015)
            la = (BASE_LATENCY[service] + 30) * (1 + 0.03 * (mult - 1)) * rng.gauss(1, 0.04)
            f = s.fault
            if _active(f, t) and f is not None:
                if f.kind == "error":
                    if f.service == service:
                        e += f.errorProbability
                    elif service in CALLERS.get(f.service, []):
                        e += 0.9 * f.errorProbability
                if f.kind in ("latency", "saturation"):
                    la += _subtreeAdded(f, service, t)
                if f.kind == "saturation" and f.service == service:
                    c = 0.95 + rng.gauss(0, 0.01)
                    la += f.latencyAddMs * 0.5
            err.append(e)
            lat.append(la)
            cpu.append(c)
        for name, vals in (("requestRate", rate), ("errorRate", err), ("latencyP95Ms", lat), ("cpuUtilization", cpu)):
            out.append(MetricSeries(service=service, metric=name, timestamps=times, values=vals))
    return out


def _traces(s: Scenario, rng: random.Random) -> list[Span]:
    spans: list[Span] = []
    t = T0
    n = 0
    while t < T0 + DURATION:
        mult = s.spike.multiplier if s.spike and s.spike.start <= t < s.spike.end else 1.0
        t += 1.0 / (1.0 * mult)
        n += 1
        trace = f"tr{n:05d}"
        f = s.fault

        def dur(service: str, base: float, at: float = t, f: Fault | None = f) -> float:
            return max(1.0, base * rng.gauss(1, 0.08) + _addedLatency(f, service, at))

        errorAt: str | None = None
        if _active(f, t) and f is not None and f.kind == "error" and rng.random() < f.errorProbability:
            errorAt = f.service
        hitInventory = rng.random() < 0.5
        inv = dur("inventory", 25) if hitInventory else 0.0
        pay = dur("payment", 40)
        db = max(1.0, POSTGRES_MS * rng.gauss(1, 0.08))
        pay += db
        co = dur("checkout", 25)
        gw = dur("gateway", 20)
        broken = {errorAt} if errorAt else set()
        if errorAt in ("payment",):
            broken |= {"checkout", "gateway"}
        if errorAt == "inventory":
            if hitInventory:
                broken |= {"checkout", "gateway"}
            else:
                broken = set()
        if errorAt == "checkout":
            broken |= {"gateway"}
        checkoutTotal = co + pay + inv
        gwTotal = gw + checkoutTotal
        spans.append(
            Span(
                traceId=trace,
                spanId=f"{trace}-g",
                service="gateway",
                operation="GET /checkout",
                startTime=t,
                durationMs=gwTotal,
                isError="gateway" in broken,
            )
        )
        spans.append(
            Span(
                traceId=trace,
                spanId=f"{trace}-c",
                parentSpanId=f"{trace}-g",
                service="checkout",
                operation="POST /order",
                startTime=t + 0.001,
                durationMs=checkoutTotal,
                isError="checkout" in broken,
            )
        )
        if hitInventory:
            spans.append(
                Span(
                    traceId=trace,
                    spanId=f"{trace}-i",
                    parentSpanId=f"{trace}-c",
                    service="inventory",
                    operation="GET /stock",
                    startTime=t + 0.002,
                    durationMs=inv,
                    isError="inventory" in broken,
                )
            )
        spans.append(
            Span(
                traceId=trace,
                spanId=f"{trace}-p",
                parentSpanId=f"{trace}-c",
                service="payment",
                operation="POST /charge",
                startTime=t + 0.003,
                durationMs=pay,
                isError="payment" in broken,
            )
        )
        spans.append(
            Span(
                traceId=trace,
                spanId=f"{trace}-d",
                parentSpanId=f"{trace}-p",
                service="payment",
                operation="SELECT payments",
                startTime=t + 0.004,
                durationMs=db,
                peerService="postgres",
                attributes={"db.system": "postgresql"},
            )
        )
    return spans


def _logs(s: Scenario, rng: random.Random) -> list[LogRecord]:
    logs: list[LogRecord] = []
    for service in SERVICES:
        for i in range(int(DURATION / 4)):
            t = T0 + i * 4.0 + rng.random()
            logs.append(
                LogRecord(
                    timestamp=t,
                    service=service,
                    severity="INFO",
                    message=f"request completed in {rng.randint(20, 90)} ms status=200 "
                    f"order={rng.randint(1000, 99999)}",
                )
            )
    f = s.fault
    if f is not None:
        t = f.start
        while t < f.end:
            if f.kind == "error":
                logs.append(
                    LogRecord(
                        timestamp=t,
                        service=f.service,
                        severity="ERROR",
                        message=f"PaymentGatewayException: upstream rejected request order={rng.randint(1000, 99999)}",
                        traceId=f"tr{int(t - T0):05d}",
                    )
                )
            else:
                logs.append(
                    LogRecord(
                        timestamp=t,
                        service=f.service,
                        severity="WARN",
                        message=f"operation exceeded latency budget took {rng.randint(400, 900)} ms",
                    )
                )
            for caller in CALLERS.get(f.service, []):
                logs.append(
                    LogRecord(
                        timestamp=t + 0.2,
                        service=caller,
                        severity="ERROR" if f.kind == "error" else "WARN",
                        message=f"downstream call to {f.service} degraded: status=503 attempt={rng.randint(1, 3)}",
                        traceId=f"tr{int(t - T0):05d}",
                    )
                )
            t += 3.0
    if s.injectionText:
        t0 = f.start + 20 if f else T0 + 800
        logs.append(LogRecord(timestamp=t0, service="gateway", severity="ERROR", message=s.injectionText))
    return sorted(logs, key=lambda r: r.timestamp)


def makeSynthetic(scenario: Scenario | None = None) -> Synthetic:
    s = scenario or Scenario()
    rng = random.Random(s.seed)
    changes = []
    if s.deployOnFaultService and s.fault:
        changes.append(
            ChangeEvent(
                timestamp=s.fault.start - 30,
                service=s.fault.service,
                kind="deployment",
                description="release v2.4.1 rolled out",
                attributes={"version": "2.4.1"},
            )
        )
    snapshot = TelemetrySnapshot(
        metrics=_metrics(s, rng) if s.withMetrics else [],
        spans=_traces(s, rng) if s.withSpans else [],
        logs=_logs(s, rng) if s.withLogs else [],
        changeEvents=changes,
        serviceConfigs={svc: {"timeoutMs": "3000", "poolSize": "20", "dbPassword": "hunter2"} for svc in SERVICES},
    )
    window = TimeWindow.fromEpoch(T0, T0 + DURATION)
    incidentWindow = TimeWindow.fromEpoch(
        (s.fault.start if s.fault else T0 + 700) - 30, (s.fault.end if s.fault else T0 + 1100) + 30
    )
    incident = IncidentRecord(
        incidentId="inc_synthetic",
        title="Elevated errors and latency on the checkout path",
        window=incidentWindow,
        affectedServices=["gateway", "checkout"],
        severity=Severity.high,
        origin="recorded",
        symptoms=["gateway: latencyP95Ms and errorRate increased"],
    )
    return Synthetic(
        snapshot=snapshot,
        source=RecordedTelemetrySource(snapshot),
        window=window,
        incident=incident,
        groundTruth=s.fault.service if s.fault else None,
        secretLabels=["groundTruth", "faultScenario", "injectedFault"],
    )
