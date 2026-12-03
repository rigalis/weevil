import io
import os
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Investigation,
    InvestigationState,
)
from weevil.pypi_scenarios import _console_entries, run_pypi_scenarios
from weevil.storage import BlobStore, EvidenceStore
from weevil.worker import DockerWorker, WorkerLimits, resolve_image_id


def _wheel(path: Path) -> None:
    stem = "fixture_pkg-1.0.0.dist-info/"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("fixture_pkg/__init__.py", """
def main():
    print('cli fixture')
print('import fixture')
""")
        archive.writestr(
            stem + "METADATA", "Metadata-Version: 2.1\nName: fixture-pkg\nVersion: 1.0.0\n"
        )
        archive.writestr(
            stem + "WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        )
        archive.writestr(
            stem + "entry_points.txt", "[console_scripts]\nfixture-cli = fixture_pkg:main\n"
        )
        archive.writestr(stem + "RECORD", "")


def _sdist(path: Path, *, bad_backend: bool = False) -> None:
    backend = "missing.backend" if bad_backend else "setuptools.build_meta"
    files = {
        "pyproject.toml": (
            f'[build-system]\nrequires = ["setuptools", "wheel"]\n'
            f'build-backend = "{backend}"\n'
        ).encode(),
        "setup.cfg": (
            b"[metadata]\nname = fixture-pkg\nversion = 1.0.0\n"
            b"[options]\npackages = find:\n"
        ),
        "fixture_pkg/__init__.py": b"print('source import fixture')\n",
    }
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo("fixture-pkg-1.0.0/" + name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))


def _add(store: EvidenceStore, blobs: BlobStore, path: Path,
         kind: ArtifactKind) -> Artifact:
    with path.open("rb") as stream:
        sha256, size = blobs.import_stream(stream, max_bytes=100_000)
    artifact = Artifact(sha256, Ecosystem.PYPI, "fixture-pkg", "1.0.0",
                        kind, path.name, size, path.resolve().as_uri(), time.time())
    store.add_artifact(artifact)
    return artifact


def test_rejects_oversized_compressed_entry_point_metadata(tmp_path: Path) -> None:
    wheel = tmp_path / "bomb.whl"
    with zipfile.ZipFile(wheel, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("bomb-1.0.dist-info/entry_points.txt", "x" * 100_000)
    with pytest.raises(ValueError, match="view limit"):
        _console_entries(wheel)


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires Python worker image and Docker daemon")
def test_pypi_build_import_and_cli(tmp_path: Path) -> None:
    wheel_path = tmp_path / "fixture_pkg-1.0.0-py3-none-any.whl"
    sdist_path = tmp_path / "fixture-pkg-1.0.0.tar.gz"
    _wheel(wheel_path)
    _sdist(sdist_path)
    blobs = BlobStore(tmp_path / "blobs")
    worker = DockerWorker(resolve_image_id("weevil-python-worker:local"),
                          WorkerLimits(timeout_seconds=25))
    with EvidenceStore(tmp_path / "evidence.db") as store:
        store.add_investigation(Investigation(
            "run", Ecosystem.PYPI, "fixture-pkg", "1.0.0", InvestigationState.ACQUIRED,
            "a" * 64, time.time(), time.time(),
        ))
        wheel = _add(store, blobs, wheel_path, ArtifactKind.PYPI_WHEEL)
        sdist = _add(store, blobs, sdist_path, ArtifactKind.PYPI_SDIST)
        result = run_pypi_scenarios(tmp_path / "run", "run", (wheel, sdist),
                                    blobs, store, worker, module="fixture_pkg")
        assert all(store.list_events(item.experiment_id) for item in result)
    assert [item.scenario for item in result] == [
        "pypi_build", "pypi_import", "pypi_cli",
    ]
    assert all(item.status.value == "completed" for item in result)
    assert "import fixture" in (result[1].replay_path.parent / "stdout.txt").read_text()
    assert "cli fixture" in (result[2].replay_path.parent / "stdout.txt").read_text()


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires Python worker image and Docker daemon")
def test_pypi_build_failure_is_not_success(tmp_path: Path) -> None:
    sdist_path = tmp_path / "fixture-pkg-1.0.0.tar.gz"
    _sdist(sdist_path, bad_backend=True)
    blobs = BlobStore(tmp_path / "blobs")
    worker = DockerWorker(resolve_image_id("weevil-python-worker:local"),
                          WorkerLimits(timeout_seconds=20))
    with EvidenceStore(tmp_path / "evidence.db") as store:
        store.add_investigation(Investigation(
            "run", Ecosystem.PYPI, "fixture-pkg", "1.0.0", InvestigationState.ACQUIRED,
            "a" * 64, time.time(), time.time(),
        ))
        sdist = _add(store, blobs, sdist_path, ArtifactKind.PYPI_SDIST)
        result = run_pypi_scenarios(tmp_path / "run", "run", (sdist,),
                                    blobs, store, worker, module="fixture_pkg")
    assert result[0].status.value == "failed"
