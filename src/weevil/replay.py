"""Freeze and verify exact inputs for a recorded worker experiment."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .config import RunConfig
from .manifest import write_manifest
from .models import Artifact
from .storage import BlobStore, EvidenceStore

_ID = re.compile(r"^experiment-[0-9a-f]{32}$")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def freeze_replay(run_dir: Path, investigation_id: str,
                  store: EvidenceStore) -> Path:
    """Snapshot artifact/image/scenario bytes without running a package."""
    manifest_path = run_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    config = RunConfig.from_json((run_dir / "config.json").read_text(encoding="utf-8"))
    if manifest.get("config_sha256") != config.sha256:
        raise ValueError("acquisition manifest configuration digest mismatch")
    artifacts = [Artifact.from_json(json.dumps(raw)) for raw in manifest["target_artifacts"]]
    for baseline in manifest["baselines"]:
        artifacts.extend(Artifact.from_json(json.dumps(raw)) for raw in baseline["artifacts"])
    blobs = BlobStore(run_dir / "blobs")
    if any(not blobs.verify(item.sha256) for item in artifacts):
        raise ValueError("artifact digest verification failed")
    experiments: list[dict[str, object]] = []
    for experiment in store.list_experiments(investigation_id):
        if _ID.fullmatch(experiment.id) is None:
            raise ValueError("invalid experiment id")
        directory = run_dir / "experiments" / experiment.id
        replay = directory / "replay.json"
        trace = directory / "trace.log"
        if any(not path.is_file() or path.is_symlink() for path in (replay, trace)):
            raise ValueError("experiment replay files are missing or linked")
        record = json.loads(replay.read_text(encoding="utf-8"))
        if (record.get("experiment_id") != experiment.id
                or record.get("scenario") != experiment.scenario
                or record.get("image_id") != experiment.image_digest
                or record.get("trace_sha256") != _digest(trace)):
            raise ValueError("experiment replay disagrees with stored evidence")
        experiments.append({"id": experiment.id, "scenario": experiment.scenario,
                            "artifact_sha256": experiment.artifact_sha256,
                            "image_id": experiment.image_digest,
                            "replay_sha256": _digest(replay),
                            "trace_sha256": _digest(trace),
                            "command": record["command"]})
    bundle: dict[str, Any] = {
        "schema_version": 1, "investigation_id": investigation_id,
        "config_sha256": manifest["config_sha256"],
        "manifest_sha256": _digest(manifest_path),
        "artifact_sha256": sorted({item.sha256 for item in artifacts}),
        "experiments": experiments,
    }
    path = run_dir / "replay_bundle.json"
    write_manifest(path, bundle)
    return path


def verify_replay(run_dir: Path, investigation_id: str) -> dict[str, Any]:
    """Reject changed acquisition, artifact, command, or trace inputs."""
    path = run_dir / "replay_bundle.json"
    bundle: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    if bundle.get("schema_version") != 1 or bundle.get("investigation_id") != investigation_id:
        raise ValueError("replay bundle identity mismatch")
    if _digest(run_dir / "manifest.json") != bundle["manifest_sha256"]:
        raise ValueError("acquisition manifest changed")
    config = RunConfig.from_json((run_dir / "config.json").read_text(encoding="utf-8"))
    if config.sha256 != bundle["config_sha256"]:
        raise ValueError("run configuration changed")
    blobs = BlobStore(run_dir / "blobs")
    if any(not blobs.verify(item) for item in bundle["artifact_sha256"]):
        raise ValueError("artifact bytes changed")
    for raw in bundle["experiments"]:
        experiment_id = raw["id"]
        if _ID.fullmatch(experiment_id) is None:
            raise ValueError("invalid experiment id")
        directory = run_dir / "experiments" / experiment_id
        replay = directory / "replay.json"
        trace = directory / "trace.log"
        if (_digest(replay) != raw["replay_sha256"]
                or _digest(trace) != raw["trace_sha256"]):
            raise ValueError("experiment replay bytes changed")
        record = json.loads(replay.read_text(encoding="utf-8"))
        if (record["command"] != raw["command"]
                or record["image_id"] != raw["image_id"]
                or record["scenario"] != raw["scenario"]):
            raise ValueError("experiment command changed")
    return bundle


def replay_command(workspace: Path, investigation_id: str,
                   experiment_id: str) -> tuple[str, ...]:
    if _ID.fullmatch(experiment_id) is None:
        raise ValueError("invalid experiment id")
    return ("weevil", "--workspace", str(workspace), "replay",
            investigation_id, experiment_id)
