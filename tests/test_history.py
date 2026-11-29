import io
import json
import tarfile
from pathlib import Path

import pytest

from weevil.acquire import AcquisitionError
from weevil.cli import main
from weevil.history import build_timeline
from weevil.manifest import acquire_local, acquire_release_set
from weevil.models import Ecosystem
from weevil.storage import BlobStore, EvidenceStore


class FakeTransport:
    def __init__(self, data: dict[str, bytes]) -> None:
        self.data = data
        self.calls: list[str] = []

    def get(self, url: str, *, max_bytes: int, allowed_hosts: frozenset[str]) -> bytes:
        self.calls.append(url)
        return self.data[url]


def test_npm_timeline_uses_publication_order_and_records_gaps() -> None:
    metadata = {
        "name": "pkg",
        "versions": {"2.0": {}, "10.0": {}, "1.0": {}, "missing": {}},
        "time": {"2.0": "2024-01-02T00:00:00Z", "10.0": "2024-01-01T00:00:00Z",
                 "1.0": "2024-01-03T00:00:00Z"},
    }
    client = FakeTransport({"https://registry.npmjs.org/pkg": json.dumps(metadata).encode()})
    timeline = build_timeline(Ecosystem.NPM, "pkg", "1.0", transport=client)
    assert [item.version for item in timeline.baselines] == ["2.0", "10.0"]
    assert timeline.skipped_versions == ("missing",)


def test_pypi_timeline_skips_empty_release_and_normalizes_name() -> None:
    def file(date: str) -> dict[str, str]:
        return {"upload_time_iso_8601": date}

    metadata = {"info": {"name": "My_Pkg"}, "releases": {
        "1.0": [file("2024-01-01T00:00:00Z")],
        "2.0": [], "3.0": [file("2024-01-03T00:00:00Z")],
    }}
    client = FakeTransport({"https://pypi.org/pypi/my-pkg/json": json.dumps(metadata).encode()})
    timeline = build_timeline(Ecosystem.PYPI, "my-pkg", "3.0", transport=client)
    assert [item.version for item in timeline.baselines] == ["1.0"]
    assert timeline.skipped_versions == ("2.0",)
    with pytest.raises(AcquisitionError, match="target release"):
        build_timeline(Ecosystem.PYPI, "my-pkg", "2.0", transport=client)


def test_release_set_keeps_failed_baseline_as_gap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from weevil import manifest as module

    metadata = {"name": "pkg", "versions": {"1": {}, "2": {}},
                "time": {"1": "2024-01-01T00:00:00Z", "2": "2024-01-02T00:00:00Z"}}
    client = FakeTransport({"https://registry.npmjs.org/pkg": json.dumps(metadata).encode()})

    def fake_fetch(*args: object, **kwargs: object) -> list[object]:
        if args[2] == "1":
            raise AcquisitionError("baseline unavailable")
        return []

    monkeypatch.setattr(module, "_fetch", fake_fetch)
    with EvidenceStore(tmp_path / "evidence.db") as store:
        result = acquire_release_set(Ecosystem.NPM, "pkg", "2", BlobStore(tmp_path / "blobs"),
                                     store, max_bytes=100, transport=client)
    assert result["baselines"][0]["error"] == "baseline unavailable"
    assert result["baselines"][0]["artifacts"] == []


def test_local_artifact_and_cli_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive = tmp_path / "sample.tgz"
    with tarfile.open(archive, "w:gz") as stream:
        payload = b"hello"
        entry = tarfile.TarInfo("package/file.txt")
        entry.size = len(payload)
        stream.addfile(entry, io.BytesIO(payload))
    workspace = tmp_path / "workspace"
    prefix = ["--workspace", str(workspace)]
    assert main([*prefix, "new", "npm", "sample", "1.0"]) == 0
    run_id = capsys.readouterr().out.strip()
    assert main([*prefix, "acquire", run_id, "--local-file", str(archive)]) == 0
    manifest_path = Path(capsys.readouterr().out.strip())
    manifest = json.loads(manifest_path.read_text())
    assert manifest["source"] == "local"
    assert len(manifest["target_artifacts"]) == 1
    assert main([*prefix, "status", run_id]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "acquired"
    assert main([*prefix, "acquire", run_id, "--local-file", str(archive)]) == 2
    assert "already has" in capsys.readouterr().err


def test_local_rejects_wrong_extension(tmp_path: Path) -> None:
    local = tmp_path / "bad.whl"
    local.write_bytes(b"x")
    with EvidenceStore(tmp_path / "evidence.db") as store:
        with pytest.raises(AcquisitionError, match="extension"):
            acquire_local(Ecosystem.NPM, "pkg", "1", local,
                          BlobStore(tmp_path / "blobs"), store, max_bytes=100)
