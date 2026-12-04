import pytest

from tracebackEngine.investigation.signatureRanker import (
    DEFAULT_MODEL,
    FEATURE_NAMES,
    SignatureRanker,
    fitSignatureRanker,
)


def vector(value: float) -> list[float]:
    return [value] + [0.0] * (len(FEATURE_NAMES) - 1)


def examples():
    return [({"a": vector(5.0), "b": vector(0.1)}, "a"), ({"c": vector(0.2), "d": vector(4.0)}, "d")]


def test_fit_ranks_the_larger_shift_first_and_round_trips(tmp_path):
    ranker = fitSignatureRanker(examples())
    ranker.save(tmp_path / "model.json")
    ranked = SignatureRanker.load(tmp_path / "model.json").rank({"quiet": vector(0.1), "loud": vector(6.0)})
    assert [c.service for c in ranked] == ["loud", "quiet"]
    assert ranked[0].rank == 1 and FEATURE_NAMES[0] in ranked[0].featureContributions


def test_fit_refuses_examples_without_the_gold_service():
    with pytest.raises(ValueError):
        fitSignatureRanker([({"a": vector(1.0)}, "missing")])


def test_no_features_gives_no_ranking():
    assert fitSignatureRanker(examples()).rank({}) == []


def test_shipped_model_matches_the_feature_set():
    assert SignatureRanker.load(DEFAULT_MODEL).trainedCases > 0


def test_lab_metric_names_give_the_same_features_as_benchmark_names():
    from types import SimpleNamespace

    import numpy as np

    from tracebackEngine.investigation.signatureRanker import signatureFeatures

    def workspace(names):
        data = {("api", names[0]): (np.ones(20), np.full(20, 9.0)), ("db", names[0]): (np.ones(20), np.ones(20))}
        return SimpleNamespace(
            series=set(data),
            baselineWindow="before",
            incidentWindow="after",
            windowValues=lambda service, metric, window: data[(service, metric)][0 if window == "before" else 1],
        )

    lab = signatureFeatures(workspace(["latencyP95Ms"]))
    benchmark = signatureFeatures(workspace(["latency-90"]))
    assert lab and lab == benchmark
