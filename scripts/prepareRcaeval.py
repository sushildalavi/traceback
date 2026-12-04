"""Reproducible download of an RCAEval subset (https://huggingface.co/datasets/phamquiluan/RCAEval, MIT).

    uv run python scripts/prepareRcaeval.py --suite RE2-OB --seed 0

Case directory names in the dataset encode the label (service and fault), so every case is stored
under an anonymous id. The mapping back to the original name and the labels live only in
`labels.json`, which scorers read and the engine never does. `manifest.json` records the dataset
commit, per-file checksums (verified against the hub's LFS sha256 where it publishes one), the seeded
selection, a leakage-avoiding split and the machine used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pandas as pd

from evaluations.experiments.environment import hardwareInfo

REPO = "phamquiluan/RCAEval"
HUB = "https://huggingface.co"
FILES = ("inject_time.txt", "metrics.parquet", "logs.parquet", "traces.parquet")
SPLIT_FRACTIONS = {"train": 0.4, "validation": 0.2, "test": 0.4}


def anonymousId(originalCase: str, seed: int) -> str:
    return "case_" + hashlib.sha256(f"{seed}:{originalCase}".encode()).hexdigest()[:10]


def splitPairs(pairs: list[tuple[str, str]], seed: int) -> dict[str, list[tuple[str, str]]]:
    """Assign whole (service, fault) pairs to a split, stratified by fault type, so repetitions of one
    fault-service pair never appear on both sides of a split."""
    rng = random.Random(seed)
    byFault: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for pair in sorted(pairs):
        byFault[pair[1]].append(pair)
    out: dict[str, list[tuple[str, str]]] = {k: [] for k in SPLIT_FRACTIONS}
    for fault in sorted(byFault):
        group = byFault[fault]
        rng.shuffle(group)
        nTrain = round(SPLIT_FRACTIONS["train"] * len(group))
        nVal = round(SPLIT_FRACTIONS["validation"] * len(group))
        out["train"] += group[:nTrain]
        out["validation"] += group[nTrain : nTrain + nVal]
        out["test"] += group[nTrain + nVal :]
    return out


def sha256File(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(client: httpx.Client, url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with client.stream("GET", url, follow_redirects=True) as response:
        response.raise_for_status()
        with target.open("wb") as handle:
            for chunk in response.iter_bytes(1 << 20):
                handle.write(chunk)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", default="RE2-OB", help="dataset column value in cases.parquet, e.g. RE2-OB")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--pairs", type=int, default=None, help="limit to N seeded (service, fault) pairs")
    parser.add_argument("--revision", default=None, help="dataset commit sha (default: current main, recorded)")
    parser.add_argument("--out", type=Path, default=Path("evaluations/datasets"))
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()

    slug = "rcaeval-" + args.suite.lower().replace("-", "")
    rawDir, preparedDir = args.out / "raw" / slug, args.out / "prepared" / slug
    if rawDir.exists() and any(rawDir.iterdir()):
        raise SystemExit(
            f"{rawDir} is not empty; remove it or choose another suite (downloads go to a fresh directory)"
        )

    with httpx.Client(timeout=120) as client:
        info = client.get(f"{HUB}/api/datasets/{REPO}", params={"blobs": "true"}).raise_for_status().json()
        revision = args.revision or info["sha"]
        lfs = {s["rfilename"]: s.get("lfs", {}).get("sha256") for s in info["siblings"]}
        base = f"{HUB}/datasets/{REPO}/resolve/{revision}"
        indexPath = rawDir / "_index" / "cases.parquet"
        download(client, f"{base}/cases.parquet", indexPath)
        index = pd.read_parquet(indexPath)
        index = index[index["dataset"] == args.suite].sort_values("case")
        if index.empty:
            raise SystemExit(f"no cases for suite {args.suite}")

        pairs = sorted({(r.root_cause_service, r.fault) for r in index.itertuples()})
        if args.pairs is not None:
            pairs = sorted(random.Random(args.seed).sample(pairs, min(args.pairs, len(pairs))))
        selected = index[[(r.root_cause_service, r.fault) in set(pairs) for r in index.itertuples()]]
        splits = splitPairs(pairs, args.seed)
        splitOfPair = {pair: name for name, group in splits.items() for pair in group}

        jobs: list[tuple[str, str, str]] = []  # anonId, original case, file
        labels: dict[str, dict[str, object]] = {}
        anonSplits: dict[str, list[str]] = {k: [] for k in SPLIT_FRACTIONS}
        for row in selected.itertuples():
            anon = anonymousId(row.case, args.seed)
            present = [f for f in FILES if f"{row.case}/{f}" in lfs]
            jobs += [(anon, row.case, f) for f in present]
            labels[anon] = {
                "originalCase": row.case,
                "rootCauseService": row.root_cause_service,
                "faultType": row.fault,
                "faultDescription": row.fault_description,
                "repetition": int(row.repetition),
                "injectTime": int(row.inject_time),
            }
            anonSplits[splitOfPair[(row.root_cause_service, row.fault)]].append(anon)

        def fetch(job: tuple[str, str, str]) -> tuple[str, str, dict[str, Any]]:
            anon, original, name = job
            target = rawDir / anon / name
            with httpx.Client(timeout=300) as worker:
                download(worker, f"{base}/{original}/{name}", target)
            digest = sha256File(target)
            expected = lfs.get(f"{original}/{name}")
            if expected and digest != expected:
                raise RuntimeError(f"checksum mismatch for {original}/{name}")
            return anon, name, {"sha256": digest, "bytes": target.stat().st_size, "hubSha256Verified": bool(expected)}

        files: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        with ThreadPoolExecutor(args.workers) as pool:
            for anon, name, meta in pool.map(fetch, jobs):
                files[anon][name] = meta

    totalBytes = sum(int(m["bytes"]) for f in files.values() for m in f.values())
    manifest = {
        "dataset": REPO,
        "license": "MIT",
        "upstreamCode": "https://github.com/phamquiluan/RCAEval",
        "revision": revision,
        "suite": args.suite,
        "seed": args.seed,
        "selection": {
            "pairsAvailable": len({(r.root_cause_service, r.fault) for r in index.itertuples()}),
            "pairsSelected": len(pairs),
            "casesAvailable": int(len(index)),
            "casesSelected": len(selected),
            "limitedByPairsFlag": args.pairs is not None,
        },
        "modalitiesPerCase": {
            "metrics": sum("metrics.parquet" in f for f in files.values()),
            "logs": sum("logs.parquet" in f for f in files.values()),
            "traces": sum("traces.parquet" in f for f in files.values()),
        },
        "splitPolicy": "whole (service, fault) pairs per split, stratified by fault type",
        "splitFractions": SPLIT_FRACTIONS,
        "splits": {k: sorted(v) for k, v in anonSplits.items()},
        "rawDirectory": str(rawDir),
        "files": files,
        "totalBytes": totalBytes,
        "hardware": hardwareInfo(),
        "preparedAt": datetime.now(UTC).isoformat(),
    }
    preparedDir.mkdir(parents=True, exist_ok=True)
    (preparedDir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    (preparedDir / "labels.json").write_text(
        json.dumps({"note": "ground truth for scorers only; never given to the engine", "cases": labels}, indent=2)
    )
    print(
        f"{len(selected)} cases ({len(pairs)} pairs), {totalBytes / 1e6:.0f} MB; "
        f"splits {{{', '.join(f'{k}: {len(v)}' for k, v in anonSplits.items())}}}; revision {revision}"
    )


if __name__ == "__main__":
    main()
