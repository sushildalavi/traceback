"""Public entry point: validates orders and forwards them to checkout."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI

from lab.common.instrumentation import ApiError, callPeer, instrumentApp, setupTelemetry
from lab.common.models import OrderRequest
from lab.common.runtime import RuntimeState, ServiceConfig, internalRouter
from lab.common.structuredLog import logEvent


class GatewayConfig(ServiceConfig):
    checkoutUrl: str = os.environ.get("CHECKOUT_URL", "http://checkout:8081")
    checkoutTimeoutSeconds: float = 6.0


state = RuntimeState(GatewayConfig())
setupTelemetry("gateway", state)
client = httpx.AsyncClient()


@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio

    reaper = asyncio.create_task(state.reaperLoop())
    yield
    reaper.cancel()
    await client.aclose()


app = FastAPI(title="gateway", lifespan=lifespan)
instrumentApp(app, "gateway")
app.include_router(internalRouter(state))


@app.get("/config")
async def config() -> dict[str, Any]:
    return state.config.model_dump()


async def forward(method: str, path: str, body: Any = None) -> httpx.Response:
    cfg = state.config
    response = await callPeer(
        client, "checkout", method, f"{cfg.checkoutUrl}{path}", timeoutSeconds=cfg.checkoutTimeoutSeconds, json=body
    )
    if response.status_code >= 400:
        try:
            upstream = response.json().get("error", {})
        except ValueError:
            upstream = {}
        code = upstream.get("code", "checkout_error")
        if response.status_code >= 500:
            raise ApiError(502, "checkout_failed", f"checkout failed: {code}")
        raise ApiError(response.status_code, code, upstream.get("message", "request rejected"))
    return response


@app.post("/orders", status_code=201)
async def createOrder(order: OrderRequest) -> dict[str, Any]:
    response = await forward("POST", "/checkout", order.model_dump())
    result = response.json()
    logEvent(logging.INFO, "order accepted", orderId=result.get("orderId"))
    return result


@app.get("/catalog")
async def catalog() -> Any:
    return (await forward("GET", "/checkout/catalog")).json()
