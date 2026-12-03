"""Offline PyPI build, import, and console-script worker scenarios."""

from __future__ import annotations

import configparser
import hashlib
import math
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path

from .budget import BudgetExceeded, RunBudget
from .manifest import write_manifest
from .models import Artifact, ArtifactKind, Ecosystem, Experiment, ExperimentStatus
from .storage import BlobStore, EvidenceStore
from .trace import run_traced
from .worker import DockerWorker

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")
_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")


@dataclass(frozen=True, slots=True)
class PypiScenarioResult:
    experiment_id: str
    scenario: str
    status: ExperimentStatus
    replay_path: Path
    event_count: int


def _copy_artifact(artifact: Artifact, blobs: BlobStore, input_dir: Path) -> str:
    if artifact.ecosystem != Ecosystem.PYPI or artifact.kind not in (
        ArtifactKind.PYPI_WHEEL, ArtifactKind.PYPI_SDIST
    ):
        raise ValueError("PyPI scenario requires wheel or sdist artifacts")
    if _SAFE_NAME.fullmatch(artifact.filename) is None:
        raise ValueError("unsafe PyPI artifact filename")
    if not blobs.verify(artifact.sha256):
        raise ValueError(f"artifact blob failed verification: {artifact.sha256}")
    destination = input_dir / artifact.filename
    if destination.exists():
        raise ValueError("duplicate PyPI artifact filename")
    shutil.copyfile(blobs.path_for(artifact.sha256), destination)
    with destination.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != artifact.sha256:
            raise ValueError("PyPI artifact changed during bundling")
    destination.chmod(0o644)
    return destination.name


def _console_entries(wheel_path: Path) -> tuple[str, ...]:
    try:
        with zipfile.ZipFile(wheel_path) as archive:
            candidates = [info for info in archive.infolist()
                          if info.filename.endswith(".dist-info/entry_points.txt")]
            if len(candidates) != 1:
                return ()
            if candidates[0].file_size > 16_384:
                raise ValueError("wheel entry point metadata exceeds view limit")
            parser = configparser.RawConfigParser()
            parser.read_string(archive.read(candidates[0]).decode("utf-8"))
            if not parser.has_section("console_scripts"):
                return ()
            return tuple(sorted(name for name, _ in parser.items("console_scripts")
                                if _SAFE_NAME.fullmatch(name)))
    except (zipfile.BadZipFile, UnicodeDecodeError, configparser.Error) as exc:
        raise ValueError("invalid wheel entry point metadata") from exc


def run_pypi_scenarios(
    run_dir: Path, investigation_id: str, artifacts: tuple[Artifact, ...],
    blobs: BlobStore, store: EvidenceStore, worker: DockerWorker,
    *, module: str, console: str | None = None, budget: RunBudget | None = None,
    modes: tuple[str, ...] | None = None,
) -> tuple[PypiScenarioResult, ...]:
    """Run selected distribution paths; missing paths remain absent, never benign."""
    if _MODULE.fullmatch(module) is None:
        raise ValueError("module must be a dotted Python identifier")
    if console is not None and _SAFE_NAME.fullmatch(console) is None:
        raise ValueError("unsafe console script name")
    wheel = next((item for item in artifacts if item.kind == ArtifactKind.PYPI_WHEEL), None)
    sdist = next((item for item in artifacts if item.kind == ArtifactKind.PYPI_SDIST), None)
    if wheel is None and sdist is None:
        raise ValueError("release has no wheel or source distribution")
    run_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pypi-input-", dir=run_dir) as temporary:
        input_dir = Path(temporary) / "input"
        input_dir.mkdir(mode=0o755)
        selected = tuple(item for item in (wheel, sdist) if item is not None)
        names = {item.sha256: _copy_artifact(item, blobs, input_dir) for item in selected}
        input_dir.chmod(0o755)
        entries = _console_entries(input_dir / names[wheel.sha256]) if wheel else ()
        if console is not None and console not in entries:
            raise ValueError("requested console script is absent from wheel")
        chosen_console = console or (entries[0] if entries else None)
        planned: list[tuple[str, Artifact, str]] = []
        if sdist is not None:
            planned.append(("build", sdist, ""))
            if wheel is None:
                planned.append(("build_import", sdist, ""))
        if wheel is not None:
            planned.append(("import", wheel, ""))
            if chosen_console is not None:
                planned.append(("cli", wheel, chosen_console))
        if modes is not None:
            if not modes or len(set(modes)) != len(modes) or set(modes) - {
                "build", "build_import", "import", "cli",
            }:
                raise ValueError("invalid PyPI scenario selection")
            available = {mode for mode, _, _ in planned}
            if set(modes) - available:
                raise ValueError("requested PyPI scenario is unavailable")
            planned = [item for item in planned if item[0] in modes]
        results: list[PypiScenarioResult] = []
        for mode, artifact, entry in planned:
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
            command = ("/usr/local/bin/weevil-pypi-scenario", mode,
                       names[artifact.sha256], module, entry or "-")
            output_dir = run_dir / "experiments" / experiment_id
            created = time.time()
            traced = run_traced(active_worker, input_dir, output_dir, command, experiment_id)
            status = (ExperimentStatus.TIMED_OUT if traced.worker.timed_out
                      else ExperimentStatus.COMPLETED if traced.worker.exit_code == 0
                      else ExperimentStatus.FAILED)
            experiment = Experiment(experiment_id, investigation_id, "pypi_" + mode,
                                    worker.image_id, artifact.sha256, status,
                                    created, time.time(), traced.worker.exit_code)
            store.add_experiment(experiment)
            for event in traced.events:
                store.add_event(event)
            (output_dir / "stdout.txt").write_text(traced.worker.stdout, encoding="utf-8")
            (output_dir / "stderr.txt").write_text(traced.worker.stderr, encoding="utf-8")
            replay = output_dir / "replay.json"
            write_manifest(replay, {
                "schema_version": 1, "experiment_id": experiment_id,
                "scenario": experiment.scenario, "status": status.value,
                "image_id": worker.image_id, "command": list(command),
                "artifact": artifact.to_dict(), "module": module, "console": entry or None,
                "exit_code": traced.worker.exit_code, "timed_out": traced.worker.timed_out,
                "trace_sha256": traced.trace_sha256,
                "sink_sha256": hashlib.sha256(traced.sink_path.read_bytes()).hexdigest(),
                "decoy_sha256": traced.decoy_sha256,
                "event_count": len(traced.events), "sink_request_count": len(traced.sink_requests),
                "trace_path": str(traced.trace_path.relative_to(run_dir)),
                "output_truncated": traced.worker.output_truncated,
            })
            results.append(PypiScenarioResult(experiment_id, experiment.scenario,
                                              status, replay, len(traced.events)))
        return tuple(results)
