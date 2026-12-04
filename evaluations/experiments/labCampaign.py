"""Run the lab's fault scenarios against the live stack and score each ranker on what the lab really produces.

Each run injects one fault, detects incidents while the fault is active (as an alert would), then ranks the
services with the heuristic and with the signature ranker and compares both with the lab's ground truth.

    python -m evaluations.experiments.labCampaign --reps 2
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from evaluations.scorers import metrics as scoring
from tracebackEngine.anomalies.detection import detectIncidents
from tracebackEngine.diagnosticTools import Workspace
from tracebackEngine.investigation.config import EngineConfig
from tracebackEngine.investigation.ranker import rankCandidates
from tracebackEngine.investigation.signatureRanker import DEFAULT_MODEL, SignatureRanker, signatureFeatures
from tracebackEngine.persistence.telemetryResolver import openLiveSource
from tracebackEngine.schemas import IncidentRecord, TimeWindow
from tracebackEngine.settings import Settings

LAB = "http://localhost:8090"
TIMINGS = {"baselineSeconds": 60.0, "faultSeconds": 90.0, "recoverySeconds": 30.0, "rps": 8.0}
SCENARIOS = [
    "dbPoolExhaustion",
    "downstreamLatency",
    "applicationException",
    "dependencyUnavailability",
    "memoryPressure",
    "invalidConfiguration",
]
OUT = Path("evaluations/results/lab-campaign.json")


async def waitFor(client: httpx.AsyncClient, phases: set[str]) -> dict[str, Any]:
    while True:
        status = (await client.get(f"{LAB}/runs/current")).json()
        if status["phase"] in phases or status["phase"] in ("failed", "cancelled"):
            return status
        await asyncio.sleep(2)


async def oneRun(client: httpx.AsyncClient, scenarioId: str, settings: Settings) -> dict[str, Any]:
    started = await client.post(f"{LAB}/runs", json={"scenarioId": scenarioId, **TIMINGS})
    started.raise_for_status()
    await waitFor(client, {"fault"})
    await asyncio.sleep(70)  # the fault is active and has had time to show up
    end = datetime.now(UTC)
    source = openLiveSource(settings)
    try:
        window = TimeWindow(start=end - timedelta(minutes=5), end=end)
        incidents: list[IncidentRecord] = await detectIncidents(source, window)
        ranked: dict[str, list[str]] = {}
        features: dict[str, list[float]] = {}
        if incidents:
            ws = await Workspace.load(source, incidents[0])
            features = signatureFeatures(ws)
            ranked["heuristic"] = [c.service for c in rankCandidates(ws, EngineConfig().weights, True)]
            ranked["signature"] = [c.service for c in SignatureRanker.load(DEFAULT_MODEL).rank(signatureFeatures(ws))]
    finally:
        await source.aclose()
    status = await waitFor(client, {"done"})
    truth = json.loads((Path("artifacts/groundTruth") / Path(status["groundTruthPath"]).name).read_text())  # noqa: ASYNC240
    primary = next(c for c in truth["rootCauses"] if c.get("role") == "primary")
    return {
        "scenarioId": scenarioId,
        "gold": primary["service"],
        "incidents": len(incidents),
        "ranks": {m: scoring.rankOf(order, primary["service"]) for m, order in ranked.items()},
        "orders": ranked,
        "features": features,
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reps", type=int, default=1)
    args = parser.parse_args()
    settings = Settings()
    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_keepalive_connections=0)) as client:
        for rep in range(args.reps):
            for scenarioId in SCENARIOS:
                started = time.time()
                row = await oneRun(client, scenarioId, settings)
                row["rep"] = rep
                rows.append(row)
                print(row["scenarioId"], row["gold"], row["ranks"], f"{time.time() - started:.0f}s", flush=True)
                OUT.write_text(json.dumps({"rows": rows}, indent=2) + "\n")  # noqa: ASYNC240
    summary = {}
    for method in ("heuristic", "signature"):
        found = [r["ranks"].get(method) for r in rows]  # a missed incident counts as a miss
        summary[method] = {
            "top1": scoring.mean(scoring.topK(found, 1)),
            "top3": scoring.mean(scoring.topK(found, 3)),
        }
    OUT.write_text(  # noqa: ASYNC240
        json.dumps({"runs": len(rows), "summary": summary, "rows": rows}, indent=2) + "\n"
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
