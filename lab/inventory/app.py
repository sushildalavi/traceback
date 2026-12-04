"""Inventory service backed by PostgreSQL (synthetic catalog, deliberately tiny pool)."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from prometheus_client.core import REGISTRY
from pydantic import BaseModel, Field

from lab.common.db import Database, PoolBusy
from lab.common.instrumentation import ApiError, instrumentApp, setupTelemetry
from lab.common.models import OrderItem
from lab.common.runtime import RuntimeState, ServiceConfig, internalRouter
from lab.common.structuredLog import logEvent

DSN = os.environ.get("LAB_DATABASE_URL", "postgresql://lab:lab@postgres:5432/lab")


class InventoryConfig(ServiceConfig):
    dbPoolTimeoutSeconds: float = 1.0
    reserveWorkMs: int = 10


class ReserveRequest(BaseModel):
    orderRef: str = Field(min_length=4, max_length=64)
    items: list[OrderItem] = Field(min_length=1, max_length=5)


db = Database(DSN, maxSize=int(os.environ.get("LAB_DB_POOL_MAX", "4")), timeoutSeconds=1.0)


async def syncFaults() -> None:
    await db.holdConnections(int(state.fault("dbConnectionLeak", 0)))


state = RuntimeState(InventoryConfig(), onFaultsChanged=syncFaults)
setupTelemetry("inventory", state)
REGISTRY.register(db)

SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory (
  sku text PRIMARY KEY, name text NOT NULL, price_cents integer NOT NULL, stock integer NOT NULL);
"""


async def seed() -> None:
    async with db.connection() as conn:
        await conn.execute(SCHEMA)
        for n in range(1, 41):
            await conn.execute(
                "INSERT INTO inventory VALUES (%s, %s, %s, %s) ON CONFLICT (sku) DO UPDATE SET stock = 10000000",
                (f"SKU-{n:03d}", f"Synthetic item {n}", 500 + 37 * n, 10_000_000),
            )


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.open()
    await seed()
    reaper = asyncio.create_task(state.reaperLoop())
    logEvent(logging.INFO, "inventory ready", poolMax=db.maxSize)
    yield
    reaper.cancel()
    await db.close()


app = FastAPI(title="inventory", lifespan=lifespan)
instrumentApp(app, "inventory")
app.include_router(internalRouter(state))


@app.get("/config")
async def config() -> dict[str, Any]:
    return {**state.config.model_dump(), "dbPoolMaxSize": db.maxSize}


@app.get("/inventory/items")
async def listItems() -> list[dict[str, Any]]:
    db.setTimeout(state.config.dbPoolTimeoutSeconds)
    try:
        async with db.connection() as conn:
            cursor = await conn.execute("SELECT sku, name, price_cents, stock FROM inventory ORDER BY sku LIMIT 20")
            rows = await cursor.fetchall()
    except PoolBusy as exc:
        raise ApiError(503, "db_pool_timeout", str(exc)) from exc
    return [{"sku": r[0], "name": r[1], "priceCents": r[2], "stock": r[3]} for r in rows]


@app.post("/inventory/reserve", status_code=201)
async def reserve(request: ReserveRequest) -> dict[str, Any]:
    db.setTimeout(state.config.dbPoolTimeoutSeconds)
    reserved: list[dict[str, Any]] = []
    try:
        async with db.connection() as conn:
            for item in request.items:
                cursor = await conn.execute(
                    "UPDATE inventory SET stock = stock - %s WHERE sku = %s AND stock >= %s RETURNING price_cents",
                    (item.quantity, item.sku, item.quantity),
                )
                row = await cursor.fetchone()
                if row is None:
                    raise ApiError(409, "insufficient_stock", f"cannot reserve {item.quantity} of {item.sku}")
                reserved.append({"sku": item.sku, "quantity": item.quantity, "unitPriceCents": row[0]})
            await conn.execute("SELECT pg_sleep(%s)", (state.config.reserveWorkMs / 1000,))
    except PoolBusy as exc:
        raise ApiError(503, "db_pool_timeout", str(exc)) from exc
    return {"reserved": reserved, "totalCents": sum(r["quantity"] * r["unitPriceCents"] for r in reserved)}
