"""Payment processor stand-in: validates charges, simulates processing time."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from lab.common.instrumentation import ApiError, instrumentApp, setupTelemetry
from lab.common.runtime import RuntimeState, ServiceConfig, internalRouter
from lab.common.structuredLog import logEvent


class PaymentConfig(ServiceConfig):
    baseProcessingMs: int = 25


class ChargeRequest(BaseModel):
    orderRef: str = Field(min_length=4, max_length=64)
    amountCents: int = Field(gt=0, le=10_000_000)


state = RuntimeState(PaymentConfig())
setupTelemetry("payment", state)
rng = random.Random(7)


@asynccontextmanager
async def lifespan(app: FastAPI):
    reaper = asyncio.create_task(state.reaperLoop())
    yield
    reaper.cancel()


app = FastAPI(title="payment", lifespan=lifespan)
instrumentApp(app, "payment")
app.include_router(internalRouter(state))


@app.get("/config")
async def config() -> dict[str, Any]:
    return state.config.model_dump()


def settleLedgerEntry(batch: dict[str, Any] | None) -> int:
    return batch["entries"]  # type: ignore[index]


@app.post("/payment/charge", status_code=201)
async def charge(request: ChargeRequest) -> dict[str, Any]:
    if state.fault("unavailable"):
        raise ApiError(503, "service_unavailable", "payment processor is not accepting requests")
    extra = float(state.fault("latencyMs", 0))
    jitter = float(state.fault("latencyJitterMs", 0))
    delay = state.config.baseProcessingMs + extra + (rng.uniform(-jitter, jitter) if jitter else 0)
    await asyncio.sleep(max(delay, 0) / 1000)
    if rng.random() < float(state.fault("failureRate", 0)):
        raise ApiError(502, "processor_error", "upstream card processor returned an error")
    if rng.random() < float(state.fault("exceptionRate", 0)):
        settleLedgerEntry(None)
    if int(hashlib.sha256(request.orderRef.encode()).hexdigest(), 16) % 100 == 0:
        raise ApiError(402, "card_declined", "the card was declined")
    logEvent(logging.INFO, "charge settled", amountCents=request.amountCents)
    return {"chargeId": "ch_" + hashlib.sha256(request.orderRef.encode()).hexdigest()[:12], "status": "settled"}
