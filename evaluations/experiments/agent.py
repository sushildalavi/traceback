"""Run the LangGraph agent with a local Ollama model on prepared RCAEval cases and score it.

    uv run --extra agent python -m evaluations.experiments.agent --suite RE2-OB --split test
    uv run --extra agent python -m evaluations.experiments.agent --suite RE2-OB --split test --limit 1

Labels are read only after every case has run. A run with `--limit` is a smoke test and is not saved.
Each finished case is appended to a `.partial.jsonl` file. `--resume` keeps those rows and runs only the
missing or errored cases; without it the run starts over. Resume only with the same code and model.
A case that raises or exceeds the time limit is recorded as `error` and counts as wrong.
An unparseable model verdict is recorded as `invalid`, not as an abstention, and also counts as wrong.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
from pathlib import Path
from typing import Any

from langchain_ollama import ChatOllama

from evaluations.adapters.labels import loadLabels
from evaluations.adapters.rcaeval import loadCase
from tracebackEngine.agent.graph import buildAgent
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.ingestion.recorded import RecordedTelemetrySource


async def runCase(caseDir: Path, caseId: str, model: ChatOllama) -> dict[str, Any]:
    snapshot, incident = loadCase(caseDir, caseId)
    ws = await Workspace.load(RecordedTelemetrySource(snapshot), incident)
    started = time.perf_counter()
    state = await buildAgent(ws, model).ainvoke({})
    verdict = state.get("verdict")
    return {
        "caseId": caseId,
        "outcome": state["outcome"],
        "reason": state["reason"],
        "service": verdict.service if verdict else None,
        "rankerTop": state["candidates"][0] if state["candidates"] else None,
        "toolCalls": [c["tool"] for c in state["toolCalls"]],
        "maxPromptTokens": state["maxPromptTokens"],
        "seconds": round(time.perf_counter() - started, 1),
    }


def summarise(rows: list[dict[str, Any]], truth: dict[str, str]) -> dict[str, Any]:
    diagnosed = [r for r in rows if r["outcome"] == "diagnosed"]
    correct = sum(r["service"] == truth[r["caseId"]] for r in diagnosed)
    return {
        "cases": len(rows),
        "diagnosed": len(diagnosed),
        "correct": correct,
        "top1": correct / len(rows),
        "errors": sum(r["outcome"] == "error" for r in rows),
        "invalid": sum(r["outcome"] == "invalid" for r in rows),
        "abstention": sum(r["outcome"] == "abstained" for r in rows) / len(rows),
        "selectiveAccuracy": correct / len(diagnosed) if diagnosed else None,
        "rankerTop1": sum(r["rankerTop"] == truth[r["caseId"]] for r in rows) / len(rows),
        "medianSeconds": statistics.median(r["seconds"] for r in rows),
        "meanToolCalls": statistics.mean(len(r["toolCalls"]) for r in rows),
    }


async def tryCase(caseDir: Path, caseId: str, model: ChatOllama, limitSeconds: float) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        async with asyncio.timeout(limitSeconds):
            return await runCase(caseDir, caseId, model)
    except Exception as exc:  # one bad case must not discard the others
        return {
            "caseId": caseId,
            "outcome": "error",
            "reason": f"{type(exc).__name__}: {exc}"[:200],
            "service": None,
            "rankerTop": None,
            "toolCalls": [],
            "maxPromptTokens": None,
            "seconds": round(time.perf_counter() - started, 1),
        }


def finishedRows(partial: Path, caseIds: list[str]) -> dict[str, dict[str, Any]]:
    """Rows of an interrupted run worth keeping: known cases that did not end in an error."""
    if not partial.exists():
        return {}
    rows = [json.loads(line) for line in partial.read_text().splitlines() if line.strip()]
    return {r["caseId"]: r for r in rows if r["caseId"] in caseIds and r["outcome"] != "error"}


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", required=True)
    parser.add_argument("--split", choices=["test", "all"], default="test")
    parser.add_argument("--limit", type=int, help="run only the first N cases and save nothing")
    parser.add_argument("--model", default=os.environ.get("TRACEBACK_LLM_MODEL", "qwen2.5:7b-instruct"))
    parser.add_argument("--caseTimeoutSeconds", type=float, default=900)
    parser.add_argument("--resume", action="store_true", help="keep finished cases from an interrupted run")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    if args.suite == "RE2-OB" and args.split == "all":
        parser.error("RE2-OB 'all' includes the cases the signature ranker was fitted on; use --split test")
    slug = "rcaeval-" + args.suite.lower().replace("-", "")
    prepared = Path("evaluations/datasets/prepared") / slug
    manifest = json.loads((prepared / "manifest.json").read_text())
    caseIds = sorted(c for name, ids in manifest["splits"].items() if args.split in ("all", name) for c in ids)
    model = ChatOllama(
        model=args.model, temperature=0, seed=0, num_ctx=8192, num_predict=1024, client_kwargs={"timeout": 300}
    )
    out = Path("evaluations/results") / f"agent-{slug}-{args.split}.json"
    partial = out.with_suffix(".partial.jsonl")
    done = finishedRows(partial, caseIds) if args.resume and not args.limit else {}
    if not args.limit:
        partial.write_text("".join(json.dumps(r) + "\n" for r in done.values()))
    rows = list(done.values())
    pending = [c for c in caseIds[: args.limit] if c not in done]
    for position, caseId in enumerate(pending, len(done) + 1):
        caseDir = Path("evaluations/datasets/raw") / slug / caseId
        row = await tryCase(caseDir, caseId, model, args.caseTimeoutSeconds)
        rows.append(row)
        if not args.limit:
            with partial.open("a") as handle:
                handle.write(json.dumps(row) + "\n")
        print(f"{position} {caseId} {row['outcome']} {row['service']} {row['seconds']}s {row['reason']}", flush=True)
    labels = loadLabels(prepared)
    summary = summarise(rows, {r["caseId"]: labels[r["caseId"]].rootCauseService for r in rows})
    print(json.dumps(summary, indent=2))
    if args.limit:
        return
    report = {
        "suite": args.suite,
        "split": args.split,
        "model": f"ollama:{args.model}",
        "revision": manifest["revision"],
        "summary": summary,
        "rows": rows,
    }
    out.write_text(json.dumps(report, indent=2) + "\n")
    partial.unlink()


if __name__ == "__main__":
    asyncio.run(main())
