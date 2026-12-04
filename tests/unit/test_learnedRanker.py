import json

import numpy as np
import pytest

from tracebackEngine.investigation.config import EngineConfig
from tracebackEngine.investigation.learnedRanker import (
    FEATURE_NAMES,
    MIN_LABELED_CASES,
    LabeledCase,
    LearnedRanker,
    LearnedRankerError,
    featureMatrix,
    fitLearnedRanker,
)


def synthCases(n, seed=0, services=("a", "b", "c", "d")):
    rng = np.random.default_rng(seed)
    cases = []
    for _ in range(n):
        gold = str(rng.choice(services))
        feats = {}
        for s in services:
            strength = 0.8 if s == gold else 0.25
            feats[s] = {
                "anomalySeverity": float(np.clip(rng.normal(0.7, 0.15), 0, 1)),
                "errorPropagation": float(np.clip(rng.normal(strength, 0.15), 0, 1)),
                "reachability": float(np.clip(rng.normal(strength, 0.2), 0, 1)),
                "contradictions": float(rng.random() < (0.1 if s == gold else 0.6)),
            }
        cases.append(LabeledCase(features=feats, goldService=gold))
    return cases


def test_fitRankAndAccuracyOnHeldOutCases():
    train, test = synthCases(60, seed=1), synthCases(40, seed=2)
    ranker = fitLearnedRanker(train)
    hits = sum(ranker.rank(c.features)[0].service == c.goldService for c in test)
    assert hits / len(test) >= 0.85
    assert ranker.coefficients["errorPropagation"] > 0 > ranker.coefficients["contradictions"]


def test_contributionsAreCoefTimesValueAndSumToScore():
    ranker = fitLearnedRanker(synthCases(30))
    case = synthCases(1, seed=9)[0]
    ranked = ranker.rank(case.features)
    top = ranked[0]
    for name in FEATURE_NAMES:
        expected = ranker.coefficients[name] * case.features[top.service].get(name, 0.0)
        assert top.featureContributions[name] == pytest.approx(expected, abs=1e-5)
    assert top.score == pytest.approx(sum(top.featureContributions.values()), abs=1e-4)
    assert [c.rank for c in ranked] == list(range(1, len(ranked) + 1))
    assert all(ranked[i].score >= ranked[i + 1].score for i in range(len(ranked) - 1))


def test_refusesTooFewCasesAndExplainsWhy():
    with pytest.raises(LearnedRankerError, match=f"at least {MIN_LABELED_CASES}") as exc:
        fitLearnedRanker(synthCases(MIN_LABELED_CASES - 1))
    assert "memorise" in str(exc.value)
    with pytest.raises(LearnedRankerError):
        fitLearnedRanker([])


def test_casesWhoseGoldIsNotACandidateAreNotCounted():
    cases = synthCases(MIN_LABELED_CASES - 1) + [
        LabeledCase(features={"a": {"anomalySeverity": 1.0}, "b": {"anomalySeverity": 0.2}}, goldService="zzz")
    ]
    X, y, index = featureMatrix(cases)
    assert len({p for p, _ in index}) == MIN_LABELED_CASES - 1
    with pytest.raises(LearnedRankerError):
        fitLearnedRanker(cases)


def test_degenerateSingleCandidateCases():
    cases = [LabeledCase(features={"a": {"anomalySeverity": 0.5}}, goldService="a") for _ in range(20)]
    with pytest.raises(LearnedRankerError, match="both gold and non-gold"):
        fitLearnedRanker(cases)


def test_leakageGuard():
    base = synthCases(1)[0]
    leaky = {s: {**v, "isGold": float(s == base.goldService)} for s, v in base.features.items()}
    with pytest.raises(LearnedRankerError, match="unknown feature"):
        featureMatrix([LabeledCase(features=leaky, goldService=base.goldService)])
    named = {s: {**v, base.goldService: 1.0} for s, v in base.features.items()}
    with pytest.raises(LearnedRankerError, match="leakage|unknown feature"):
        featureMatrix([LabeledCase(features=named, goldService=base.goldService)])
    with pytest.raises(LearnedRankerError, match="non-finite"):
        featureMatrix([LabeledCase(features={"a": {"anomalySeverity": float("nan")}, "b": {}}, goldService="a")])
    ranker = fitLearnedRanker(synthCases(30))
    with pytest.raises(LearnedRankerError):
        ranker.rank({"a": {"isGold": 1.0}})
    X, _, _ = featureMatrix(synthCases(5))
    assert X.shape[1] == len(FEATURE_NAMES)


def test_emptyCandidatesRankToEmptyAndMissingFeaturesDefaultToZero():
    ranker = fitLearnedRanker(synthCases(30))
    assert ranker.rank({}) == []
    assert ranker.rank({"a": {}})[0].score == 0.0


def test_saveLoadRoundTripAndVersionCheck(tmp_path):
    ranker = fitLearnedRanker(synthCases(30))
    path = tmp_path / "r" / "ranker.json"
    ranker.save(path)
    loaded = LearnedRanker.load(path)
    case = synthCases(1, seed=5)[0]
    assert [c.model_dump() for c in loaded.rank(case.features)] == [c.model_dump() for c in ranker.rank(case.features)]
    data = json.loads(path.read_text())
    data["featureNames"] = ["other"]
    path.write_text(json.dumps(data))
    with pytest.raises(LearnedRankerError, match="refit"):
        LearnedRanker.load(path)


def test_engineConfigSwitch():
    assert EngineConfig().ranker == "heuristic"
    with pytest.raises(ValueError, match="learnedRankerPath"):
        EngineConfig(ranker="learned")
    assert EngineConfig(ranker="learned", learnedRankerPath="x.json").ranker == "learned"
