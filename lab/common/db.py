"""Tiny PostgreSQL pool with traced acquire/query spans and pool gauges.

The pool is intentionally small so that exhaustion is reproducible on a laptop.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from opentelemetry import trace
from prometheus_client.core import GaugeMetricFamily
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool, PoolTimeout

tracer = trace.get_tracer("lab.db")


class PoolBusy(Exception):
    """No connection became available within the pool timeout."""


class Database:
    def __init__(self, dsn: str, maxSize: int, timeoutSeconds: float):
        self.maxSize = maxSize
        self.timeoutSeconds = timeoutSeconds
        self._pool = AsyncConnectionPool(dsn, min_size=1, max_size=maxSize, timeout=timeoutSeconds, open=False)
        self._held: list[AsyncConnection] = []

    async def open(self) -> None:
        await self._pool.open(wait=True, timeout=60)

    async def close(self) -> None:
        await self.releaseHeld()
        await self._pool.close()

    def setTimeout(self, seconds: float) -> None:
        self._pool.timeout = seconds
        self.timeoutSeconds = seconds

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[AsyncConnection]:
        attributes = {"db.system": "postgresql", "db.name": "lab", "peer.service": "postgres"}
        with tracer.start_as_current_span("db.transaction", kind=trace.SpanKind.CLIENT, attributes=attributes):
            try:
                async with self._pool.connection() as conn:
                    yield conn
            except PoolTimeout as exc:
                raise PoolBusy("timed out waiting for a database connection") from exc

    async def holdConnections(self, count: int) -> None:
        """Take `count` connections out of circulation (bounded by the pool size)."""
        await self.releaseHeld()
        for _ in range(min(count, self.maxSize)):
            self._held.append(await self._pool.getconn(timeout=self.timeoutSeconds))

    async def releaseHeld(self) -> None:
        held, self._held = self._held, []
        await asyncio.gather(*(self._pool.putconn(c) for c in held))

    def collect(self):
        stats = self._pool.get_stats()
        size = stats.get("pool_size", 0)
        available = stats.get("pool_available", 0)
        for name, doc, value in (
            ("db_pool_size", "Configured maximum pool size", float(self.maxSize)),
            ("db_pool_in_use", "Connections checked out", float(size - available)),
            ("db_pool_waiting", "Requests waiting for a connection", float(stats.get("requests_waiting", 0))),
        ):
            gauge = GaugeMetricFamily(name, doc)
            gauge.add_metric([], value)
            yield gauge
