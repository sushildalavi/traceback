"""Checkout orchestrates reservation, payment (with bounded retries) and order recording."""

from __future__ import annotations

import asyncio
import logging
import os
import random
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI
from opentelemetry import trace
from prometheus_client.core import REGISTRY

from lab.common.db import Database, PoolBusy
from lab.common.instrumentation import ApiError, callPeer, instrumentApp, setupTelemetry
from lab.common.memory import Ballast, rssMb
from lab.common.models import OrderRequest
from lab.common.runtime import RuntimeState, ServiceConfig, internalRouter
from lab.common.structuredLog import logEvent

DSN = os.environ.get("LAB_DATABASE_URL", "postgresql://lab:lab@postgres:5432/lab")
tracer = trace.get_tracer("lab.checkout")


class CheckoutConfig(ServiceConfig):
    inventoryUrl: str = os.environ.get("INVENTORY_URL", "http://inventory:8082")
    paymentUrl: str = os.environ.get("PAYMENT_URL", "http://payment:8083")
    inventoryTimeoutSeconds: float = 1.5
    paymentTimeoutSeconds: float = 2.0
    paymentMaxRetries: int = 1
    paymentRetryBackoffMs: int = 100
    memorySoftLimitMb: int = 150
    dbPoolTimeoutSeconds: float = 1.0


db = Database(DSN, maxSize=int(os.environ.get("LAB_DB_POOL_MAX", "4")), timeoutSeconds=1.0)
ballast = Ballast()
rng = random.Random(11)
client = httpx.AsyncClient()


async def syncFaults() -> None:
    ballast.set(float(state.fault("memoryHoldMb", 0)))


state = RuntimeState(CheckoutConfig(), onFaultsChanged=syncFaults)
setupTelemetry("checkout", state)
REGISTRY.register(db)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.open()
    async with db.connection() as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS orders (id uuid PRIMARY KEY, customer text NOT NULL, "
            "total_cents integer NOT NULL, created_at timestamptz NOT NULL DEFAULT now())"
        )
    reaper = asyncio.create_task(state.reaperLoop())
    logEvent(logging.INFO, "checkout ready", poolMax=db.maxSize)
    yield
    reaper.cancel()
    await client.aclose()
    await db.close()


app = FastAPI(title="checkout", lifespan=lifespan)
instrumentApp(app, "checkout")
app.include_router(internalRouter(state))


@app.get("/config")
async def config() -> dict[str, Any]:
    return {**state.config.model_dump(), "dbPoolMaxSize": db.maxSize}


def shedLoadIfMemoryTight() -> None:
    soft = state.config.memorySoftLimitMb
    pressure = (rssMb() - soft) / 40.0
    if pressure > 0 and rng.random() < min(pressure, 1.0):
        raise ApiError(503, "overloaded", f"shedding load: resident memory above {soft} MB")


def applyPromotion(promotion: dict[str, Any] | None) -> int:
    return promotion["discountCents"]  # type: ignore[index]


async def reserveStock(orderRef: str, order: OrderRequest) -> dict[str, Any]:
    cfg = state.config
    response = await callPeer(
        client,
        "inventory",
        "POST",
        f"{cfg.inventoryUrl}/inventory/reserve",
        timeoutSeconds=cfg.inventoryTimeoutSeconds,
        json={"orderRef": orderRef, "items": [i.model_dump() for i in order.items]},
    )
    if response.status_code == 409:
        raise ApiError(409, "insufficient_stock", response.json()["error"]["message"])
    if response.status_code >= 400:
        raise ApiError(502, "inventory_unavailable", f"inventory answered {response.status_code}")
    return response.json()


async def chargeWithRetries(orderRef: str, amountCents: int) -> dict[str, Any]:
    cfg = state.config
    attempts = 1 + cfg.paymentMaxRetries
    for attempt in range(1, attempts + 1):
        with tracer.start_as_current_span("payment.charge_attempt", attributes={"attempt": attempt}):
            try:
                response = await callPeer(
                    client,
                    "payment",
                    "POST",
                    f"{cfg.paymentUrl}/payment/charge",
                    timeoutSeconds=cfg.paymentTimeoutSeconds,
                    json={"orderRef": orderRef, "amountCents": amountCents},
                )
                if response.status_code < 500:
                    if response.status_code == 402:
                        raise ApiError(402, "payment_declined", "payment was declined")
                    return response.json()
                failure = ApiError(502, "payment_failed", f"payment answered {response.status_code}")
            except ApiError as exc:
                if exc.status < 500:
                    raise
                failure = exc
        if attempt == attempts:
            raise failure
        logEvent(
            logging.WARNING, "payment call failed, retrying", attempt=attempt, maxAttempts=attempts, reason=failure.code
        )
        await asyncio.sleep(cfg.paymentRetryBackoffMs / 1000)
    raise AssertionError("unreachable")


@app.post("/checkout", status_code=201)
async def checkout(order: OrderRequest) -> dict[str, Any]:
    shedLoadIfMemoryTight()
    orderId = str(uuid.uuid4())
    if rng.random() < float(state.fault("exceptionRate", 0)):
        applyPromotion(None)
    reservation = await reserveStock(orderId, order)
    await chargeWithRetries(orderId, reservation["totalCents"])
    db.setTimeout(state.config.dbPoolTimeoutSeconds)
    try:
        async with db.connection() as conn:
            await conn.execute(
                "INSERT INTO orders (id, customer, total_cents) VALUES (%s, %s, %s)",
                (orderId, order.customerId, reservation["totalCents"]),
            )
    except PoolBusy as exc:
        raise ApiError(503, "db_pool_timeout", str(exc)) from exc
    logEvent(logging.INFO, "order recorded", orderId=orderId, totalCents=reservation["totalCents"])
    return {"orderId": orderId, "totalCents": reservation["totalCents"], "status": "confirmed"}


@app.get("/checkout/catalog")
async def catalog() -> Any:
    cfg = state.config
    response = await callPeer(
        client, "inventory", "GET", f"{cfg.inventoryUrl}/inventory/items", timeoutSeconds=cfg.inventoryTimeoutSeconds
    )
    if response.status_code >= 400:
        raise ApiError(502, "inventory_unavailable", f"inventory answered {response.status_code}")
    return response.json()
