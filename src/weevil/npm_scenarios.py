"""Replayable offline npm install and import experiments."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from .archive import extract_archive
from .budget import BudgetExceeded, RunBudget
from .manifest import write_manifest
from .models import Artifact, ArtifactKind, Ecosystem, Experiment, ExperimentStatus
from .storage import BlobStore, EvidenceStore
from .trace import TracedResult, run_traced
from .worker import DockerWorker


@dataclass(frozen=True, slots=True)
class NpmScenarioResult:
    experiment_id: str
    scenario: str
    status: ExperimentStatus
    trace_path: Path
    replay_path: Path
    event_count: int


def _verified_archive(artifact: Artifact, blobs: BlobStore, expected: str) -> Path:
    if artifact.ecosystem != Ecosystem.NPM or artifact.kind != ArtifactKind.NPM_TARBALL:
        raise ValueError("npm scenario requires npm tarball artifacts")
    if artifact.package != expected:
        raise ValueError("artifact package does not match requested dependency")
    if not blobs.verify(artifact.sha256):
        raise ValueError(f"artifact blob failed verification: {artifact.sha256}")
    return blobs.path_for(artifact.sha256)


def _check_package_json(archive: Path, artifact: Artifact, scratch: Path) -> None:
    extracted = scratch / ("check-" + artifact.sha256)
    extract_archive(archive, extracted, artifact.kind)
    package_json = extracted / "package" / "package.json"
    if not package_json.is_file():
        raise ValueError(f"npm tarball has no package/package.json: {artifact.package}")
    value = json.loads(package_json.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("name") != artifact.package or (
        value.get("version") != artifact.version
    ):
        raise ValueError(f"npm tarball identity mismatch: {artifact.package}")


def _bundle(
    input_dir: Path, scratch: Path, target: Artifact, dependencies: tuple[Artifact, ...],
    blobs: BlobStore,
) -> dict[str, str]:
    artifacts = (target, *dependencies)
    if len({item.package for item in artifacts}) != len(artifacts):
        raise ValueError("duplicate npm package in prefetch set")
    mappings: dict[str, str] = {}
    for artifact in artifacts:
        archive = _verified_archive(artifact, blobs, artifact.package)
        _check_package_json(archive, artifact, scratch)
        name = artifact.sha256 + ".tgz"
        destination = input_dir / name
        shutil.copyfile(archive, destination)
        with destination.open("rb") as copied:
            if hashlib.file_digest(copied, "sha256").hexdigest() != artifact.sha256:
                raise ValueError("prefetched artifact changed during bundling")
        destination.chmod(0o644)
        mappings[artifact.package] = f"file:/input/{name}"
    project = {"name": "weevil-replay", "version": "1.0.0", "private": True,
               "dependencies": mappings}
    (input_dir / "project.json").write_text(json.dumps(project, sort_keys=True))
    (input_dir / "project.json").chmod(0o644)
    input_dir.chmod(0o755)
    return mappings


def _write_result(
    run_dir: Path, traced: TracedResult, experiment: Experiment,
    target: Artifact, dependencies: tuple[Artifact, ...], mappings: dict[str, str],
) -> Path:
    output = traced.trace_path.parent
    (output / "stdout.txt").write_text(traced.worker.stdout, encoding="utf-8")
    (output / "stderr.txt").write_text(traced.worker.stderr, encoding="utf-8")
    replay = {
        "schema_version": 1, "experiment_id": experiment.id,
        "scenario": experiment.scenario, "status": experiment.status.value,
        "image_id": traced.worker.image_id,
        "command": list(traced.worker.command),
        "target": target.to_dict(),
        "dependencies": [item.to_dict() for item in dependencies],
        "offline_dependency_map": mappings,
        "exit_code": traced.worker.exit_code,
        "timed_out": traced.worker.timed_out,
        "duration_seconds": traced.worker.duration_seconds,
        "output_truncated": traced.worker.output_truncated,
        "trace_sha256": traced.trace_sha256,
        "sink_sha256": hashlib.sha256(traced.sink_path.read_bytes()).hexdigest(),
        "decoy_sha256": traced.decoy_sha256,
        "event_count": len(traced.events),
        "sink_request_count": len(traced.sink_requests),
        "trace_path": str(traced.trace_path.relative_to(run_dir)),
    }
    path = output / "replay.json"
    write_manifest(path, replay)
    return path


def run_npm_scenarios(
    run_dir: Path, investigation_id: str, target: Artifact,
    dependencies: tuple[Artifact, ...], blobs: BlobStore, store: EvidenceStore,
    worker: DockerWorker, *, budget: RunBudget | None = None,
    modes: tuple[str, ...] = ("install", "import"),
) -> tuple[NpmScenarioResult, ...]:
    """Run each scenario in a fresh worker; never fetch dependencies inside it."""
    if not modes or len(set(modes)) != len(modes) or set(modes) - {"install", "import"}:
        raise ValueError("invalid npm scenario selection")
    run_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="npm-input-", dir=run_dir) as temporary:
        scratch = Path(temporary)
        input_dir = scratch / "input"
        input_dir.mkdir(mode=0o755)
        mappings = _bundle(input_dir, scratch, target, dependencies, blobs)
        results: list[NpmScenarioResult] = []
        for mode in modes:
            active_worker = worker
            if budget is not None:
                try:
                    budget.check()
                except BudgetExceeded:
                    break
                remaining = budget.config.max_seconds - (time.time() - budget.started_at)
                timeout = max(1, min(worker.limits.timeout_seconds, math.ceil(remaining)))
                active_worker = DockerWorker(
                    worker.image_id, replace(worker.limits, timeout_seconds=timeout)
                )
            experiment_id = "experiment-" + uuid.uuid4().hex
            command = ("/usr/local/bin/weevil-npm-scenario", mode, target.package)
            output = run_dir / "experiments" / experiment_id
            created = time.time()
            traced = run_traced(active_worker, input_dir, output, command, experiment_id)
            status = (
                ExperimentStatus.TIMED_OUT if traced.worker.timed_out
                else ExperimentStatus.COMPLETED if traced.worker.exit_code == 0
                else ExperimentStatus.FAILED
            )
            experiment = Experiment(
                experiment_id, investigation_id, "npm_" + mode,
                worker.image_id, target.sha256, status, created,
                time.time(), traced.worker.exit_code,
            )
            store.add_experiment(experiment)
            for event in traced.events:
                store.add_event(event)
            replay = _write_result(run_dir, traced, experiment, target, dependencies, mappings)
            results.append(NpmScenarioResult(
                experiment_id, experiment.scenario, status,
                traced.trace_path, replay, len(traced.events),
            ))
        return tuple(results)
