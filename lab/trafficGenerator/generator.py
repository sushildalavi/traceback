"""Seeded open-loop order traffic against the gateway."""

from __future__ import annotations

import asyncio
import random
import time
from collections import Counter

import httpx
from pydantic import BaseModel


class TrafficStats(BaseModel):
    sent: int = 0
    byStatus: dict[str, int] = {}
    seed: int
    rps: float
    spikeMultiplier: float = 1.0
    startedAt: float = 0.0
    endedAt: float = 0.0


class TrafficGenerator:
    """Poisson arrivals at `rps` (times `multiplier` while spiking). Same seed, same request stream."""

    def __init__(self, baseUrl: str, *, rps: float, seed: int, invalidShare: float = 0.03, maxInFlight: int = 64):
        self.baseUrl = baseUrl.rstrip("/")
        self.rps = rps
        self.multiplier = 1.0
        self.seed = seed
        self.invalidShare = invalidShare
        self._rng = random.Random(seed)
        self._gate = asyncio.Semaphore(maxInFlight)
        self._counts: Counter[str] = Counter()
        self._sent = 0
        self._stop = asyncio.Event()
        self.started = 0.0
        self.ended = 0.0

    def stop(self) -> None:
        self._stop.set()

    def stats(self) -> TrafficStats:
        return TrafficStats(
            sent=self._sent,
            byStatus=dict(self._counts),
            seed=self.seed,
            rps=self.rps,
            spikeMultiplier=self.multiplier,
            startedAt=self.started,
            endedAt=self.ended,
        )

    def _nextRequest(self) -> tuple[str, str, dict | None]:
        rng = self._rng
        if rng.random() < 0.1:
            return "GET", "/catalog", None
        items = [
            {"sku": f"SKU-{rng.randint(1, 40):03d}", "quantity": rng.randint(1, 3)} for _ in range(rng.randint(1, 3))
        ]
        customer = f"cust-{rng.randint(1, 500):04d}"
        if rng.random() < self.invalidShare:
            items[0]["quantity"] = 0  # fails gateway validation
        return "POST", "/orders", {"customerId": customer, "items": items}

    async def _fire(self, client: httpx.AsyncClient, method: str, path: str, body: dict | None) -> None:
        try:
            async with self._gate:
                response = await client.request(method, f"{self.baseUrl}{path}", json=body, timeout=15.0)
            self._counts[str(response.status_code)] += 1
        except httpx.HTTPError as exc:
            self._counts[type(exc).__name__] += 1

    async def run(self, durationSeconds: float) -> TrafficStats:
        self.started = time.time()
        deadline = time.monotonic() + durationSeconds
        tasks: set[asyncio.Task] = set()
        async with httpx.AsyncClient(limits=httpx.Limits(max_connections=128)) as client:
            while time.monotonic() < deadline and not self._stop.is_set():
                method, path, body = self._nextRequest()
                task = asyncio.create_task(self._fire(client, method, path, body))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                self._sent += 1
                await asyncio.sleep(self._rng.expovariate(self.rps * self.multiplier))
            await asyncio.gather(*tasks, return_exceptions=True)
        self.ended = time.time()
        return self.stats()
