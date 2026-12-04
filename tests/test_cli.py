import json
from pathlib import Path

import pytest

from weevil import __version__
from weevil.budget import BudgetExceeded, RunBudget
from weevil.cli import main
from weevil.config import RunConfig


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])
    assert exit_info.value.code == 0
    assert capsys.readouterr().out.strip() == f"weevil {__version__}"


def test_create_status_resume_and_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workspace = tmp_path / "work"
    prefix = ["--workspace", str(workspace)]
    assert main([*prefix, "new", "npm", "example", "1.0.0"]) == 0
    run_id = capsys.readouterr().out.strip()
    assert len(run_id) == 32
    assert main([*prefix, "status", run_id]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["package"] == "example"
    assert status["config"]["max_tokens"] == 250_000
    assert main([*prefix, "resume", run_id]) == 0
    assert capsys.readouterr().out.strip() == run_id
    events = (workspace / "runs" / run_id / "events.jsonl").read_text().splitlines()
    assert [json.loads(line)["event"] for line in events] == ["run_created", "run_resumed"]


def test_bad_run_and_modified_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    prefix = ["--workspace", str(tmp_path)]
    assert main([*prefix, "resume", "../escape"]) == 2
    assert "lowercase hexadecimal" in capsys.readouterr().err
    assert main([*prefix, "new", "pypi", "pkg", "1", "--max-tokens", "0"]) == 2
    assert "positive integer" in capsys.readouterr().err
    assert main([*prefix, "new", "pypi", "pkg", "1"]) == 0
    run_id = capsys.readouterr().out.strip()
    config_path = tmp_path / "runs" / run_id / "config.json"
    config_path.write_text(RunConfig(max_tokens=2).to_json())
    assert main([*prefix, "resume", run_id]) == 2
    assert "invalid" in capsys.readouterr().err


def test_budget_is_cumulative_and_expires() -> None:
    budget = RunBudget(RunConfig(max_seconds=10, max_tokens=5), started_at=100)
    budget.consume_tokens(3, now=101)
    with pytest.raises(BudgetExceeded, match="token"):
        budget.consume_tokens(3, now=102)
    budget.consume_tokens(2, now=102)
    with pytest.raises(BudgetExceeded, match="token"):
        budget.check(now=103)
    with pytest.raises(BudgetExceeded, match="time"):
        RunBudget(RunConfig(max_seconds=10), 100).check(now=110)
