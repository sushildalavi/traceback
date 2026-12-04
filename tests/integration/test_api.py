import asyncio

import httpx
import pytest
import pytest_asyncio

from apps.api.main import createApp
from tests.integration.test_persistence import evidence, incident
from tracebackEngine.persistence.adapters import PgEventSink
from tracebackEngine.persistence.repositories import IncidentRepository, InvestigationRepository
from tracebackEngine.schemas import InvestigationBudget, InvestigationStage, InvestigationState
from tracebackEngine.settings import Settings

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def client(sessions, databaseUrl):
    app = createApp(Settings(databaseUrl=databaseUrl))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def startInvestigation(sessions):
    await IncidentRepository(sessions).upsert(incident())
    repo = InvestigationRepository(sessions)
    invId, _ = await repo.start("inc_1", InvestigationBudget())
    return repo, invId


async def test_health_and_ready(client):
    root = await client.get("/")
    assert root.status_code == 200 and root.json()["api"] == "/api/v1"
    assert (await client.get("/health")).json() == {"status": "ok"}
    assert (await client.get("/ready")).json()["database"] is True


async def test_incident_listing_filters_and_pagination(client, sessions):
    repo = IncidentRepository(sessions)
    for i in range(5):
        await repo.upsert(incident(f"inc_{i}"))
    body = (await client.get("/api/v1/incidents?limit=2&offset=1")).json()
    assert body["total"] == 5 and len(body["items"]) == 2
    assert (await client.get("/api/v1/incidents?status=diagnosed")).json()["total"] == 0
    assert (await client.get("/api/v1/incidents?severity=bogus")).status_code == 422


async def test_unknown_incident_uses_error_envelope(client):
    r = await client.get("/api/v1/incidents/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "notFound"


async def test_start_is_idempotent_and_cancel_flow(client, sessions):
    await IncidentRepository(sessions).upsert(incident())
    first = await client.post("/api/v1/incidents/inc_1/investigations", json={})
    second = await client.post("/api/v1/incidents/inc_1/investigations", json={"maxToolCalls": 5})
    assert first.status_code == 202 and first.json()["created"] is True
    assert second.json() == {"investigationId": first.json()["investigationId"], "created": False}
    invId = first.json()["investigationId"]
    assert (await client.post(f"/api/v1/investigations/{invId}/cancel")).status_code == 202
    assert (await client.post(f"/api/v1/investigations/{invId}/cancel")).status_code == 409
    assert (await client.get(f"/api/v1/investigations/{invId}")).json()["stage"] == "queued"


async def test_budget_overrides_are_validated(client, sessions):
    await IncidentRepository(sessions).upsert(incident())
    r = await client.post("/api/v1/incidents/inc_1/investigations", json={"maxToolCalls": 10_000})
    assert r.status_code == 422


async def test_sse_resumes_after_last_event_id(client, sessions):
    repo, invId = await startInvestigation(sessions)
    sink = PgEventSink(repo, invId)
    for i in range(4):
        await sink.emit("stage", f"step {i}")
    # ASGITransport buffers whole responses, so the stream must terminate: finish the investigation.
    await repo.saveState(
        InvestigationState(investigationId=invId, incidentId="inc_1", stage=InvestigationStage.completed)
    )

    async def eventIds(headers):
        r = await client.get(f"/api/v1/investigations/{invId}/events", headers=headers)
        return [int(line[4:]) for line in r.text.splitlines() if line.startswith("id: ")]

    assert await eventIds({}) == [1, 2, 3, 4]
    assert await eventIds({"Last-Event-ID": "2"}) == [3, 4]
    assert await eventIds({"Last-Event-ID": "4"}) == []


async def test_sse_delivers_live_events_and_ends_on_terminal_stage(client, sessions):
    repo, invId = await startInvestigation(sessions)

    async def produce():
        await asyncio.sleep(0.3)
        await PgEventSink(repo, invId).emit("action", "ran getServiceMetrics")
        await repo.saveState(
            InvestigationState(investigationId=invId, incidentId="inc_1", stage=InvestigationStage.completed)
        )

    producer = asyncio.create_task(produce())
    r = await client.get(f"/api/v1/investigations/{invId}/events")
    kinds = [line[7:] for line in r.text.splitlines() if line.startswith("event: ")]
    await producer
    assert kinds == ["action", "end"]


async def test_evidence_endpoints(client, sessions):
    repo, invId = await startInvestigation(sessions)
    ev = evidence()
    await repo.saveState(InvestigationState(investigationId=invId, incidentId="inc_1", evidence={ev.evidenceId: ev}))
    page = (await client.get("/api/v1/incidents/inc_1/evidence?service=checkout")).json()
    assert page["total"] == 1
    assert (await client.get(f"/api/v1/evidence/{ev.evidenceId}")).json()["observation"] == "p95 latency 2.1s"
    assert (await client.get("/api/v1/evidence/ev_missing")).status_code == 404


async def test_security_headers_and_cors(client):
    r = await client.get("/health", headers={"Origin": "http://localhost:5173"})
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
