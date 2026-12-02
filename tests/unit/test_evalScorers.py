from __future__ import annotations

import numpy as np
import pytest

from evaluations.adapters.labels import CaseLabel
from evaluations.baselines.common import CaseOutcome, anomalyScores, orderByScore
from evaluations.baselines.llmOnly import LlmOnlyAnswer, llmOnly, telemetrySummary
from evaluations.experiments.run import guessFaultType, selectCases, summarize
from evaluations.scorers import metrics as scoring
from scripts.prepareRcaeval import anonymousId, splitPairs
from tracebackEngine.inference.mock import MockProvider


def test_rankMetrics():
    ranks = [scoring.rankOf(["a", "b", "c"], g) for g in ("a", "c", "z")]
    assert ranks == [1, 3, None]
    assert scoring.topK(ranks, 1) == [1.0, 0.0, 0.0]
    assert scoring.topK(ranks, 3) == [1.0, 1.0, 0.0]
    assert scoring.reciprocalRanks(ranks) == [1.0, pytest.approx(1 / 3), 0.0]


def test_bootstrapIntervalContainsMeanAndIsSeeded():
    values = [1.0] * 30 + [0.0] * 20
    lo, hi = scoring.bootstrapInterval(values, seed=3)
    assert lo < 0.6 < hi
    assert (lo, hi) == scoring.bootstrapInterval(values, seed=3)
    assert scoring.bootstrapInterval([]) is None


def test_selectiveAccuracyAndEvidencePrecision():
    assert scoring.selectiveAccuracy([True, False, True], [False, False, True]) == 0.5
    assert scoring.selectiveAccuracy([True], [True]) is None
    assert scoring.evidencePrecision(3, 4) == 0.75
    assert scoring.evidencePrecision(0, 0) is None


def test_calibrationScoresMatchHandComputation():
    brier, ece = scoring.calibrationScores([1.0, 0.0, 0.5, 0.5], [True, False, True, False])
    assert brier == pytest.approx((0 + 0 + 0.25 + 0.25) / 4)
    assert ece == pytest.approx(0.0)
    assert scoring.calibrationScores([], []) is None


def test_percentile():
    assert scoring.percentile([1, 2, 3, 4, 5], 50) == 3
    assert scoring.percentile([], 95) is None


def test_splitPairsKeepsRepetitionsTogetherAndIsStratified():
    faults = ["cpu", "mem", "disk"]
    pairs = [(f"svc{i}", f) for i in range(5) for f in faults]
    splits = splitPairs(pairs, seed=1)
    flat = [p for group in splits.values() for p in group]
    assert sorted(flat) == sorted(pairs) and len(set(flat)) == len(flat)
    for fault in faults:
        assert {n: sum(p[1] == fault for p in g) for n, g in splits.items()} == {"train": 2, "validation": 1, "test": 2}
    assert splits == splitPairs(pairs, seed=1)


def test_anonymousIdHidesTheLabel():
    anon = anonymousId("re2ob_emailservice_delay_1", 0)
    assert anon.startswith("case_") and "email" not in anon and "delay" not in anon
    assert anon != anonymousId("re2ob_emailservice_delay_1", 1)


def labels() -> dict[str, CaseLabel]:
    return {
        f"c{i}": CaseLabel(caseId=f"c{i}", rootCauseService=s, faultType=f)
        for i, (s, f) in enumerate(
            [("a", "cpu"), ("b", "cpu"), ("c", "mem"), ("d", "mem"), ("e", "disk"), ("f", "disk")]
        )
    }


def test_selectCasesSpreadsFaultTypes():
    chosen = selectCases([f"c{i}" for i in range(6)], labels(), 3, seed=0)
    assert {labels()[c].faultType for c in chosen} == {"cpu", "mem", "disk"}
    assert selectCases([f"c{i}" for i in range(6)], labels(), None, seed=0) == [f"c{i}" for i in range(6)]


