"""Investigation worker: claims jobs from PostgreSQL and runs the engine.

Safe to run several copies. A crashed worker's lease expires and the job is reclaimed; the engine
then resumes from the last checkpoint instead of starting over.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket

from tracebackEngine.inference.factory import buildProvider
from tracebackEngine.investigation.config import EngineConfig
from tracebackEngine.investigation.runner import investigate
from tracebackEngine.persistence.adapters import PgCheckpointStore, PgEventSink
from tracebackEngine.persistence.database import createEngine, createSessionFactory
from tracebackEngine.persistence.repositories import IncidentRepository, InvestigationRepository, JobQueue
from tracebackEngine.persistence.telemetryResolver import openTelemetrySource
from tracebackEngine.schemas import InvestigationBudget, InvestigationStage
from tracebackEngine.settings import InferenceSettings, Settings

log = logging.getLogger("traceback.worker")
POLL_SECONDS = 1.0
RETRY_BACKOFF_SECONDS = 15.0
SHUTDOWN_GRACE_SECONDS = 45.0


class Worker:
    def __init__(self, settings: Settings, inference: InferenceSettings):
        self.settings = settings
        self.inference = inference
        self.workerId = f"{socket.gethostname()}-{os.getpid()}"
        self.stopping = asyncio.Event()

    async def run(self) -> None:
        engine = createEngine(self.settings.databaseUrl, poolSize=5)
        sessions = createSessionFactory(engine)
        self.incidents = IncidentRepository(sessions)
        self.investigations = InvestigationRepository(sessions)
        self.jobs = JobQueue(sessions, self.settings.jobLeaseSeconds)
        slots = asyncio.Semaphore(self.settings.maxConcurrentInvestigations)
        running: set[asyncio.Task] = set()
        log.info("worker %s started", self.workerId)
        try:
            while not self.stopping.is_set():
                await slots.acquire()
                if self.stopping.is_set():
                    slots.release()
                    break
                investigationId = await self.jobs.claim(self.workerId)
                if investigationId is None:
                    slots.release()
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self.stopping.wait(), POLL_SECONDS)
                    continue
                task = asyncio.create_task(self._process(investigationId))
                running.add(task)

                def onDone(t: asyncio.Task, running: set = running, slots: asyncio.Semaphore = slots) -> None:
                    running.discard(t)
                    slots.release()

                task.add_done_callback(onDone)
            # Graceful shutdown: give in-flight investigations a grace period, then cancel them. A
            # cancelled task releases its job; the next worker resumes from the last checkpoint.
            if running:
                _, pending = await asyncio.wait(running, timeout=SHUTDOWN_GRACE_SECONDS)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
        finally:
            await engine.dispose()

    async def _heartbeat(self, investigationId: str) -> None:
        interval = max(1.0, self.settings.jobLeaseSeconds / 3)
        while True:
            await asyncio.sleep(interval)
            if not await self.jobs.renew(investigationId, self.workerId):
                log.warning("lost lease on %s", investigationId)
                return

    async def _process(self, investigationId: str) -> None:
        heartbeat = asyncio.create_task(self._heartbeat(investigationId))
        provider = None
        try:
            inv = await self.investigations.get(investigationId)
            if inv is None:
                await self.jobs.finish(investigationId, self.workerId, "failed", "investigation row missing")
                return
            incident = await self.incidents.get(inv.incidentId)
            if incident is None:
                await self.jobs.finish(investigationId, self.workerId, "failed", "incident row missing")
                return
            source = openTelemetrySource(self.settings, incident)
            provider = buildProvider(self.inference)
            sink = PgEventSink(self.investigations, investigationId)
            state = await investigate(
                investigationId,
                incident,
                source,
                provider,
                sink,
                PgCheckpointStore(self.investigations),
                InvestigationBudget.model_validate(inv.budget),
                EngineConfig(repoRoot=self.settings.sourceRepoRoot or None, ranker=self.settings.engineRanker),
            )
            if state.stage == InvestigationStage.cancelled:
                await self.jobs.finish(investigationId, self.workerId, "cancelled")
            else:
                await self.jobs.finish(
                    investigationId, self.workerId, "done" if state.stage == InvestigationStage.completed else "failed"
                )
        except asyncio.CancelledError:
            await asyncio.shield(self.jobs.release(investigationId, self.workerId, "worker shutdown", backoffSeconds=0))
            raise
        except Exception as exc:
            log.exception("investigation %s failed", investigationId)
            await self.jobs.release(
                investigationId, self.workerId, f"{type(exc).__name__}: {exc}"[:500], RETRY_BACKOFF_SECONDS
            )
        finally:
            heartbeat.cancel()
            if provider is not None:
                await provider.aclose()


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format='{"ts":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}',
    )
    worker = Worker(Settings(), InferenceSettings())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, worker.stopping.set)
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
