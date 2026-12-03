"""Locked synthetic benchmark runner and explicit denominator-aware scorer."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import shutil
import sqlite3
import tempfile
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .agent_runtime import AgentClaim, AgentRuntime, ModelReply
from .agent_tools import EvidenceTools
from .archive import extract_archive
from .benchmark_cases import CASES, BenchmarkCase, build_case
from .budget import RunBudget
from .config import RunConfig
from .evaluation import evaluate_mode
from .manifest import write_manifest
from .models import Artifact, ArtifactKind, Ecosystem, Investigation, InvestigationState
from .npm_scenarios import run_npm_scenarios
from .pypi_scenarios import run_pypi_scenarios
from .replay import freeze_replay, verify_replay
from .signals import record_static_signals, scan_static_signals
from .storage import BlobStore, EvidenceStore
from .worker import DockerWorker, WorkerLimits, resolve_image_id

_HASHES = {
    "npm-decoy-postinstall": "18adeb9b2bcca5533b68d4ed43baa7c796d346e09f575a90a7cfa87bcea414c5",
    "pypi-decoy-import": "ac7c8eab4a13c06ed715ec3ac2aab729b5b97461c78bd095d1e53945cdd45c1e",
    "npm-benign-postinstall": "140cf76525ef31be5f406600b35577e90b532f1e02711605a858e7116648d218",
    "pypi-benign-import": "e4ce70899e18fa25441ea43b729294d8e43df2dbfb3f5ad6fd1b5cb22f00e94d",
}


class ScriptedEvidenceModel:
    """Evidence-only smoke-test model; no label or case ID is shown to it."""

    async def respond(self, role: str, messages: tuple[dict[str, object], ...],
                      schemas: tuple[dict[str, object], ...]) -> ModelReply:
        events: list[dict[str, Any]] = []
        facts: list[dict[str, Any]] = []
        posts: list[dict[str, Any]] = []
        for message in messages:
            result = message.get("result")
            if isinstance(result, dict) and isinstance(result.get("items"), list):
                for item in result["items"]:
                    if isinstance(item, dict) and "operation" in item:
                        events.append(item)
                    elif isinstance(item, dict) and "kind" in item:
                        facts.append(item)
            items = message.get("items")
            if message.get("kind") == "posts" and isinstance(items, list):
                posts.extend(item for item in items if isinstance(item, dict))
        claims: tuple[AgentClaim, ...] = ()
        decoys = [item for item in events if item.get("operation") == "decoy_exfiltration"]
        if role in {"diff", "provenance", "single"}:
            if decoys:
                claims = (AgentClaim("Observed synthetic decoy transfer",
                                     (str(decoys[0]["id"]),)),)
            elif facts:
                claims = (AgentClaim("Static behavior needs review",
                                     (str(facts[0]["id"]),)),)
        elif role == "skeptic" and posts:
            parent = posts[0]
            ids = parent.get("evidence_ids", [])
            if ids:
                claims = (AgentClaim("Check alternative explanations",
                                     (str(ids[0]),), str(parent["id"])),)
        tokens_in = max(1, len(json.dumps(messages, sort_keys=True)) // 4)
        tokens_out = max(1, len(json.dumps([asdict(item) for item in claims])) // 4)
        return ModelReply(claims, model="scripted-evidence-v1", tokens_in=tokens_in,
                          tokens_out=tokens_out)


def _wilson(successes: int, count: int) -> list[float] | None:
    if count == 0:
        return None
    z = 1.959963984540054
    p = successes / count
    denominator = 1 + z * z / count
    center = (p + z * z / (2 * count)) / denominator
    margin = z * math.sqrt(p * (1 - p) / count + z * z / (4 * count * count)) / denominator
    return [round(max(0, center - margin), 4), round(min(1, center + margin), 4)]


def score_predictions(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ids = [str(item["case_id"]) for item in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate benchmark case")
    matrix = {"tp": 0, "fp": 0, "tn": 0, "fn": 0, "abstain": 0}
    for row in rows:
        label = row["label"]
        prediction = row["positive"]
        if label not in ("positive", "negative") or prediction not in (True, False, None):
            raise ValueError("invalid benchmark label or prediction")
        if prediction is None:
            matrix["abstain"] += 1
        elif label == "positive":
            matrix["tp" if prediction else "fn"] += 1
        else:
            matrix["fp" if prediction else "tn"] += 1
    positive_count = matrix["tp"] + matrix["fn"]
    negative_count = matrix["fp"] + matrix["tn"]
    precision_count = matrix["tp"] + matrix["fp"]
    return {**matrix, "total": len(rows), "evaluated": len(rows) - matrix["abstain"],
            "recall": matrix["tp"] / positive_count if positive_count else None,
            "false_positive_rate": matrix["fp"] / negative_count if negative_count else None,
            "precision": matrix["tp"] / precision_count if precision_count else None,
            "recall_wilson95": _wilson(matrix["tp"], positive_count),
            "false_positive_rate_wilson95": _wilson(matrix["fp"], negative_count)}


def _prepare_case(case: BenchmarkCase, root: Path, config: RunConfig,
                  worker: DockerWorker) -> tuple[Path, str]:
    run_dir = root / case.id / "base"
    run_dir.mkdir(parents=True)
    archive = build_case(case, run_dir / "generated")
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    if sha != _HASHES[case.id]:
        raise ValueError(f"fixture hash mismatch: {case.id}")
    blobs = BlobStore(run_dir / "blobs")
    with archive.open("rb") as stream:
        copied_sha, size = blobs.import_stream(stream, max_bytes=config.max_artifact_bytes)
    kind = ArtifactKind.NPM_TARBALL if case.ecosystem == Ecosystem.NPM else ArtifactKind.PYPI_WHEEL
    artifact = Artifact(copied_sha, case.ecosystem, case.package, case.version,
                        kind, case.filename, size, archive.resolve().as_uri(), time.time())
    (run_dir / "config.json").write_text(config.to_json())
    write_manifest(run_dir / "manifest.json", {
        "schema_version": 1, "ecosystem": case.ecosystem.value,
        "package": case.package, "version": case.version,
        "target_artifacts": [artifact.to_dict()], "baselines": [],
        "config_sha256": config.sha256, "source": "synthetic_fixture",
    })
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        now = time.time()
        store.add_investigation(Investigation(case.id, case.ecosystem, case.package,
                                            case.version, InvestigationState.ACQUIRED,
                                            config.sha256, now, now))
        store.add_artifact(artifact)
        with tempfile.TemporaryDirectory() as scratch:
            source = Path(scratch) / "source"
            extract_archive(archive, source, kind)
            facts = scan_static_signals(source, case.ecosystem, case.id, sha)
        record_static_signals(store, facts)
        write_manifest(run_dir / "static.json", {
            "schema_version": 1, "investigation_id": case.id,
            "artifacts": [{"artifact_sha256": sha, "comparisons": []}],
            "facts": [item.to_dict() for item in facts],
        })
        if case.ecosystem == Ecosystem.NPM:
            npm_results = run_npm_scenarios(run_dir, case.id, artifact, (), blobs, store,
                                            worker, modes=("install",))
            experiment_id = npm_results[0].experiment_id if len(npm_results) == 1 else None
            completed = len(npm_results) == 1 and npm_results[0].status.value == "completed"
        else:
            pypi_results = run_pypi_scenarios(run_dir, case.id, (artifact,), blobs, store,
                                              worker, module=case.module or "",
                                              modes=("import",))
            experiment_id = pypi_results[0].experiment_id if len(pypi_results) == 1 else None
            completed = len(pypi_results) == 1 and pypi_results[0].status.value == "completed"
        if experiment_id is None or not completed:
            raise ValueError(f"fixture scenario failed: {case.id}")
        store.set_investigation_state(case.id, InvestigationState.EXPERIMENTS_RUN)
        freeze_replay(run_dir, case.id, store)
        operations = [event.operation for event in store.list_events(experiment_id)]
        if ("decoy_exfiltration" in operations) != (case.label == "positive"):
            raise ValueError(f"fixture observed behavior disagrees with label: {case.id}")
    return run_dir, sha


def _copy_evidence(source: Path, target: Path) -> None:
    target.mkdir(parents=True)
    source_db = sqlite3.connect(source / "evidence.sqlite3")
    target_db = sqlite3.connect(target / "evidence.sqlite3")
    try:
        source_db.backup(target_db)
    finally:
        source_db.close()
        target_db.close()
    for name in ("static.json", "manifest.json", "config.json"):
        shutil.copyfile(source / name, target / name)
    shutil.copytree(source / "blobs", target / "blobs")


def _benchmark_report(rows: list[dict[str, Any]], config: RunConfig) -> dict[str, Any]:
    metrics = {mode: score_predictions([
        {"case_id": row["case_id"], "label": row["label"],
         "positive": row["predictions"][mode]["positive"]} for row in rows
    ]) for mode in ("static", "single", "multi")}
    return {"schema_version": 1, "benchmark": "synthetic-v1",
            "model": "scripted-evidence-v1", "case_count": len(rows),
            "planned_case_count": len(CASES),
            "complete": len(rows) == len(CASES) and all("error" not in row for row in rows),
            "budget": json.loads(config.to_json()), "cases": rows, "metrics": metrics,
            "limitations": [
                "Four authored cases are a pipeline smoke test, not a real-world "
                "malware benchmark.",
                "Scripted model tokens are character-based estimates, not "
                "provider billing tokens.",
                "No inference about multi-agent benefit is supported by this sample.",
            ]}


def run_benchmark(output_dir: Path, *, npm_image: str = "weevil-worker:local",
                  pypi_image: str = "weevil-python-worker:local",
                  resume: bool = False) -> dict[str, Any]:
    """Execute four locked local cases, then score three modes on cloned evidence."""
    if output_dir.exists() and not resume:
        raise ValueError("benchmark output directory already exists; use --resume")
    if resume and not output_dir.is_dir():
        raise ValueError("benchmark output directory does not exist")
    output_dir.mkdir(parents=True, exist_ok=True)
    config = RunConfig(max_seconds=300, max_tokens=25_000, max_artifact_bytes=1_000_000)
    images = {Ecosystem.NPM: resolve_image_id(npm_image),
              Ecosystem.PYPI: resolve_image_id(pypi_image)}
    previous_path = output_dir / "results.json"
    previous = json.loads(previous_path.read_text()) if resume and previous_path.exists() else {}
    old_rows = {row["case_id"]: row for row in previous.get("cases", [])}
    rows: list[dict[str, Any]] = []
    for case in CASES:
        old = old_rows.get(case.id)
        case_dir = output_dir / case.id
        if old is not None and "error" not in old:
            if (old.get("artifact_sha256") == _HASHES[case.id]
                    and old.get("worker_image_id") == images[case.ecosystem]):
                verify_replay(case_dir / "base", case.id)
                rows.append(old)
                continue
        if case_dir.exists():
            if case_dir.is_symlink() or case_dir.resolve().parent != output_dir.resolve():
                raise ValueError("unsafe benchmark case directory")
            shutil.rmtree(case_dir)
        try:
            worker = DockerWorker(images[case.ecosystem], WorkerLimits(timeout_seconds=40))
            base, sha = _prepare_case(case, output_dir, config, worker)
            predictions = {}
            for mode in ("static", "single", "multi"):
                mode_dir = output_dir / case.id / mode
                _copy_evidence(base, mode_dir)
                with EvidenceStore(mode_dir / "evidence.sqlite3") as store:
                    now = time.time()
                    runtime = AgentRuntime(case.id, store,
                                           EvidenceTools(mode_dir, case.id, store),
                                           ScriptedEvidenceModel(), RunBudget(config, now))
                    prediction = asyncio.run(evaluate_mode(mode, runtime))
                    predictions[mode] = asdict(prediction)
            row = {"case_id": case.id, "label": case.label,
                   "ecosystem": case.ecosystem.value, "artifact_sha256": sha,
                   "worker_image_id": images[case.ecosystem],
                   "replay_bundle_sha256": hashlib.sha256(
                       (base / "replay_bundle.json").read_bytes()
                   ).hexdigest(), "predictions": predictions}
        except (OSError, ValueError, RuntimeError) as exc:
            row = {"case_id": case.id, "label": case.label,
                   "ecosystem": case.ecosystem.value,
                   "artifact_sha256": _HASHES[case.id],
                   "worker_image_id": images[case.ecosystem],
                   "error": str(exc)[:500],
                   "predictions": {mode: {"positive": None, "reason": "case failed"}
                                   for mode in ("static", "single", "multi")}}
        rows.append(row)
        write_manifest(previous_path, _benchmark_report(rows, config))
    report = _benchmark_report(rows, config)
    write_manifest(previous_path, report)
    return report
