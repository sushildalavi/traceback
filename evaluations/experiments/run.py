"""Experiment runner.

    uv run python -m evaluations.experiments.run --suite quick
    uv run python -m evaluations.experiments.run --suite standard --minFreeMemoryGb 2
    uv run python -m evaluations.experiments.run --suite standard --runId <id> --resume

Runs the baselines and the engine (plus ablations on a fixed subset in the standard suite) on the held-out test split of the
prepared RCAEval subset with the local language model, and writes machine-readable results and a
markdown summary to evaluations/results/<runId>/. A method that was not run has no entry anywhere.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import signal
import time
from collections import defaultdict
from collections.abc import Awaitable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from evaluations.adapters.labels import CaseLabel, loadLabels
from evaluations.adapters.rcaeval import loadCase
from evaluations.baselines.common import CaseOutcome
from evaluations.baselines.engine import runEngine
from evaluations.baselines.llmOnly import llmOnly
from evaluations.baselines.statistical import statisticalGraph, statisticalOnly
from evaluations.experiments.environment import engineFingerprint, hardwareInfo
from evaluations.scorers import metrics as scoring
from evaluations.scorers.resources import ResourceSampler
from tracebackEngine.confidence import FEATURE_NAMES, areaUnderRiskCoverage, fitCalibrator, riskCoverageCurve
from tracebackEngine.diagnosticTools.workspace import Workspace
from tracebackEngine.inference.factory import buildProvider
from tracebackEngine.ingestion.recorded import RecordedTelemetrySource
from tracebackEngine.investigation import EngineConfig
from tracebackEngine.investigation.learnedRanker import (
    FEATURE_NAMES as RANKER_FEATURES,
)
from tracebackEngine.investigation.learnedRanker import (
    LabeledCase,
    LearnedRanker,
    LearnedRankerError,
    caseFeatures,
    featureMatrix,
    fitLearnedRanker,
    labeledCase,
)
from tracebackEngine.schemas import InvestigationBudget
from tracebackEngine.settings import InferenceSettings

PREPARED = Path("evaluations/datasets/prepared/rcaeval-re2ob")
RAW = Path("evaluations/datasets/raw/rcaeval-re2ob")
RESULTS = Path("evaluations/results")

ABLATIONS: dict[str, dict[str, Any]] = {
    "ablationNoGraph": {"useGraph": False},
    "ablationNoIterativeInvestigation": {"iterative": False},
    "ablationNoLogTemplates": {"useLogTemplates": False},
    "ablationNoEvidenceVerification": {"verifyEvidence": False},
    "ablationNoAbstention": {"allowAbstain": False},
}
# Needs the optional sentence-transformers extra; with it absent the switch changes nothing, so no run is reported.
SKIPPED_ABLATIONS = {
    "ablationNoSemanticContext": "requires the 'embeddings' extra (sentence-transformers); not installed"
}

FAULT_KEYWORDS = {
    "cpu": ("cpu", "processor"),
    "mem": ("memory", "oom", "heap"),
    "disk": ("disk", "i/o", "io "),
    "delay": ("delay", "latency", "slow"),
    "loss": ("packet loss", "loss", "dropped"),
    "socket": ("socket", "connection"),
}


def selectCases(split: list[str], labels: dict[str, CaseLabel], count: int | None, seed: int) -> list[str]:
    """`count` cases spread evenly across fault types (selection may use labels; engine inputs never do)."""
    ordered = sorted(split)
    if count is None or count >= len(ordered):
        return ordered
    byFault: dict[str, list[str]] = defaultdict(list)
    for caseId in ordered:
        byFault[labels[caseId].faultType].append(caseId)
    rng = random.Random(seed)
    for group in byFault.values():
        rng.shuffle(group)
    chosen: list[str] = []
    while len(chosen) < count:
        progressed = False
        for fault in sorted(byFault):
            if byFault[fault] and len(chosen) < count:
                chosen.append(byFault[fault].pop())
                progressed = True
        if not progressed:
            break
    return sorted(chosen)


def guessFaultType(mechanism: str | None) -> str | None:
    """Keyword heuristic over the free-text mechanism; None when nothing matches."""
    if not mechanism:
        return None
    text = mechanism.lower()
    hits = {fault: sum(text.count(k) for k in keys) for fault, keys in FAULT_KEYWORDS.items()}
    best = max(hits.values())
    return next(f for f, n in hits.items() if n == best) if best else None


def confidenceSignal(o: CaseOutcome, calibrator: Any | None) -> tuple[float | None, str]:
    """Calibrated probability when a calibrator exists, else the interpretable composite (not a probability)."""
    if o.calibratedProbability is not None:
        return o.calibratedProbability, "calibratedProbability"
    if calibrator is not None and o.confidenceFactors:
        return calibrator.predictProba(
            [o.confidenceFactors.get(n, 0.0) for n in FEATURE_NAMES]
        ), "calibratedProbability"
    if o.confidenceFactors:
        return (0.0 if o.abstained else float(o.confidenceFactors.get("compositeScore", 0.0))), "compositeScore"
    return None, "none"


def summarize(
    method: str, outcomes: list[CaseOutcome], labels: dict[str, CaseLabel], calibrator: Any | None = None
) -> tuple[dict, dict]:
    ranks = [scoring.rankOf(o.ranking, labels[o.caseId].rootCauseService) for o in outcomes]
    top1, top3, rr = scoring.topK(ranks, 1), scoring.topK(ranks, 3), scoring.reciprocalRanks(ranks)
    canAbstain = method in ("tracebackFull", "tracebackLearned") or method.startswith("ablation")
    abstained = [o.abstained for o in outcomes]
    answeredCorrect = [bool(o.ranking) and o.ranking[0] == labels[o.caseId].rootCauseService for o in outcomes]
    signals = [confidenceSignal(o, calibrator) for o in outcomes]
    calibrated = [
        (p, c)
        for (p, kind), c in zip(signals, answeredCorrect, strict=True)
        if p is not None and kind == "calibratedProbability"
    ]
    riskCoverage = None
    if canAbstain and signals and all(p is not None for p, _ in signals):
        confidence = [float(p) for p, _ in signals if p is not None]
        curve = riskCoverageCurve(confidence, [int(c) for c in answeredCorrect])
        riskCoverage = {
            "signal": signals[0][1],
            "curve": [[round(a, 3), round(b, 3)] for a, b in curve],
            "areaUnderRiskCoverage": areaUnderRiskCoverage(confidence, [int(c) for c in answeredCorrect]),
        }
    calibration = scoring.calibrationScores([p for p, _ in calibrated], [c for _, c in calibrated])
    latencies = [o.latencySeconds for o in outcomes]
    usesLlm = method not in ("statisticalAnomalyRanking", "statisticalGraphRanking", "learnedRanking")
    claimsTotal = sum(o.claimsTotal for o in outcomes)
    metricsOut = {
        "top1": scoring.mean(top1),
        "top3": scoring.mean(top3),
        "mrr": scoring.mean(rr),
        "evidencePrecision": scoring.evidencePrecision(sum(o.claimsSupported for o in outcomes), claimsTotal),
        "abstentionRate": scoring.mean([float(a) for a in abstained]) if canAbstain else None,
        "selectiveAccuracy": scoring.selectiveAccuracy(answeredCorrect, abstained) if canAbstain else None,
        "brier": calibration[0] if calibration else None,
        "ece": calibration[1] if calibration else None,
        "latencyP50Seconds": scoring.percentile(latencies, 50),
        "latencyP95Seconds": scoring.percentile(latencies, 95),
        "inputTokensPerCase": scoring.mean([float(o.promptTokens) for o in outcomes]) if usesLlm else None,
    }
    guesses = [(guessFaultType(o.mechanism), labels[o.caseId].faultType) for o in outcomes if o.mechanism]
    details = {
        "method": method,
        "confidenceIntervals95": {
            "top1": scoring.bootstrapInterval(top1),
            "top3": scoring.bootstrapInterval(top3),
            "mrr": scoring.bootstrapInterval(rr),
        },
        "unsupportedClaimRate": (1 - metricsOut["evidencePrecision"])
        if metricsOut["evidencePrecision"] is not None
        else None,
        "claims": {"total": claimsTotal, "supported": sum(o.claimsSupported for o in outcomes)},
        "generatedTokensPerCase": scoring.mean([float(o.generatedTokens) for o in outcomes]) if usesLlm else None,
        "meanCpuSeconds": scoring.mean([o.cpuSeconds for o in outcomes]),
        "peakRssMb": max((o.peakRssMb for o in outcomes), default=None),
        "faultTypeAccuracyKeywordHeuristic": (scoring.mean([float(g == t) for g, t in guesses]) if guesses else None),
        "faultTypeDenominator": len(guesses),
        "riskCoverage": riskCoverage,
        "errors": [{"caseId": o.caseId, "error": o.error} for o in outcomes if o.error],
        "cases": [
            {
                "caseId": o.caseId,
                "goldService": labels[o.caseId].rootCauseService,
                "rank": r,
                "predicted": o.ranking[0] if o.ranking else None,
                "abstained": o.abstained,
                "latencySeconds": round(o.latencySeconds, 2),
            }
            for o, r in zip(outcomes, ranks, strict=True)
        ],
    }
    denominators = {
        "cases": len(outcomes),
        "answered": sum(not a for a in abstained),
        "withCalibratedProbability": len(calibrated),
        "withErrorOrBudgetExhaustion": sum(o.error is not None for o in outcomes),
    }
    return {"method": method, "metrics": metricsOut, "denominators": denominators}, details


async def timedStatistical(caseId: str, ws: Workspace, loadSeconds: float, which: str) -> CaseOutcome:
    with ResourceSampler() as sampler:
        start = time.perf_counter()
        outcome = statisticalOnly(caseId, ws) if which == "only" else statisticalGraph(caseId, ws)
        outcome.latencySeconds = loadSeconds + time.perf_counter() - start
    outcome.peakRssMb, outcome.cpuSeconds = sampler.peakRssMb, sampler.cpuSeconds
    return outcome


MAIN_METHODS = ["statisticalAnomalyRanking", "statisticalGraphRanking", "llmOnly", "tracebackFull"]
LEARNED_METHODS = ["learnedRanking", "tracebackLearned"]
TRAIN_METHOD = "calibrationTrain"


class Store:
    """Append-only outcomes.jsonl so an interrupted run resumes without repeating finished work."""

    def __init__(self, directory: Path):
        self.path = directory / "outcomes.jsonl"
        self.rows: dict[tuple[str, str], CaseOutcome] = {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                row = json.loads(line)
                self.rows[(row["method"], row["caseId"])] = CaseOutcome.model_validate(row["outcome"])

    def has(self, method: str, caseId: str) -> bool:
        return (method, caseId) in self.rows

    def add(self, outcome: CaseOutcome) -> None:
        self.rows[(outcome.method, outcome.caseId)] = outcome
        with self.path.open("a") as handle:
            handle.write(
                json.dumps({"method": outcome.method, "caseId": outcome.caseId, "outcome": outcome.model_dump()}) + "\n"
            )

    def of(self, method: str, caseIds: list[str]) -> list[CaseOutcome]:
        return [self.rows[(method, c)] for c in caseIds if (method, c) in self.rows]


def fitFromTrain(
    store: Store, trainIds: list[str], labels: dict[str, CaseLabel], seed: int, notes: list[str]
) -> Any | None:
    """Calibrator from investigations of TRAIN cases only (the test split never touches the fit)."""
    done = store.of(TRAIN_METHOD, trainIds)
    usable = [o for o in done if o.confidenceFactors]
    outcomes = [int(bool(o.ranking) and o.ranking[0] == labels[o.caseId].rootCauseService) for o in usable]
    if not trainIds:
        return None
    if len(usable) < 10 or len(set(outcomes)) < 2:
        notes.append(
            f"calibrator not fitted: {len(usable)} train investigations finished, outcome classes {sorted(set(outcomes))}; "
            "confidence stays qualitative and calibratedProbability is null"
        )
        return None
    features = np.asarray([[o.confidenceFactors.get(n, 0.0) for n in FEATURE_NAMES] for o in usable])
    try:
        calibrator, report = fitCalibrator(features, outcomes, seed=seed)
    except ValueError as exc:
        notes.append(f"calibrator not fitted: {exc}")
        return None
    notes.append(f"calibrator fitted on {len(usable)} train-split investigations only: {report}")
    return calibrator


async def trainLearnedRanker(
    directory: Path, trainPool: list[str], labels: dict[str, CaseLabel], seed: int
) -> tuple[LearnedRanker | None, dict[str, Any]]:
    """Fit the learned ranker on TRAIN-split cases only. Candidate features are cached per case in
    trainFeatures.jsonl so an interrupted run resumes; the gold label is used solely as the fitting target."""
    cache = directory / "trainFeatures.jsonl"
    done: dict[str, LabeledCase] = {}
    if cache.exists():
        for line in cache.read_text().splitlines():
            row = json.loads(line)
            done[row["caseId"]] = LabeledCase.model_validate(row["case"])
    for caseId in trainPool:
        if caseId in done:
            continue
        snapshot, incident = loadCase(RAW / caseId, caseId, seed=seed)
        ws = await Workspace.load(RecordedTelemetrySource(snapshot), incident)
        done[caseId] = labeledCase(ws, labels[caseId].rootCauseService, useGraph=True)
        with cache.open("a") as handle:
            handle.write(json.dumps({"caseId": caseId, "case": done[caseId].model_dump()}) + "\n")
        print(f"learned-ranker train features {len(done)}/{len(trainPool)}", flush=True)
    examples = [done[c] for c in trainPool]
    _, _, index = featureMatrix(examples)
    info: dict[str, Any] = {
        "trainCases": len(trainPool),
        "usableTrainCases": len({position for position, _ in index}),
        "featureSet": list(RANKER_FEATURES),
        "file": None,
    }
    try:
        ranker = fitLearnedRanker(examples)
    except LearnedRankerError as exc:
        info["skipped"] = str(exc)
        return None, info
    path = directory / "learnedRanker.json"
    ranker.save(path)
    info["file"] = str(path)
    return ranker, info


def writeResults(directory: Path, header: dict[str, Any], results: list[dict], details: list[dict]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "results.json").write_text(json.dumps({**header, "results": results}, indent=2))
    (directory / "details.json").write_text(json.dumps({"runId": header["runId"], "methods": details}, indent=2))
    (directory / "summary.md").write_text(renderMarkdown(header, results, details))


def fmt(value: float | None, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def renderMarkdown(header: dict[str, Any], results: list[dict], details: list[dict]) -> str:
    cfg = header["config"]
    lines = [
        f"# Evaluation run {header['runId']}",
        "",
        f"- suite: {header['suite']}, status: {header['status']}",
        f"- model: {header['modelId']} (min free memory guard {cfg['minFreeMemoryGb']} GB)",
        f"- hardware: {header['hardware'].get('chip') or header['hardware']['machine']}, "
        f"{header['hardware']['memoryGb']} GB RAM",
        f"- dataset: {cfg['dataset']} @ {cfg['datasetRevision'][:12]}, test split n={cfg['caseCount']}, "
        f"ablation subset n={cfg['ablationCaseCount']}, calibration train cases planned {cfg['calibrationCases']}, "
        f"seed {cfg['seed']}",
        f"- started {header['startedAt']}, finished {header['finishedAt']}",
        "",
        "| method | cases | top1 | top3 | MRR | evid. prec. | abstain | sel. acc. | Brier | ECE | p50 s | p95 s | prompt tok/case |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        m = r["metrics"]
        lines.append(
            f"| {r['method']} | {r['denominators']['cases']} | {fmt(m['top1'])} | {fmt(m['top3'])} | {fmt(m['mrr'])} | "
            f"{fmt(m['evidencePrecision'])} | {fmt(m['abstentionRate'])} | {fmt(m['selectiveAccuracy'])} | "
            f"{fmt(m['brier'])} | {fmt(m['ece'])} | {fmt(m['latencyP50Seconds'], 1)} | {fmt(m['latencyP95Seconds'], 1)} | "
            f"{fmt(m['inputTokensPerCase'], 0)} |"
        )
    lines += ["", "95% bootstrap intervals (2000 resamples over cases):", ""]
    for d in details:
        ci = d["confidenceIntervals95"]
        text = ", ".join(f"{k} [{fmt(v[0])}, {fmt(v[1])}]" for k, v in ci.items() if v)
        lines.append(f"- {d['method']}: {text}")
    lines += ["", "Notes:", ""] + [f"- {n}" for n in header["note"].split("\n") if n]
    lines += [
        "- top1/top3/MRR rank the gold service in the method's ranking over all cases, including abstained ones; "
        "selective accuracy is top-1 accuracy over answered cases only; n/a means not applicable or not measurable.",
    ]
    return "\n".join(lines) + "\n"


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--suite", choices=["quick", "standard"], required=True)
    parser.add_argument("--cases", type=int, default=None, help="override the number of test cases")
    parser.add_argument("--ablationCases", type=int, default=None, help="size of the fixed ablation subset")
    parser.add_argument(
        "--calibrationCases", type=int, default=None, help="train cases investigated for the calibrator"
    )
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--maxDurationSeconds", type=float, default=300.0)
    parser.add_argument(
        "--minFreeMemoryGb", type=float, default=None, help="Ollama start guard (default from settings)"
    )
    parser.add_argument("--learned", action=argparse.BooleanOptionalAction, default=None, help="learned ranker methods")
    parser.add_argument("--runId", default=None)
    parser.add_argument("--resume", action="store_true", help="continue an existing run directory")
    args = parser.parse_args()
    quick = args.suite == "quick"

    manifest = json.loads((PREPARED / "manifest.json").read_text())
    labels = loadLabels(PREPARED)
    testIds = selectCases(
        manifest["splits"]["test"], labels, args.cases if args.cases is not None else (6 if quick else None), args.seed
    )
    ablationCount = args.ablationCases if args.ablationCases is not None else (0 if quick else 12)
    ablationIds = selectCases(testIds, labels, ablationCount, args.seed) if ablationCount else []
    trainPool = sorted(manifest["splits"]["train"])
    calibrationCount = args.calibrationCases if args.calibrationCases is not None else (0 if quick else len(trainPool))
    trainIds = selectCases(trainPool, labels, calibrationCount, args.seed) if calibrationCount else []

    settingsArgs = {} if args.minFreeMemoryGb is None else {"minFreeMemoryGb": args.minFreeMemoryGb}
    settings = InferenceSettings(**settingsArgs)
    llm = buildProvider(settings)
    runId = args.runId or f"{args.suite}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
    directory = RESULTS / runId
    if directory.exists() and not args.resume:
        raise SystemExit(f"{directory} exists; pass --resume to continue it or choose another --runId")
    directory.mkdir(parents=True, exist_ok=True)
    store = Store(directory)
    budget = InvestigationBudget(maxDurationSeconds=args.maxDurationSeconds)
    ablationNames = list(ABLATIONS) if ablationIds else []
    useLearned = args.learned if args.learned is not None else not quick
    mainMethods = list(MAIN_METHODS)
    learnedRanker: LearnedRanker | None = None
    startedPath = directory / "startedAt.txt"
    if not startedPath.exists():
        startedPath.write_text(datetime.now(UTC).isoformat())
    started = startedPath.read_text()
    fingerprints = directory / "engineFingerprints.json"
    seen: list[dict[str, Any]] = json.loads(fingerprints.read_text()) if fingerprints.exists() else []
    current = engineFingerprint()
    if not seen or {k: v for k, v in seen[-1].items() if k != "firstSeenAt"} != current:
        seen.append({**current, "firstSeenAt": datetime.now(UTC).isoformat()})
        fingerprints.write_text(json.dumps(seen, indent=2))
    baseNotes = [f"{k}: not run ({v})" for k, v in SKIPPED_ABLATIONS.items()] if ablationIds else []
    baseNotes.append(
        "Methods and ablations not listed in this run were not executed. The incident window starts at the "
        "dataset's inject_time; service labels are used only by scorers."
    )
    if ablationIds:
        baseNotes.append(
            f"Ablations ran on a fixed subset of {len(ablationIds)} of the {len(testIds)} test cases "
            "(spread across fault types, seeded); 'tracebackFullOnAblationSubset' is the full system on the same cases."
        )
    header: dict[str, Any] = {
        "runId": runId,
        "suite": args.suite,
        "modelId": f"{llm.config.provider}:{llm.config.model}",
        "status": "running",
        "startedAt": started,
        "finishedAt": None,
        "hardware": hardwareInfo(),
        "config": {
            "dataset": f"{manifest['dataset']} {manifest['suite']}",
            "datasetRevision": manifest["revision"],
            "split": "test",
            "caseCount": len(testIds),
            "ablationCaseCount": len(ablationIds),
            "seed": args.seed,
            "temperature": llm.config.temperature,
            "modelSeed": llm.config.seed,
            "contextTokens": llm.config.contextTokens,
            "minFreeMemoryGb": settings.minFreeMemoryGb,
            "budget": budget.model_dump(),
            "methods": MAIN_METHODS + ablationNames,
            "calibrationCases": len(trainIds),
            "engineFingerprints": seen,
            "learnedRanker": None,
        },
        "note": "",
    }

    def flush(status: str) -> None:
        notes = list(baseNotes)
        calibrator = fitFromTrain(store, trainIds, labels, args.seed, notes)
        summaries = [
            summarize(
                m,
                store.of(m, testIds if m in mainMethods else ablationIds),
                labels,
                calibrator if m == "tracebackFull" else None,
            )
            for m in [*mainMethods, *ablationNames]
        ]
        summaries = [x for x in summaries if x[0]["denominators"]["cases"]]
        if ablationIds and store.of("tracebackFull", ablationIds):
            summaries.append(
                summarize(
                    "tracebackFullOnAblationSubset",
                    [
                        o.model_copy(update={"method": "tracebackFullOnAblationSubset"})
                        for o in store.of("tracebackFull", ablationIds)
                    ],
                    labels,
                    calibrator,
                )
            )
        header["status"] = status
        header["finishedAt"] = None if status == "running" else datetime.now(UTC).isoformat()
        header["note"] = "\n".join(notes)
        writeResults(directory, header, [x[0] for x in summaries], [x[1] for x in summaries])

    async def measured(work: Awaitable[CaseOutcome], loadSeconds: float = 0.0) -> None:
        with ResourceSampler() as sampler:
            start = time.perf_counter()
            result = await work
            result.latencySeconds = loadSeconds + time.perf_counter() - start
        result.peakRssMb, result.cpuSeconds = sampler.peakRssMb, sampler.cpuSeconds
        store.add(result)

    task = asyncio.current_task()
    if task is not None:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)

    try:
        flush("running")
        if useLearned:
            learnedRanker, learnedInfo = await trainLearnedRanker(directory, trainPool, labels, args.seed)
            header["config"]["learnedRanker"] = learnedInfo
            if learnedRanker is None:
                baseNotes.append(
                    f"learned ranker skipped, learnedRanking and tracebackLearned not run: {learnedInfo['skipped']}"
                )
            else:
                mainMethods += LEARNED_METHODS
                header["config"]["methods"] = mainMethods + ablationNames
                baseNotes.append(
                    f"learned ranker fitted on the TRAIN split only ({learnedInfo['usableTrainCases']} usable of "
                    f"{learnedInfo['trainCases']} train cases); saved to {learnedInfo['file']}"
                )
        plan: list[tuple[str, list[str]]] = [(c, mainMethods) for c in testIds]
        plan += [(c, [TRAIN_METHOD]) for c in trainIds]
        plan += [(c, ablationNames) for c in ablationIds]
        total = sum(len(ms) for _, ms in plan)
        flush("running")
        for caseId, caseMethods in plan:
            pending = [m for m in caseMethods if not store.has(m, caseId)]
            if not pending:
                continue
            snapshot, incident = loadCase(RAW / caseId, caseId, seed=args.seed)
            source = RecordedTelemetrySource(snapshot)
            if {"statisticalAnomalyRanking", "statisticalGraphRanking", "llmOnly", "learnedRanking"} & set(pending):
                start = time.perf_counter()
                ws = await Workspace.load(source, incident)
                loadSeconds = time.perf_counter() - start
                if "statisticalAnomalyRanking" in pending:
                    store.add(await timedStatistical(caseId, ws, loadSeconds, "only"))
                if "statisticalGraphRanking" in pending:
                    store.add(await timedStatistical(caseId, ws, loadSeconds, "graph"))
                if "learnedRanking" in pending and learnedRanker is not None:
                    start = time.perf_counter()
                    ranked = learnedRanker.rank(caseFeatures(ws, useGraph=True))
                    store.add(
                        CaseOutcome(
                            caseId=caseId,
                            method="learnedRanking",
                            ranking=[c.service for c in ranked],
                            latencySeconds=loadSeconds + time.perf_counter() - start,
                        )
                    )
                if "llmOnly" in pending:
                    await measured(llmOnly(caseId, ws, llm), loadSeconds)
            for method in pending:
                if method in ("tracebackFull", "tracebackLearned", TRAIN_METHOD) or method in ABLATIONS:
                    options: dict[str, Any] = ABLATIONS.get(method, {})
                    if method == "tracebackLearned":
                        options = {"ranker": "learned", "learnedRankerPath": header["config"]["learnedRanker"]["file"]}
                    config = EngineConfig(**options)
                    await measured(runEngine(method, incident, source, llm, config, budget))
            flush("running")
            print(f"{caseId}: {len(store.rows)}/{total} method-runs done", flush=True)
        flush("completed")
    except BaseException as exc:
        baseNotes.append(f"run stopped: {type(exc).__name__}: {exc} (resume with --resume --runId {runId})")
        flush("partial" if store.rows else "failed")
        raise
    finally:
        await llm.aclose()
    print(f"wrote {directory}")


if __name__ == "__main__":
    asyncio.run(main())
