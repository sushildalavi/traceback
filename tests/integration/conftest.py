import os
import subprocess
import sys

import pytest
import pytest_asyncio
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from tracebackEngine.persistence.database import createEngine, createSessionFactory
from tracebackEngine.settings import Settings

pytestmark = pytest.mark.integration


@pytest.fixture(scope="session")
def databaseUrl() -> str:
    # Tests TRUNCATE tables, so they must never share the application's database.
    default = Settings().databaseUrl.rsplit("/", 1)[0] + "/traceback_test"
    return os.environ.get("TRACEBACK_TEST_DATABASE_URL", default)


def _createIfMissing(databaseUrl: str) -> None:
    url = make_url(databaseUrl)
    engine = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            found = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": url.database})
            if found.scalar() is None:
                conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    finally:
        engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def migrated(databaseUrl):
    _createIfMissing(databaseUrl)
    env = {**os.environ, "TRACEBACK_DATABASE_URL": databaseUrl}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True, env=env)


@pytest_asyncio.fixture
async def sessions(databaseUrl):
    engine = createEngine(databaseUrl, poolSize=5)
    factory = createSessionFactory(engine)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE incidents, investigations, investigation_events, diagnostic_actions, evidence, hypotheses,"
                " hypothesis_updates, diagnoses, investigation_jobs, service_topology_snapshots, feedback,"
                " evaluation_runs, evaluation_results CASCADE"
            )
        )
    yield factory
    await engine.dispose()
