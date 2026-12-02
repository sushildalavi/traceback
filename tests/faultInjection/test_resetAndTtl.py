from __future__ import annotations

import asyncio

import httpx
import pytest

pytestmark = pytest.mark.faultInjection

GATEWAY, PAYMENT, CONTROL = "http://127.0.0.1:8080", "http://127.0.0.1:8083", "http://127.0.0.1:8090"
ORDER = {"customerId": "cust-0001", "items": [{"sku": "SKU-001", "quantity": 1}]}


async def orderStatuses(client: httpx.AsyncClient, count: int = 12) -> set[int]:
    return {(await client.post(f"{GATEWAY}/orders", json=ORDER)).status_code for _ in range(count)}


async def test_faultExpiresOnItsOwnWithoutController(controlUrl):
    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(f"{CONTROL}/reset")
        await client.put(f"{PAYMENT}/internal/faults", json={"faults": {"unavailable": True}, "ttlSeconds": 4})
        assert await orderStatuses(client, 5) == {502}
        await asyncio.sleep(6)
        state = (await client.get(f"{PAYMENT}/internal/state")).json()
        assert state["faultsActive"] == []
        assert await orderStatuses(client) <= {201, 402}


async def test_resetRestoresBaselineMidFault(controlUrl):
    async with httpx.AsyncClient(timeout=15) as client:
        await client.put(f"{PAYMENT}/internal/faults", json={"faults": {"unavailable": True}, "ttlSeconds": 300})
        await client.put(
            "http://127.0.0.1:8081/internal/config",
            json={"values": {"paymentUrl": "http://payment:8084"}, "ttlSeconds": 300},
        )
        assert await orderStatuses(client, 4) == {502}
        reset = await client.post(f"{CONTROL}/reset")
        assert reset.status_code == 200
        for port in (8080, 8081, 8082, 8083):
            state = (await client.get(f"http://127.0.0.1:{port}/internal/state")).json()
            assert state == {"faultsActive": [], "configDiffersFromBaseline": False}
        assert await orderStatuses(client) <= {201, 402}
        config = (await client.get("http://127.0.0.1:8081/config")).json()
        assert config["paymentUrl"] == "http://payment:8083"
