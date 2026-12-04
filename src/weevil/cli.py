"""Run creation and inspection commands."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
import uuid
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .acquire import AcquisitionError
from .agent_runtime import AgentRuntime
from .agent_tools import EvidenceTools
from .archive import ArchiveError, extract_archive
from .benchmark import run_benchmark
from .budget import BudgetExceeded, RunBudget
from .config import RunConfig
from .diff import compare_trees
from .experiment_agent import WorkerExperimentDispatcher
from .manifest import acquire_local, acquire_release_set, write_manifest
from .model_http import OpenAIChatModel
from .models import Artifact, Ecosystem, Investigation, InvestigationState
from .npm import fetch_npm
from .npm_scenarios import run_npm_scenarios
from .npm_trace import trace_npm_lifecycle
from .orchestrator import run_harness
from .presentation import terminal_summary, write_html_report
from .pypi_scenarios import run_pypi_scenarios
from .python_trace import trace_python_distribution
from .replay import freeze_replay, verify_replay
from .report import build_report, write_report
from .signals import record_static_signals, scan_static_signals
from .storage import BlobStore, EvidenceStore
from .worker import DockerWorker, WorkerLimits, WorkerUnavailable, resolve_image_id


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


def _acquire(args: argparse.Namespace) -> int:
    run_dir, config, record = _load(args)
    manifest_path = run_dir / "manifest.json"
    if manifest_path.exists():
        raise ValueError("run already has an acquisition manifest")
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        budget = RunBudget(config, record.created_at, store.total_tokens(record.id))
        budget.check()
        blobs = BlobStore(run_dir / "blobs")
        if args.local_file is not None:
            manifest = acquire_local(record.ecosystem, record.package, record.version,
                                     args.local_file, blobs, store,
                                     max_bytes=config.max_artifact_bytes)
        else:
            manifest = acquire_release_set(
                record.ecosystem, record.package, record.version, blobs, store,
                max_bytes=config.max_artifact_bytes, baseline_count=args.baselines,
                error_log=run_dir / "events.jsonl",
            )
        budget.check()
        manifest["config_sha256"] = config.sha256
        write_manifest(manifest_path, manifest)
        store.set_investigation_state(record.id, InvestigationState.ACQUIRED)
    _log(run_dir, "run_acquired", run_id=record.id,
         artifacts=len(manifest["target_artifacts"]), baselines=len(manifest["baselines"]))
    print(manifest_path)
    return 0


def _analyze(args: argparse.Namespace) -> int:
    run_dir, config, record = _load(args)
    report_path = run_dir / "static.json"
    if report_path.exists():
        raise ValueError("run already has a static report")
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    blobs = BlobStore(run_dir / "blobs")
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        budget = RunBudget(config, record.created_at, store.total_tokens(record.id))
        budget.check()
        results: list[dict[str, object]] = []
        with tempfile.TemporaryDirectory(prefix="static-", dir=run_dir) as temporary:
            scratch = Path(temporary)
            for index, raw in enumerate(manifest["target_artifacts"]):
                artifact = Artifact.from_json(json.dumps(raw))
                if not blobs.verify(artifact.sha256):
                    raise ValueError(f"target blob failed verification: {artifact.sha256}")
                target_dir = scratch / f"target-{index}"
                extract_archive(blobs.path_for(artifact.sha256), target_dir, artifact.kind)
                if artifact.ecosystem == Ecosystem.NPM:
                    trace = trace_npm_lifecycle(target_dir).to_dict()
                else:
                    trace = trace_python_distribution(target_dir, artifact.kind).to_dict()
                facts = scan_static_signals(target_dir, artifact.ecosystem,
                                            record.id, artifact.sha256)
                record_static_signals(store, facts)
                comparisons: list[dict[str, object]] = []
                for baseline in manifest["baselines"]:
                    for baseline_raw in baseline["artifacts"]:
                        older = Artifact.from_json(json.dumps(baseline_raw))
                        if older.kind != artifact.kind:
                            continue
                        if not blobs.verify(older.sha256):
                            raise ValueError(f"baseline blob failed verification: {older.sha256}")
                        baseline_dir = scratch / f"baseline-{index}-{len(comparisons)}"
                        extract_archive(blobs.path_for(older.sha256), baseline_dir, older.kind)
                        comparisons.append({
                            "version": baseline["version"], "sha256": older.sha256,
                            "diff": compare_trees(baseline_dir, target_dir).to_dict(),
                        })
                results.append({"artifact_sha256": artifact.sha256, "trace": trace,
                                "fact_ids": [fact.id for fact in facts],
                                "comparisons": comparisons})
        budget.check()
        all_facts = store.list_facts(record.id)
        report = {"schema_version": 1, "investigation_id": record.id,
                  "config_sha256": config.sha256, "artifacts": results,
                  "facts": [fact.to_dict() for fact in all_facts]}
        write_manifest(report_path, report)
        store.set_investigation_state(record.id, InvestigationState.STATICALLY_ANALYZED)
    _log(run_dir, "run_statically_analyzed", run_id=record.id, facts=len(all_facts))
    print(report_path)
    return 0


def _run_npm(args: argparse.Namespace) -> int:
    run_dir, config, record = _load(args)
    if record.ecosystem != Ecosystem.NPM:
        raise ValueError("npm scenarios require an npm investigation")
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    target = Artifact.from_json(json.dumps(manifest["target_artifacts"][0]))
    image_id = resolve_image_id(args.image)
    worker = DockerWorker(image_id, WorkerLimits(timeout_seconds=args.timeout))
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        budget = RunBudget(config, record.created_at, store.total_tokens(record.id))
        budget.check()
        blobs = BlobStore(run_dir / "blobs")
        dependencies = []
        for specifier in args.dependency:
            name, separator, version = specifier.rpartition("@")
            if not separator or not name or not version:
                raise ValueError("dependency must be name@exact-version")
            dependencies.append(fetch_npm(
                name, version, blobs, store, max_bytes=config.max_artifact_bytes,
                error_log=run_dir / "events.jsonl",
            ))
        results = run_npm_scenarios(
            run_dir, record.id, target, tuple(dependencies), blobs, store, worker,
            budget=budget,
        )
        state = (InvestigationState.EXPERIMENTS_RUN
                 if len(results) == 2 and all(item.status.value == "completed" for item in results)
                 else InvestigationState.PARTIAL)
        store.set_investigation_state(record.id, state)
    summary = [{"experiment_id": item.experiment_id, "scenario": item.scenario,
                "status": item.status.value, "event_count": item.event_count,
                "replay": str(item.replay_path)} for item in results]
    _log(run_dir, "npm_scenarios_completed", run_id=record.id, scenarios=summary)
    print(json.dumps(summary, sort_keys=True))
    return 0


def _run_pypi(args: argparse.Namespace) -> int:
    run_dir, config, record = _load(args)
    if record.ecosystem != Ecosystem.PYPI:
        raise ValueError("PyPI scenarios require a PyPI investigation")
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    artifacts = tuple(Artifact.from_json(json.dumps(raw))
                      for raw in manifest["target_artifacts"])
    worker = DockerWorker(resolve_image_id(args.image),
                          WorkerLimits(timeout_seconds=args.timeout))
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        budget = RunBudget(config, record.created_at, store.total_tokens(record.id))
        budget.check()
        results = run_pypi_scenarios(
            run_dir, record.id, artifacts, BlobStore(run_dir / "blobs"), store,
            worker, module=args.module, console=args.console, budget=budget,
        )
        expected = sum(item.kind.value == "pypi_sdist" for item in artifacts)
        expected += sum(item.kind.value == "pypi_wheel" for item in artifacts)
        expected += int(any(item.kind.value == "pypi_wheel" for item in artifacts)
                        and args.console is not None)
        if not any(item.kind.value == "pypi_wheel" for item in artifacts):
            expected += 1
        state = (InvestigationState.EXPERIMENTS_RUN
                 if len(results) >= expected and all(item.status.value == "completed"
                                                     for item in results)
                 else InvestigationState.PARTIAL)
        store.set_investigation_state(record.id, state)
    summary = [{"experiment_id": item.experiment_id, "scenario": item.scenario,
                "status": item.status.value, "event_count": item.event_count,
                "replay": str(item.replay_path)} for item in results]
    _log(run_dir, "pypi_scenarios_completed", run_id=record.id, scenarios=summary)
    print(json.dumps(summary, sort_keys=True))
    return 0


def _freeze_replay(args: argparse.Namespace) -> int:
    run_dir, _, record = _load(args)
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        path = freeze_replay(run_dir, record.id, store)
    print(path)
    return 0


def _replay(args: argparse.Namespace) -> int:
    run_dir, config, record = _load(args)
    bundle = verify_replay(run_dir, record.id)
    selected = next((item for item in bundle["experiments"]
                     if item["id"] == args.experiment_id), None)
    if selected is None:
        raise ValueError("experiment is not in the frozen replay bundle")
    original = json.loads((run_dir / "experiments" / args.experiment_id / "replay.json")
                          .read_text(encoding="utf-8"))
    worker = DockerWorker(selected["image_id"], WorkerLimits(timeout_seconds=args.timeout))
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        budget = RunBudget(config, time.time(), 0)
        budget.check()
        blobs = BlobStore(run_dir / "blobs")
        if record.ecosystem == Ecosystem.NPM:
            target = Artifact.from_json(json.dumps(original["target"]))
            dependencies = tuple(Artifact.from_json(json.dumps(raw))
                                 for raw in original["dependencies"])
            npm_results = run_npm_scenarios(
                run_dir, record.id, target, dependencies, blobs, store, worker,
                budget=budget, modes=(selected["scenario"].removeprefix("npm_"),),
            )
            if len(npm_results) != 1:
                raise ValueError("replay did not run exactly one scenario")
            replayed_id = npm_results[0].experiment_id
            replayed_scenario = npm_results[0].scenario
            replayed_status = npm_results[0].status.value
        else:
            artifacts = (Artifact.from_json(json.dumps(original["artifact"])),)
            pypi_results = run_pypi_scenarios(
                run_dir, record.id, artifacts, blobs, store, worker,
                module=original["module"], console=original.get("console"),
                budget=budget, modes=(selected["scenario"].removeprefix("pypi_"),),
            )
            if len(pypi_results) != 1:
                raise ValueError("replay did not run exactly one scenario")
            replayed_id = pypi_results[0].experiment_id
            replayed_scenario = pypi_results[0].scenario
            replayed_status = pypi_results[0].status.value
    print(json.dumps({"original_experiment_id": args.experiment_id,
                      "replay_experiment_id": replayed_id,
                      "scenario": replayed_scenario, "status": replayed_status,
                      "same_status": replayed_status == original["status"]},
                     sort_keys=True))
    return 0


def _report_json(args: argparse.Namespace) -> int:
    run_dir, _, record = _load(args)
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        path = write_report(run_dir, record.id, store)
    print(path)
    return 0


def _report_html(args: argparse.Namespace) -> int:
    run_dir, _, record = _load(args)
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        report_path = write_report(run_dir, record.id, store)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    path = write_html_report(run_dir / "report.html", report)
    print(path)
    return 0


def _summary(args: argparse.Namespace) -> int:
    run_dir, _, record = _load(args)
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        report = build_report(run_dir, record.id, store)
    print(terminal_summary(report))
    return 0


def _run_agents(args: argparse.Namespace) -> int:
    run_dir, config, record = _load(args)
    image_id = resolve_image_id(args.image or (
        "weevil-worker:local" if record.ecosystem == Ecosystem.NPM
        else "weevil-python-worker:local"
    ))
    model = OpenAIChatModel(args.model, api_key_env=args.api_key_env,
                            endpoint=args.api_endpoint, timeout_seconds=args.api_timeout,
                            input_usd_per_million=args.input_usd_per_million,
                            output_usd_per_million=args.output_usd_per_million)
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        budget = RunBudget(config, time.time(), store.total_tokens(record.id))
        runtime = AgentRuntime(record.id, store, EvidenceTools(run_dir, record.id, store),
                               model, budget)
        dispatcher = WorkerExperimentDispatcher(
            runtime, DockerWorker(image_id, WorkerLimits(timeout_seconds=args.worker_timeout))
        )
        result = asyncio.run(run_harness(runtime, dispatcher))
    print(json.dumps({"state": result.state.value, "reason": result.reason,
                      "posts": list(result.post_ids),
                      "experiments": list(result.experiment_ids)}, sort_keys=True))
    return 0


def _benchmark(args: argparse.Namespace) -> int:
    result = run_benchmark(args.output_dir, npm_image=args.npm_image,
                           pypi_image=args.pypi_image, resume=args.resume)
    print(json.dumps({"output": str(args.output_dir / "results.json"),
                      "metrics": result["metrics"]}, sort_keys=True))
    return 0 if result["complete"] else 3


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="weevil")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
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
    acquire = commands.add_parser("acquire", help="pin release artifacts and baselines")
    acquire.add_argument("run_id")
    acquire.add_argument("--baselines", type=int, default=5)
    acquire.add_argument("--local-file", type=Path)
    analyze = commands.add_parser("analyze", help="extract and inspect acquired source")
    analyze.add_argument("run_id")
    npm_run = commands.add_parser("run-npm", help="run offline npm scenarios in Docker")
    npm_run.add_argument("run_id")
    npm_run.add_argument("--image", default="weevil-worker:local")
    npm_run.add_argument("--timeout", type=int, default=90)
    npm_run.add_argument("--dependency", action="append", default=[])
    pypi_run = commands.add_parser("run-pypi", help="run offline PyPI scenarios in Docker")
    pypi_run.add_argument("run_id")
    pypi_run.add_argument("--module", required=True)
    pypi_run.add_argument("--console")
    pypi_run.add_argument("--image", default="weevil-python-worker:local")
    pypi_run.add_argument("--timeout", type=int, default=90)
    frozen = commands.add_parser("freeze-replay", help="pin replay inputs and traces")
    frozen.add_argument("run_id")
    replay = commands.add_parser("replay", help="rerun one frozen experiment")
    replay.add_argument("run_id")
    replay.add_argument("experiment_id")
    replay.add_argument("--timeout", type=int, default=90)
    json_report = commands.add_parser("report-json", help="write evidence-linked JSON report")
    json_report.add_argument("run_id")
    html_report = commands.add_parser("report-html", help="write analyst HTML report")
    html_report.add_argument("run_id")
    summary = commands.add_parser("summary", help="show concise investigation result")
    summary.add_argument("run_id")
    agents = commands.add_parser("run-agents", help="run live evidence-cited model agents")
    agents.add_argument("run_id")
    agents.add_argument("--model", required=True)
    agents.add_argument("--api-key-env", default="OPENAI_API_KEY")
    agents.add_argument("--api-endpoint", default="https://api.openai.com/v1/chat/completions")
    agents.add_argument("--api-timeout", type=int, default=60)
    agents.add_argument("--input-usd-per-million", type=float, default=0.0)
    agents.add_argument("--output-usd-per-million", type=float, default=0.0)
    agents.add_argument("--image")
    agents.add_argument("--worker-timeout", type=int, default=90)
    benchmark = commands.add_parser("benchmark", help="run locked synthetic benchmark")
    benchmark.add_argument("--output-dir", type=Path,
                           default=Path(".weevil") / "benchmark")
    benchmark.add_argument("--npm-image", default="weevil-worker:local")
    benchmark.add_argument("--pypi-image", default="weevil-python-worker:local")
    benchmark.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            return _new(args)
        if args.command == "status":
            return _status(args)
        if args.command == "acquire":
            return _acquire(args)
        if args.command == "analyze":
            return _analyze(args)
        if args.command == "run-npm":
            return _run_npm(args)
        if args.command == "run-pypi":
            return _run_pypi(args)
        if args.command == "freeze-replay":
            return _freeze_replay(args)
        if args.command == "replay":
            return _replay(args)
        if args.command == "report-json":
            return _report_json(args)
        if args.command == "report-html":
            return _report_html(args)
        if args.command == "summary":
            return _summary(args)
        if args.command == "run-agents":
            return _run_agents(args)
        if args.command == "benchmark":
            return _benchmark(args)
        return _resume(args)
    except (ValueError, OSError, BudgetExceeded, AcquisitionError, ArchiveError,
            WorkerUnavailable) as exc:
        print(f"weevil: {exc}", file=sys.stderr)
        return 2
