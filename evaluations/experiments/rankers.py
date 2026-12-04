"""Score the rankers that need no language model on cases they were not fitted on.

    uv run python -m evaluations.experiments.rankers --suite RE2-OB --split test
    uv run python -m evaluations.experiments.rankers --suite RE2-SS --split all

`maxShift` is an untrained control: the largest median/IQR deviation of any metric of a service. It
follows the idea behind BARO's scorer but is not BARO's implementation, so do not report it as BARO.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import numpy as np

from evaluations.adapters.labels import loadLabels
from evaluations.adapters.rcaeval import loadCase
from evaluations.baselines.statistical import statisticalGraph, statisticalOnly
from evaluations.scorers import metrics as scoring
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.ingestion.recorded import RecordedTelemetrySource
from tracebackEngine.investigation.signatureRanker import DEFAULT_MODEL, SignatureRanker, signatureFeatures
from tracebackEngine.schemas import TimeWindow


def maxShift(ws: Workspace) -> list[str]:
    scores: dict[str, float] = {}
    for service, metric in ws.series:
        before = ws.windowValues(service, metric, ws.baselineWindow)
        after = ws.windowValues(service, metric, ws.incidentWindow)
        if before.size < 5 or after.size < 5:
            continue
        q1, median, q3 = np.percentile(before, [25, 50, 75])
        score = float(np.max(np.abs(after - median)) / max(q3 - q1, 0.01 * abs(median), 1e-9))
        scores[service] = max(score, scores.get(service, 0.0))
    return sorted(scores, key=lambda s: (-scores[s], s))


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", required=True)
    parser.add_argument("--split", choices=["test", "all"], default="all")
    parser.add_argument(
        "--startOffsetSeconds",
        type=float,
        default=0.0,
        help="move the assumed incident start away from the true injection time (positive = detected late)",
    )
    args = parser.parse_args()
    slug = "rcaeval-" + args.suite.lower().replace("-", "")
    prepared = Path("evaluations/datasets/prepared") / slug
    manifest = json.loads((prepared / "manifest.json").read_text())
    labels = loadLabels(prepared)
    caseIds = sorted(c for name, ids in manifest["splits"].items() if args.split in ("all", name) for c in ids)
    ranker = SignatureRanker.load(DEFAULT_MODEL)
    ranks: dict[str, list[int | None]] = {}
    for position, caseId in enumerate(caseIds, 1):
        snapshot, incident = loadCase(Path("evaluations/datasets/raw") / slug / caseId, caseId)
        if args.startOffsetSeconds:
            window = incident.window
            shifted = TimeWindow.fromEpoch(window.startEpoch + args.startOffsetSeconds, window.endEpoch)
            incident = incident.model_copy(update={"window": shifted})
        ws = await Workspace.load(RecordedTelemetrySource(snapshot), incident)
        orders = {
            "statisticalAnomalyRanking": statisticalOnly(caseId, ws).ranking,
            "statisticalGraphRanking": statisticalGraph(caseId, ws).ranking,
            "maxShift": maxShift(ws),
            "signatureRanking": [c.service for c in ranker.rank(signatureFeatures(ws))],
        }
        for method, order in orders.items():
            ranks.setdefault(method, []).append(scoring.rankOf(order, labels[caseId].rootCauseService))
        print(f"{position}/{len(caseIds)}", flush=True)
    results = {}
    for method, found in ranks.items():
        values = {"top1": scoring.topK(found, 1), "top3": scoring.topK(found, 3), "mrr": scoring.reciprocalRanks(found)}
        results[method] = {k: scoring.mean(v) for k, v in values.items()}
        results[method]["ci95"] = {k: scoring.bootstrapInterval(v) for k, v in values.items()}
    suffix = f"-offset{args.startOffsetSeconds:+.0f}s" if args.startOffsetSeconds else ""
    out = Path("evaluations/results") / f"rankers-{slug}-{args.split}{suffix}.json"
    out.write_text(
        json.dumps(
            {
                "suite": args.suite,
                "split": args.split,
                "cases": len(caseIds),
                "startOffsetSeconds": args.startOffsetSeconds,
                "revision": manifest["revision"],
                "results": results,
            },
            indent=2,
        )
    )
    for method, r in results.items():
        print(f"{method:28} top1 {r['top1']:.3f} top3 {r['top3']:.3f} mrr {r['mrr']:.3f}")


if __name__ == "__main__":
    asyncio.run(main())
