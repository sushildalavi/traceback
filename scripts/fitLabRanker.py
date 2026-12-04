"""Cross-validate a signature ranker fitted on the lab's own runs, and compare it with the other rankers.

uv run python -m scripts.fitLabRanker [--save]

Two kinds of held-out test are reported. Leaving out one run still lets the same fault scenario appear in training
through its repeats. Leaving out a whole scenario is the strict test: the ranker has never seen that kind of fault.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from evaluations.scorers import metrics as scoring
from tracebackEngine.investigation.signatureRanker import SignatureRanker, fitSignatureRanker

CAMPAIGN = Path("evaluations/results/lab-campaign.json")
LAB_MODEL = Path("tracebackEngine/investigation/models/labRanker.json")


def crossValidate(rows: list[dict], groupOf) -> list[int | None]:
    ranks: list[int | None] = []
    for held in sorted({groupOf(r) for r in rows}):
        ranker = fitSignatureRanker([(r["features"], r["gold"]) for r in rows if groupOf(r) != held])
        for row in (r for r in rows if groupOf(r) == held):
            order = [c.service for c in ranker.rank(row["features"])]
            ranks.append(scoring.rankOf(order, row["gold"]))
    return ranks


def report(name: str, ranks: list[int | None]) -> None:
    print(
        f"{name:34s} top1 {scoring.mean(scoring.topK(ranks, 1)):.3f}  "
        f"top3 {scoring.mean(scoring.topK(ranks, 3)):.3f}  MRR {scoring.mean(scoring.reciprocalRanks(ranks)):.3f}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--save", action="store_true", help=f"fit on every run and write {LAB_MODEL}")
    args = parser.parse_args()
    rows = [r for r in json.loads(CAMPAIGN.read_text())["rows"] if r.get("features") and r["gold"] in r["features"]]
    print(f"{len(rows)} lab runs, {len({r['scenarioId'] for r in rows})} scenarios")
    for method in ("heuristic", "signature"):
        report(f"{method} (no fitting on lab)", [r["ranks"].get(method) for r in rows])
    report("fitted on lab, leave one run out", crossValidate(rows, lambda r: id(r)))
    report("fitted on lab, leave one scenario out", crossValidate(rows, lambda r: r["scenarioId"]))
    if args.save:
        ranker: SignatureRanker = fitSignatureRanker([(r["features"], r["gold"]) for r in rows])
        ranker.save(LAB_MODEL)
        print(f"saved {LAB_MODEL} fitted on {ranker.trainedCases} runs")


if __name__ == "__main__":
    main()
