import json

import pytest

pytest.importorskip("langchain_ollama")

from evaluations.experiments.agent import finishedRows


def test_resume_keeps_finished_known_cases_only(tmp_path):
    partial = tmp_path / "run.partial.jsonl"
    rows = [
        {"caseId": "a", "outcome": "diagnosed"},
        {"caseId": "b", "outcome": "error"},
        {"caseId": "c", "outcome": "abstained"},
        {"caseId": "other", "outcome": "diagnosed"},
    ]
    partial.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert list(finishedRows(partial, ["a", "b", "c"])) == ["a", "c"]
    assert finishedRows(tmp_path / "missing", ["a"]) == {}
