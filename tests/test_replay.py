import hashlib
import json
import time
from pathlib import Path

import pytest

from weevil.config import RunConfig
from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Experiment,
    ExperimentStatus,
    Investigation,
    InvestigationState,
)
from weevil.replay import freeze_replay, replay_command, verify_replay
from weevil.storage import BlobStore, EvidenceStore


def test_frozen_replay_detects_changed_bytes(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "run"
    run_dir.mkdir(parents=True)
    blobs = BlobStore(run_dir / "blobs")
    source = tmp_path / "pkg.whl"
    source.write_bytes(b"wheel fixture")
    with source.open("rb") as stream:
        sha, size = blobs.import_stream(stream, max_bytes=1000)
    artifact = Artifact(sha, Ecosystem.PYPI, "pkg", "1", ArtifactKind.PYPI_WHEEL,
                        source.name, size, source.as_uri(), time.time())
    config = RunConfig()
    (run_dir / "config.json").write_text(config.to_json())
    (run_dir / "manifest.json").write_text(json.dumps({
        "config_sha256": config.sha256, "target_artifacts": [artifact.to_dict()],
        "baselines": [],
    }))
    experiment_id = "experiment-" + "b" * 32
    output = run_dir / "experiments" / experiment_id
    output.mkdir(parents=True)
    trace = output / "trace.log"
    trace.write_bytes(b"trace fixture")
    replay = output / "replay.json"
    replay.write_text(json.dumps({
        "experiment_id": experiment_id, "scenario": "pypi_import",
        "image_id": "sha256:image", "trace_sha256": hashlib.sha256(trace.read_bytes()).hexdigest(),
        "command": ["python", "-c", "pass"],
    }))
    with EvidenceStore(run_dir / "evidence.db") as store:
        now = time.time()
        store.add_investigation(Investigation("run", Ecosystem.PYPI, "pkg", "1",
                                            InvestigationState.EXPERIMENTS_RUN,
                                            config.sha256, now, now))
        store.add_artifact(artifact)
        store.add_experiment(Experiment(experiment_id, "run", "pypi_import",
                                        "sha256:image", sha, ExperimentStatus.COMPLETED,
                                        now))
        freeze_replay(run_dir, "run", store)
    bundle = verify_replay(run_dir, "run")
    assert bundle["artifact_sha256"] == [sha]
    assert replay_command(tmp_path, "run", experiment_id)[3:] == (
        "replay", "run", experiment_id,
    )
    trace.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="bytes changed"):
        verify_replay(run_dir, "run")
