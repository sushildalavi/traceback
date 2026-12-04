"""Score the rankers that need no language model on cases they were not fitted on.

    uv run python -m evaluations.experiments.rankers --suite RE2-OB --split test
    uv run python -m evaluations.experiments.rankers --suite RE2-SS --split all
    uv run python -m evaluations.experiments.rankers --suite RE2-SS --split all --placebo

Each case is saved as it finishes, and a rerun skips saved cases. A second worker can share the job by
adding `--reverse`; each worker re-reads the saved cases before starting the next one. Delete the `.partial.jsonl` file after
changing any ranker code. `--placebo` is a leak check: the assumed incident covers only the healthy
period before the fault, so a ranker with no access to the answer should score near chance.

`maxShift` is an untrained control: the largest median/IQR deviation of any metric of a service. It
follows the idea behind BARO's scorer but is not BARO's implementation, so do not report it as BARO.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

import numpy as np

from evaluations.adapters.labels import loadLabels
from evaluations.adapters.rcaeval import loadCase
from evaluations.baselines.statistical import statisticalGraph, statisticalOnly
from evaluations.scorers import metrics as scoring
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.ingestion.recorded import RecordedTelemetrySource
from tracebackEngine.investigation.signatureRanker import DEFAULT_MODEL, SignatureRanker, signatureFeatures
from tracebackEngine.schemas import TimeWindow

PLACEBO_SECONDS = 300.0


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


def baro(ws: Workspace) -> list[str]:
    """BARO's scoring step (Pham et al., FSE 2024) as in the RCAEval reference code: for every metric, scale the
    fault-time values by the median and interquartile range of the healthy period, take the largest positive
    deviation, and rank services by their highest-scoring metric. Constant metrics are dropped. This
    reimplements the scoring on the same metric windows the other rankers see; it does not call their package."""
    scores: dict[str, float] = {}
    inject = ws.baselineWindow.endEpoch
    for (service, _), series in ws.series.items():
        times, values = np.asarray(series.timestamps), np.asarray(series.values)
        before, after = values[times < inject], values[times >= inject]
        if before.size < 5 or after.size < 1:
            continue
        if not (before != before[0]).any() or not (after != after[0]).any():
            continue
        q1, median, q3 = np.percentile(before, [25, 50, 75])
        spread = q3 - q1 or 1.0
        scores[service] = max(float(np.max(after - median) / spread), scores.get(service, -np.inf))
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
    parser.add_argument("--placebo", action="store_true", help="rank a window that ends before the fault starts")
    parser.add_argument(
        "--metricsOnly",
        action="store_true",
        help="load metrics only and score the two metric rankers; much faster, same scores for them",
    )
    parser.add_argument("--reverse", action="store_true", help="work through the cases from the end")
    args = parser.parse_args()
    slug = "rcaeval-" + args.suite.lower().replace("-", "")
    prepared = Path("evaluations/datasets/prepared") / slug
    manifest = json.loads((prepared / "manifest.json").read_text())
    labels = loadLabels(prepared)
    caseIds = sorted(c for name, ids in manifest["splits"].items() if args.split in ("all", name) for c in ids)
    ranker = SignatureRanker.load(DEFAULT_MODEL)
    suffix = f"-offset{args.startOffsetSeconds:+.0f}s" if args.startOffsetSeconds else ""
    suffix += "-placebo" if args.placebo else ""
    suffix += "-metrics" if args.metricsOnly else ""
    out = Path("evaluations/results") / f"rankers-{slug}-{args.split}{suffix}.json"
    partial = out.with_suffix(".partial.jsonl")

    def readSaved() -> dict[str, dict[str, int | None]]:
        if not partial.exists():
            return {}
        rows = (json.loads(line) for line in partial.read_text().splitlines() if line.strip())
        return {row["caseId"]: row["ranks"] for row in rows}

    saved = readSaved()
    order = reversed(caseIds) if args.reverse else caseIds
    for caseId in order:
        saved.update(readSaved())
        if caseId in saved:
            continue
        snapshot, incident = loadCase(
            Path("evaluations/datasets/raw") / slug / caseId, caseId, metricsOnly=args.metricsOnly
        )
        if args.startOffsetSeconds:
            window = incident.window
            shifted = TimeWindow.fromEpoch(window.startEpoch + args.startOffsetSeconds, window.endEpoch)
            incident = incident.model_copy(update={"window": shifted})
        if args.placebo:
            injected = incident.window.startEpoch
            healthy = TimeWindow.fromEpoch(injected - PLACEBO_SECONDS, injected)
            incident = incident.model_copy(update={"window": healthy})
        ws = await Workspace.load(RecordedTelemetrySource(snapshot), incident)
        orders = {
            "maxShift": maxShift(ws),
            "baro": baro(ws),
            "signatureRanking": [c.service for c in ranker.rank(signatureFeatures(ws))],
        }
        if not args.metricsOnly:  # these two also read traces and logs
            orders["statisticalAnomalyRanking"] = statisticalOnly(caseId, ws).ranking
            orders["statisticalGraphRanking"] = statisticalGraph(caseId, ws).ranking
        gold = labels[caseId].rootCauseService
        saved[caseId] = {method: scoring.rankOf(order, gold) for method, order in orders.items()}
        with partial.open("a") as handle:
            handle.write(json.dumps({"caseId": caseId, "ranks": saved[caseId]}) + "\n")
        print(f"{len(saved)}/{len(caseIds)}", flush=True)
    saved.update(readSaved())
    missing = [c for c in caseIds if c not in saved]
    if missing:  # the other worker is still busy with these; it will write the result
        print(f"{len(missing)} cases are still being scored by another worker; no result written")
        return
    ranks = {method: [saved[c][method] for c in caseIds] for method in saved[caseIds[0]]}
    results: dict[str, dict[str, Any]] = {}
    for method, found in ranks.items():
        values = {"top1": scoring.topK(found, 1), "top3": scoring.topK(found, 3), "mrr": scoring.reciprocalRanks(found)}
        results[method] = {k: scoring.mean(v) for k, v in values.items()}
        results[method]["ci95"] = {k: scoring.bootstrapInterval(v) for k, v in values.items()}
    out.write_text(
        json.dumps(
            {
                "suite": args.suite,
                "split": args.split,
                "cases": len(caseIds),
                "startOffsetSeconds": args.startOffsetSeconds,
                "placebo": args.placebo,
                "metricsOnly": args.metricsOnly,
                "revision": manifest["revision"],
                "results": results,
            },
            indent=2,
        )
    )
    partial.unlink(missing_ok=True)
    for method, r in results.items():
        print(f"{method:28} top1 {r['top1']:.3f} top3 {r['top3']:.3f} mrr {r['mrr']:.3f}")


if __name__ == "__main__":
    asyncio.run(main())