def test_summarizeUsesLabelsOnlyForScoring():
    outcomes = [
        CaseOutcome(
            caseId="c0",
            method="tracebackFull",
            ranking=["a", "b"],
            claimsTotal=2,
            claimsSupported=2,
            latencySeconds=10,
            promptTokens=1000,
            mechanism="cpu saturation",
        ),
        CaseOutcome(
            caseId="c1", method="tracebackFull", ranking=["z", "b"], abstained=True, latencySeconds=20, promptTokens=500
        ),
        CaseOutcome(caseId="c2", method="tracebackFull", ranking=[], latencySeconds=30),
    ]
    result, details = summarize("tracebackFull", outcomes, labels())
    m = result["metrics"]
    assert m["top1"] == pytest.approx(1 / 3) and m["top3"] == pytest.approx(2 / 3)
    assert m["mrr"] == pytest.approx((1 + 0.5 + 0) / 3)
    assert m["abstentionRate"] == pytest.approx(1 / 3) and m["selectiveAccuracy"] == 0.5
    assert m["evidencePrecision"] == 1.0 and m["brier"] is None and m["ece"] is None
    assert m["latencyP50Seconds"] == 20 and m["inputTokensPerCase"] == pytest.approx(500)
    assert result["denominators"] == {
        "cases": 3,
        "answered": 2,
        "withCalibratedProbability": 0,
        "withErrorOrBudgetExhaustion": 0,
    }
    assert details["faultTypeAccuracyKeywordHeuristic"] == 1.0


def test_summarizeMarksNonAbstainingBaselinesNotApplicable():
    result, _ = summarize("statisticalAnomalyRanking", [CaseOutcome(caseId="c0", method="x", ranking=["a"])], labels())
    assert result["metrics"]["abstentionRate"] is None and result["metrics"]["inputTokensPerCase"] is None


def test_guessFaultType():
    assert guessFaultType("Network delay between services") == "delay"
    assert guessFaultType("memory leak causing OOM") == "mem"
    assert guessFaultType(None) is None and guessFaultType("unclear") is None


def test_orderByScoreBreaksTiesByName():
    assert orderByScore({"b": 1.0, "a": 1.0, "c": 3.0}) == ["c", "a", "b"]


class FakeAssessment:
    def __init__(self, service, metric, score, anomalous=True):
        self.service, self.metric, self.score, self.isAnomalous = service, metric, score, anomalous
        self.baselineMedian, self.runMedian, self.category = 1.0, 5.0, "latency"


class FakeWorkspace:
    services = ["a", "b", "c"]
    assessments = [
        FakeAssessment("a", "cpu", 3.0),
        FakeAssessment("b", "cpu", 9.0),
        FakeAssessment("c", "cpu", 20.0, False),
    ]


def test_anomalyScoresIgnoreNonAnomalousSeries():
    scores = anomalyScores(FakeWorkspace())  # type: ignore[arg-type]
    assert scores == {"a": 3.0, "b": 9.0, "c": 0.0}
    assert "a: cpu" in telemetrySummary(FakeWorkspace())  # type: ignore[arg-type]


async def test_llmOnlyDropsUnknownServices():
    llm = MockProvider(responses=[LlmOnlyAnswer(rankedServices=["b", "ghost", "a"], mechanism="x")])
    outcome = await llmOnly("c0", FakeWorkspace(), llm)  # type: ignore[arg-type]
    assert outcome.ranking == ["b", "a"] and outcome.promptTokens > 0 and outcome.error is None


def test_storeResumesFinishedWork(tmp_path):
    from evaluations.experiments.run import Store

    store = Store(tmp_path)
    store.add(CaseOutcome(caseId="c0", method="llmOnly", ranking=["a"]))
    reopened = Store(tmp_path)
    assert reopened.has("llmOnly", "c0") and not reopened.has("llmOnly", "c1")
    assert [o.ranking for o in reopened.of("llmOnly", ["c0", "c1"])] == [["a"]]


def test_calibratorIsFittedOnTrainOutcomesOnlyAndSkippedWhenTooFew(tmp_path):
    from evaluations.experiments.run import TRAIN_METHOD, Store, fitFromTrain
    from tracebackEngine.confidence import FEATURE_NAMES

    ids = [f"t{i}" for i in range(30)]
    gold = {i: CaseLabel(caseId=i, rootCauseService="a", faultType="cpu") for i in ids}
    store = Store(tmp_path)
    notes: list[str] = []
    assert fitFromTrain(store, ids[:5], gold, 0, notes) is None and "not fitted" in notes[0]
    rng = np.random.default_rng(0)
    for index, caseId in enumerate(ids):
        correct = index % 2 == 0
        factors = {n: float(rng.random() * 0.2 + (0.6 if correct else 0.1)) for n in FEATURE_NAMES}
        store.add(
            CaseOutcome(
                caseId=caseId, method=TRAIN_METHOD, ranking=["a" if correct else "b"], confidenceFactors=factors
            )
        )
    notes = []
    calibrator = fitFromTrain(store, ids, gold, 0, notes)
    assert calibrator is not None and "train-split investigations only" in notes[0]
    high = calibrator.predictProba([0.7] * len(FEATURE_NAMES))
    low = calibrator.predictProba([0.1] * len(FEATURE_NAMES))
    assert high > 0.5 > low
