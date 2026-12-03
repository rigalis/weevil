import os
from pathlib import Path

import pytest

from weevil.benchmark import run_benchmark, score_predictions


def test_scorer_counts_abstentions_and_rejects_duplicates() -> None:
    rows = [
        {"case_id": "a", "label": "positive", "positive": True},
        {"case_id": "b", "label": "positive", "positive": False},
        {"case_id": "c", "label": "negative", "positive": True},
        {"case_id": "d", "label": "negative", "positive": False},
        {"case_id": "e", "label": "negative", "positive": None},
    ]
    score = score_predictions(rows)
    assert (score["tp"], score["fn"], score["fp"], score["tn"]) == (1, 1, 1, 1)
    assert score["abstain"] == 1
    assert score["evaluated"] == 4
    assert score["recall"] == score["precision"] == 0.5
    with pytest.raises(ValueError, match="duplicate"):
        score_predictions(rows + [rows[0]])


def test_failed_cases_are_abstentions_and_can_resume(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def fail_case(*args: object) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("temporary worker failure")

    monkeypatch.setattr("weevil.benchmark.resolve_image_id", lambda name: "sha256:" + "a" * 64)
    monkeypatch.setattr("weevil.benchmark._prepare_case", fail_case)
    first = run_benchmark(tmp_path / "partial")
    assert first["complete"] is False
    assert first["metrics"]["multi"]["abstain"] == 4
    assert calls == 4
    second = run_benchmark(tmp_path / "partial", resume=True)
    assert second["complete"] is False
    assert calls == 8


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires npm and Python worker images")
def test_locked_synthetic_benchmark_runs_end_to_end(tmp_path: Path) -> None:
    report = run_benchmark(tmp_path / "benchmark")
    assert report["case_count"] == 4
    assert report["metrics"]["static"]["fp"] == 1
    assert report["metrics"]["single"]["tp"] == 2
    assert report["metrics"]["multi"]["tp"] == 2
    assert report["metrics"]["multi"]["fp"] == 0
    assert (tmp_path / "benchmark" / "results.json").is_file()
