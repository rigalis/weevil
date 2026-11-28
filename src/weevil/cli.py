"""Run creation and inspection commands."""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from collections.abc import Sequence
from pathlib import Path

from .budget import BudgetExceeded, RunBudget
from .config import RunConfig
from .models import Ecosystem, Investigation, InvestigationState
from .storage import EvidenceStore


def _log(run_dir: Path, event: str, **fields: object) -> None:
    entry = {"at": time.time(), "event": event, **fields}
    with (run_dir / "events.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, sort_keys=True) + "\n")


def _new(args: argparse.Namespace) -> int:
    config = RunConfig(args.max_seconds, args.max_tokens, args.max_artifact_bytes)
    run_id = uuid.uuid4().hex
    run_dir = args.workspace / "runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "config.json").write_text(config.to_json() + "\n", encoding="utf-8")
    created = time.time()
    record = Investigation(
        run_id, Ecosystem(args.ecosystem), args.package, args.version,
        InvestigationState.QUEUED, config.sha256, created, created,
    )
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        store.add_investigation(record)
    _log(run_dir, "run_created", run_id=run_id, package=args.package, version=args.version)
    print(run_id)
    return 0


def _load(args: argparse.Namespace) -> tuple[Path, RunConfig, Investigation]:
    if not args.run_id or any(char not in "0123456789abcdef" for char in args.run_id):
        raise ValueError("run id must be lowercase hexadecimal")
    run_dir = args.workspace / "runs" / args.run_id
    if not run_dir.is_dir():
        raise ValueError("run id does not exist")
    config = RunConfig.from_json((run_dir / "config.json").read_text(encoding="utf-8"))
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        record = store.get_investigation(args.run_id)
    if record is None or record.config_sha256 != config.sha256:
        raise ValueError("run configuration or investigation record is invalid")
    return run_dir, config, record


def _status(args: argparse.Namespace) -> int:
    _, config, record = _load(args)
    print(json.dumps({**record.to_dict(), "config": json.loads(config.to_json())}, sort_keys=True))
    return 0


def _resume(args: argparse.Namespace) -> int:
    run_dir, config, record = _load(args)
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        tokens = store.total_tokens(record.id)
    RunBudget(config, record.created_at, tokens).check()
    _log(run_dir, "run_resumed", run_id=record.id, tokens_used=tokens)
    print(record.id)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weevil")
    parser.add_argument("--workspace", type=Path, default=Path(".weevil"))
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("new", help="create an investigation")
    new.add_argument("ecosystem", choices=[item.value for item in Ecosystem])
    new.add_argument("package")
    new.add_argument("version")
    new.add_argument("--max-seconds", type=int, default=3600)
    new.add_argument("--max-tokens", type=int, default=250_000)
    new.add_argument("--max-artifact-bytes", type=int, default=100_000_000)
    status = commands.add_parser("status", help="show run metadata")
    status.add_argument("run_id")
    resume = commands.add_parser("resume", help="verify a run can continue")
    resume.add_argument("run_id")
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            return _new(args)
        if args.command == "status":
            return _status(args)
        return _resume(args)
    except (ValueError, OSError, BudgetExceeded) as exc:
        print(f"weevil: {exc}", file=sys.stderr)
        return 2
