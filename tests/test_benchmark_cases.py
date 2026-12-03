import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from weevil.archive import extract_archive
from weevil.benchmark_cases import CASES, build_case
from weevil.models import (
    Artifact,
    ArtifactKind,
    Investigation,
    InvestigationState,
)
from weevil.npm_scenarios import run_npm_scenarios
from weevil.pypi_scenarios import run_pypi_scenarios
from weevil.signals import scan_static_signals
from weevil.storage import BlobStore, EvidenceStore
from weevil.worker import DockerWorker, WorkerLimits, resolve_image_id


def test_case_hashes_and_provenance(tmp_path: Path) -> None:
    root = Path(__file__).parents[1] / "bench"
    positive = json.loads((root / "positive_cases.json").read_text())
    benign = json.loads((root / "benign_controls.json").read_text())
    for listed in positive["cases"] + benign["cases"]:
        case = next(item for item in CASES if item.id == listed["id"])
        first = build_case(case, tmp_path / "first").read_bytes()
        second = build_case(case, tmp_path / "second").read_bytes()
        assert first == second
        assert hashlib.sha256(first).hexdigest() == listed["sha256"]
        assert listed["label_provenance"]
    assert {item["matched_positive"] for item in benign["cases"]} == {
        item["id"] for item in positive["cases"]
    }
    assert all(len(item["matching"]) >= 3 for item in benign["cases"])


def test_controls_keep_relevant_static_leads(tmp_path: Path) -> None:
    for case in CASES:
        path = build_case(case, tmp_path)
        root = tmp_path / ("source-" + case.id)
        kind = (ArtifactKind.NPM_TARBALL if case.ecosystem.value == "npm"
                else ArtifactKind.PYPI_WHEEL)
        extract_archive(path, root, kind)
        kinds = {fact.kind for fact in scan_static_signals(root, case.ecosystem,
                                                            "run", "a" * 64)}
        if case.ecosystem.value == "pypi":
            assert "network_call" in kinds
        else:
            assert "file_access" in kinds


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires local npm and Python worker images")
@pytest.mark.parametrize("case_id", [item.id for item in CASES])
def test_case_pilot_observes_expected_decoy_behavior(tmp_path: Path,
                                                      case_id: str) -> None:
    case = next(item for item in CASES if item.id == case_id)
    package_path = build_case(case, tmp_path)
    run_dir = tmp_path / "run"
    blobs = BlobStore(run_dir / "blobs")
    with package_path.open("rb") as stream:
        sha, size = blobs.import_stream(stream, max_bytes=100_000)
    kind = ArtifactKind.NPM_TARBALL if case.ecosystem.value == "npm" else ArtifactKind.PYPI_WHEEL
    artifact = Artifact(sha, case.ecosystem, case.package, case.version, kind,
                        case.filename, size, package_path.as_uri(), time.time())
    image = "weevil-worker:local" if case.ecosystem.value == "npm" else (
        "weevil-python-worker:local"
    )
    worker = DockerWorker(resolve_image_id(image), WorkerLimits(timeout_seconds=30))
    with EvidenceStore(run_dir / "evidence.db") as store:
        now = time.time()
        store.add_investigation(Investigation(case.id, case.ecosystem, case.package,
                                            case.version, InvestigationState.ACQUIRED,
                                            "a" * 64, now, now))
        store.add_artifact(artifact)
        if case.ecosystem.value == "npm":
            results = run_npm_scenarios(run_dir, case.id, artifact, (), blobs, store,
                                        worker, modes=("install",))
        else:
            results = run_pypi_scenarios(run_dir, case.id, (artifact,), blobs, store,
                                         worker, module=case.module or "",
                                         modes=("import",))
        assert len(results) == 1
        assert results[0].status.value == "completed"
        observed = any(event.operation == "decoy_exfiltration"
                       for event in store.list_events(results[0].experiment_id))
        assert observed == (case.label == "positive")
