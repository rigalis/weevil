import io
import json
import os
import tarfile
import time
from pathlib import Path

import pytest

from weevil.cli import main
from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Investigation,
    InvestigationState,
)
from weevil.npm_scenarios import run_npm_scenarios
from weevil.storage import BlobStore, EvidenceStore
from weevil.worker import DockerWorker, WorkerLimits, resolve_image_id


def _archive_bytes(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    return buffer.getvalue()


def _package_bytes() -> bytes:
    return _archive_bytes({
        "package/package.json": json.dumps({
            "name": "fixture-pkg", "version": "1.0.0", "main": "index.js",
            "scripts": {"install": "node install.js"},
        }).encode(),
        "package/install.js": b"console.log('install fixture');\n",
        "package/index.js": b"console.log('import fixture'); module.exports = 1;\n",
    })


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires a locally built worker image and Docker daemon")
def test_offline_install_and_import_replay(tmp_path: Path) -> None:
    blobs = BlobStore(tmp_path / "blobs")
    sha256, size = blobs.import_stream(io.BytesIO(_package_bytes()), max_bytes=100_000)
    artifact = Artifact(sha256, Ecosystem.NPM, "fixture-pkg", "1.0.0",
                        ArtifactKind.NPM_TARBALL, "fixture.tgz", size,
                        "file:///fixture.tgz", time.time())
    image = resolve_image_id("weevil-worker:local")
    worker = DockerWorker(image, WorkerLimits(timeout_seconds=20))
    with EvidenceStore(tmp_path / "evidence.db") as store:
        store.add_investigation(Investigation(
            "run", Ecosystem.NPM, "fixture-pkg", "1.0.0", InvestigationState.ACQUIRED,
            "a" * 64, time.time(), time.time(),
        ))
        store.add_artifact(artifact)
        results = run_npm_scenarios(tmp_path / "run", "run", artifact, (), blobs, store,
                                    worker)
        assert len(results) == 2
        assert all(item.status.value == "completed" for item in results)
        assert all(store.list_events(item.experiment_id) for item in results)
    install = json.loads(results[0].replay_path.read_text())
    imported = json.loads(results[1].replay_path.read_text())
    assert install["scenario"] == "npm_install"
    assert imported["scenario"] == "npm_import"
    assert install["image_id"] == image
    assert install["offline_dependency_map"]["fixture-pkg"].startswith("file:/input/")
    assert "install fixture" in (results[0].replay_path.parent / "stdout.txt").read_text()
    assert "import fixture" in (results[1].replay_path.parent / "stdout.txt").read_text()


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires a locally built worker image and Docker daemon")
def test_cli_runs_local_npm_package(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    archive = tmp_path / "fixture.tgz"
    archive.write_bytes(_package_bytes())
    prefix = ["--workspace", str(tmp_path / "workspace")]
    assert main([*prefix, "new", "npm", "fixture-pkg", "1.0.0"]) == 0
    run_id = capsys.readouterr().out.strip()
    assert main([*prefix, "acquire", run_id, "--local-file", str(archive)]) == 0
    capsys.readouterr()
    assert main([*prefix, "run-npm", run_id, "--timeout", "20"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert [item["status"] for item in summary] == ["completed", "completed"]
    assert main([*prefix, "status", run_id]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "experiments_run"


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires a locally built worker image and Docker daemon")
def test_prefetched_dependency_works_offline(tmp_path: Path) -> None:
    helper_data = _archive_bytes({
        "package/package.json": b'{"name":"helper-pkg","version":"1.0.0","main":"index.js"}',
        "package/index.js": b"module.exports = 'prefetched';\n",
    })
    target_data = _archive_bytes({
        "package/package.json": json.dumps({
            "name": "target-pkg", "version": "1.0.0", "main": "index.js",
            "dependencies": {"helper-pkg": "^1.0.0"},
            "scripts": {"install": "node install.js"},
        }).encode(),
        "package/install.js": b"console.log(require('helper-pkg'));\n",
        "package/index.js": b"module.exports = require('helper-pkg');\n",
    })
    blobs = BlobStore(tmp_path / "blobs")
    target_sha, target_size = blobs.import_stream(io.BytesIO(target_data), max_bytes=100_000)
    helper_sha, helper_size = blobs.import_stream(io.BytesIO(helper_data), max_bytes=100_000)
    target = Artifact(target_sha, Ecosystem.NPM, "target-pkg", "1.0.0",
                      ArtifactKind.NPM_TARBALL, "target.tgz", target_size,
                      "file:///target.tgz", time.time())
    helper = Artifact(helper_sha, Ecosystem.NPM, "helper-pkg", "1.0.0",
                      ArtifactKind.NPM_TARBALL, "helper.tgz", helper_size,
                      "file:///helper.tgz", time.time())
    worker = DockerWorker(resolve_image_id("weevil-worker:local"),
                          WorkerLimits(timeout_seconds=20))
    with EvidenceStore(tmp_path / "evidence.db") as store:
        store.add_investigation(Investigation(
            "run", Ecosystem.NPM, "target-pkg", "1.0.0", InvestigationState.ACQUIRED,
            "a" * 64, time.time(), time.time(),
        ))
        store.add_artifact(target)
        store.add_artifact(helper)
        results = run_npm_scenarios(tmp_path / "run", "run", target, (helper,), blobs,
                                    store, worker)
    assert all(item.status.value == "completed" for item in results)
    assert "prefetched" in (results[0].replay_path.parent / "stdout.txt").read_text()
