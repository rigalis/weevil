import hashlib
import json
from pathlib import Path

import pytest

from weevil.acquire import AcquisitionError
from weevil.models import ArtifactKind
from weevil.pypi import fetch_pypi
from weevil.storage import BlobStore, EvidenceStore


class FakeTransport:
    def __init__(self, responses: dict[str, bytes]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def get(self, url: str, *, max_bytes: int, allowed_hosts: frozenset[str]) -> bytes:
        self.calls.append(url)
        data = self.responses[url]
        if len(data) > max_bytes:
            raise AcquisitionError("too large")
        return data


def _fixture() -> FakeTransport:
    files = [
        ("sample-1.0-py3-none-any.whl", "bdist_wheel", b"wheel bytes"),
        ("sample-1.0.tar.gz", "sdist", b"source bytes"),
    ]
    urls = []
    responses: dict[str, bytes] = {}
    for filename, kind, data in files:
        url = f"https://files.pythonhosted.org/packages/{filename}"
        urls.append({"filename": filename, "packagetype": kind, "url": url,
                     "size": len(data), "digests": {"sha256": hashlib.sha256(data).hexdigest()}})
        responses[url] = data
    responses["https://pypi.org/pypi/sample/1.0/json"] = json.dumps(
        {"info": {"name": "sample", "version": "1.0"}, "urls": urls}
    ).encode()
    return FakeTransport(responses)


def test_fetches_wheel_and_sdist(tmp_path: Path) -> None:
    client = _fixture()
    with EvidenceStore(tmp_path / "evidence.db") as store:
        artifacts = fetch_pypi("sample", "1.0", BlobStore(tmp_path / "blobs"),
                               store, max_bytes=100, transport=client)
        assert all(store.get_artifact(item.sha256) == item for item in artifacts)
    assert {item.kind for item in artifacts} == {
        ArtifactKind.PYPI_WHEEL, ArtifactKind.PYPI_SDIST,
    }
    assert len(client.calls) == 3


def test_selects_single_file(tmp_path: Path) -> None:
    client = _fixture()
    filename = "sample-1.0.tar.gz"
    with EvidenceStore(tmp_path / "evidence.db") as store:
        artifacts = fetch_pypi("sample", "1.0", BlobStore(tmp_path / "blobs"),
                               store, max_bytes=100, filenames={filename}, transport=client)
    assert [item.filename for item in artifacts] == [filename]
    assert len(client.calls) == 2


def test_digest_failure_records_error(tmp_path: Path) -> None:
    client = _fixture()
    wheel = next(url for url in client.responses if url.endswith(".whl"))
    client.responses[wheel] = b"corrupt bytes"
    log = tmp_path / "events.jsonl"
    with EvidenceStore(tmp_path / "evidence.db") as store:
        with pytest.raises(AcquisitionError, match="mismatch"):
            fetch_pypi("sample", "1.0", BlobStore(tmp_path / "blobs"), store,
                       max_bytes=100, transport=client, error_log=log)
    assert "acquisition_failed" in log.read_text()


def test_unknown_selection_fails_before_download(tmp_path: Path) -> None:
    client = _fixture()
    with EvidenceStore(tmp_path / "evidence.db") as store:
        with pytest.raises(AcquisitionError, match="unavailable"):
            fetch_pypi("sample", "1.0", BlobStore(tmp_path / "blobs"), store,
                       max_bytes=100, filenames={"missing.whl"}, transport=client)
    assert client.calls == ["https://pypi.org/pypi/sample/1.0/json"]


def test_verified_pypi_cache_skips_files_and_repairs_corruption(tmp_path: Path) -> None:
    client = _fixture()
    blobs = BlobStore(tmp_path / "blobs")
    with EvidenceStore(tmp_path / "evidence.db") as store:
        first = fetch_pypi("sample", "1.0", blobs, store,
                           max_bytes=100, transport=client)
        assert fetch_pypi("sample", "1.0", blobs, store,
                          max_bytes=100, transport=client) == first
        assert len(client.calls) == 4
        wheel = next(item for item in first if item.kind == ArtifactKind.PYPI_WHEEL)
        blobs.path_for(wheel.sha256).write_bytes(b"corrupt")
        assert fetch_pypi("sample", "1.0", blobs, store,
                          max_bytes=100, transport=client) == first
        assert blobs.verify(wheel.sha256)
        assert len(client.calls) == 6
