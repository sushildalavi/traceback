"""Cross-validate and fit the signature ranker on RE2-OB train + validation cases (never test).

uv run python -m scripts.fitSignatureRanker
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from evaluations.adapters.labels import loadLabels
from evaluations.adapters.rcaeval import loadCase
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.ingestion.recorded import RecordedTelemetrySource
from tracebackEngine.investigation.signatureRanker import (
    DEFAULT_MODEL,
    fitSignatureRanker,
    signatureFeatures,
)

PREPARED = Path("evaluations/datasets/prepared/rcaeval-re2ob")
RAW = Path("evaluations/datasets/raw/rcaeval-re2ob")


async def main() -> None:
    manifest = json.loads((PREPARED / "manifest.json").read_text())
    labels = loadLabels(PREPARED)
    dev = sorted(manifest["splits"]["train"] + manifest["splits"]["validation"])
    features = {}
    for caseId in dev:
        snapshot, incident = loadCase(RAW / caseId, caseId)
        ws = await Workspace.load(RecordedTelemetrySource(snapshot), incident)
        features[caseId] = signatureFeatures(ws)
    pair = {c: (labels[c].rootCauseService, labels[c].faultType) for c in dev}
    ranks = []
    for held in sorted(set(pair.values())):
        ranker = fitSignatureRanker([(features[c], labels[c].rootCauseService) for c in dev if pair[c] != held])
        for c in (c for c in dev if pair[c] == held):
            order = [x.service for x in ranker.rank(features[c])]
            gold = labels[c].rootCauseService
            ranks.append(order.index(gold) + 1 if gold in order else None)
    print(
        f"leave-one-pair-out on {len(ranks)} development cases: "
        f"top1 {sum(r == 1 for r in ranks) / len(ranks):.3f}, "
        f"top3 {sum(r is not None and r <= 3 for r in ranks) / len(ranks):.3f}, "
        f"MRR {sum(1 / r for r in ranks if r) / len(ranks):.3f}"
    )
    final = fitSignatureRanker([(features[c], labels[c].rootCauseService) for c in dev])
    final.save(DEFAULT_MODEL)
    print(f"saved {DEFAULT_MODEL} fitted on {final.trainedCases} cases")


if __name__ == "__main__":
    asyncio.run(main())
