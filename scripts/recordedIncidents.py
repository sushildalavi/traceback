"""Export and import recorded incidents (replay mode).

  export: freeze a finished investigation (incident, telemetry snapshot, final state, event log) from the
          database into artifacts/recorded/<incidentId>/ so it can be shared and replayed.
  import: load such a bundle into a fresh database. The incident is marked origin="recorded" and its
          investigation keeps the events and state of the genuine original run; nothing is regenerated.

Usage:
  uv run python -m scripts.recordedIncidents export <investigationId> [--out evaluations/recorded]
  uv run python -m scripts.seedRecorded            # import every bundle under evaluations/recorded
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import update

from tracebackEngine.persistence import models as m
from tracebackEngine.persistence.database import createEngine, createSessionFactory
from tracebackEngine.persistence.repositories import IncidentRepository, InvestigationRepository
from tracebackEngine.persistence.telemetryResolver import snapshotPath
from tracebackEngine.schemas import IncidentRecord, InvestigationBudget, InvestigationState
from tracebackEngine.settings import Settings

BUNDLE_DIR = Path("evaluations/recorded")


async def exportBundle(investigationId: str, out: Path) -> Path:
    settings = Settings()
    engine = createEngine(settings.databaseUrl, poolSize=2)
    sessions = createSessionFactory(engine)
    invs, incidents = InvestigationRepository(sessions), IncidentRepository(sessions)
    try:
        inv = await invs.get(investigationId)
        if inv is None or inv.stage != "completed":
            raise SystemExit("only completed investigations can be recorded")
        incident = await incidents.get(inv.incidentId)
        assert incident is not None and incident.telemetryRef
        target = out / incident.incidentId
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy(snapshotPath(settings, incident.telemetryRef), target / "telemetry.json.gz")
        recorded = incident.model_copy(update={"origin": "recorded", "telemetryRef": "snapshot:recorded/telemetry"})
        (target / "incident.json").write_text(recorded.model_dump_json(indent=2))
        (target / "state.json").write_text(json.dumps(inv.state, indent=2))
        events = await invs.eventsAfter(investigationId, 0, limit=10_000)
        (target / "events.json").write_text(json.dumps([e.model_dump(mode="json") for e in events], indent=2))
        return target
    finally:
        await engine.dispose()


async def importBundles(directory: Path) -> int:
    settings = Settings()
    engine = createEngine(settings.databaseUrl, poolSize=2)
    sessions = createSessionFactory(engine)
    invs, incidents = InvestigationRepository(sessions), IncidentRepository(sessions)
    count = 0
    try:
        for bundle in sorted(p for p in directory.glob("*") if (p / "incident.json").is_file()):  # noqa: ASYNC240
            incident = IncidentRecord.model_validate_json((bundle / "incident.json").read_text())
            ref = f"recorded/{incident.incidentId}.json.gz"
            dest = snapshotPath(settings, ref)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(bundle / "telemetry.json.gz", dest)
            incident = incident.model_copy(update={"telemetryRef": f"snapshot:{ref}"})
            await incidents.upsert(incident)
            state = InvestigationState.model_validate_json((bundle / "state.json").read_text())
            if await invs.get(state.investigationId) is None:
                async with sessions.begin() as s:
                    s.add(
                        m.Investigation(
                            investigationId=state.investigationId,
                            incidentId=incident.incidentId,
                            budget=InvestigationBudget().model_dump(),
                        )
                    )
            await invs.saveState(state)
            async with sessions.begin() as s:
                for e in json.loads((bundle / "events.json").read_text()):
                    await s.merge(
                        m.InvestigationEvent(
                            investigationId=state.investigationId,
                            sequence=e["sequence"],
                            kind=e["kind"],
                            summary=e["summary"],
                            data=e["data"],
                            timestamp=datetime.fromisoformat(e["timestamp"]),
                        )
                    )
                await s.execute(
                    update(m.Investigation)
                    .where(m.Investigation.investigationId == state.investigationId)
                    .values(
                        eventSeq=max(
                            (e["sequence"] for e in json.loads((bundle / "events.json").read_text())), default=0
                        )
                    )
                )
            await incidents.setStatus(incident.incidentId, state.diagnosis.outcome if state.diagnosis else "open")
            count += 1
    finally:
        await engine.dispose()
    return count


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("export")
    ex.add_argument("investigationId")
    ex.add_argument("--out", type=Path, default=BUNDLE_DIR)
    args = parser.parse_args()
    if args.cmd == "export":
        print(asyncio.run(exportBundle(args.investigationId, args.out)))


if __name__ == "__main__":
    main()
