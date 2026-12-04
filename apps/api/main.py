from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from apps.api.deps import Services
from apps.api.errors import installErrorHandlers
from apps.api.routers import analysis, incidents, investigations, lab, results
from apps.api.security import RateLimitMiddleware, SecurityHeadersMiddleware
from tracebackEngine.persistence.database import createEngine, createSessionFactory
from tracebackEngine.persistence.repositories import IncidentRepository, InvestigationRepository, JobQueue
from tracebackEngine.settings import Settings


def createApp(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = createEngine(settings.databaseUrl)
        sessions = createSessionFactory(engine)
        app.state.engine = engine
        app.state.services = Services(
            settings=settings,
            incidents=IncidentRepository(sessions),
            investigations=InvestigationRepository(sessions),
            jobs=JobQueue(sessions, settings.jobLeaseSeconds),
        )
        yield
        await engine.dispose()

    app = FastAPI(title="Traceback API", version="0.1.0", lifespan=lifespan)
    app.state.log = logging.getLogger("traceback.api")
    installErrorHandlers(app)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.corsOrigins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Last-Event-ID"],
    )

    @app.get("/health", tags=["ops"])
    async def health():
        return {"status": "ok"}

    @app.get("/", tags=["ops"])
    async def root():
        """Human- and script-friendly landing response for the API host port."""
        return {
            "service": "traceback-api",
            "status": "ok",
            "dashboard": "http://localhost:3000",
            "health": "/health",
            "readiness": "/ready",
            "docs": "/docs",
            "api": "/api/v1",
        }

    @app.get("/ready", tags=["ops"])
    async def ready():
        try:
            async with app.state.engine.connect() as conn:
                await conn.execute(text("select 1"))
        except Exception:
            from fastapi.responses import JSONResponse

            return JSONResponse({"status": "unavailable", "database": False}, status_code=503)
        return {"status": "ready", "database": True}

    app.include_router(incidents.router)
    app.include_router(investigations.router)
    app.include_router(analysis.router)
    app.include_router(lab.router)
    app.include_router(results.router)
    return app


app = createApp()
