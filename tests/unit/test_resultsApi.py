import json

from apps.api.routers.results import _loadRankerRuns


def write(path, payload):
    path.write_text(json.dumps(payload))


def test_ranker_and_agent_files_become_rows_and_bad_files_are_skipped(tmp_path):
    metrics = {"top1": 0.9, "top3": 1.0, "mrr": 0.95, "ci95": {"top1": [0.8, 1.0]}}
    write(
        tmp_path / "rankers-rcaeval-re2ss-all-placebo-metrics.json",
        {"suite": "RE2-SS", "split": "all", "cases": 90, "results": {"signatureRanking": metrics}},
    )
    summary = {"cases": 36, "top1": 0.86, "abstention": 0.08, "selectiveAccuracy": 0.94, "rankerTop1": 0.94}
    write(tmp_path / "agent-rcaeval-re2ob-test.json", {"suite": "RE2-OB", "split": "test", "summary": summary})
    write(  # the same setting scored twice (full pipeline and metrics only) is listed once
        tmp_path / "rankers-rcaeval-re2ss-all-placebo.json",
        {"suite": "RE2-SS", "split": "all", "cases": 90, "results": {"signatureRanking": metrics}},
    )
    (tmp_path / "rankers-broken.json").write_text("{not json")
    write(tmp_path / "rankers-incomplete.json", {"suite": "RE2-OB"})

    rows = _loadRankerRuns(str(tmp_path))

    assert [r["kind"] for r in rows] == ["ranker", "agent"]
    assert rows[0]["variant"] == "window before the fault" and rows[0]["top1Interval"] == [0.8, 1.0]
    assert rows[1]["variant"] == "ranker decides, model verifies" and rows[1]["abstention"] == 0.08
