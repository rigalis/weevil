import base64
import hashlib
import json
from pathlib import Path

import pytest

from weevil.acquire import AcquisitionError
from weevil.npm import fetch_npm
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


def _fixture(package: str = "@team/tool", version: str = "1.2.3") -> tuple[FakeTransport, bytes]:
    data = b"tarball bytes"
    sri = base64.b64encode(hashlib.sha512(data).digest()).decode()
    metadata = {
        "name": package, "version": version,
        "dist": {"tarball": "https://registry.npmjs.org/@team/tool/-/tool-1.2.3.tgz",
                 "integrity": f"sha512-{sri}"},
    }
    endpoint = "https://registry.npmjs.org/%40team%2Ftool/1.2.3"
    return FakeTransport({endpoint: json.dumps(metadata).encode(),
                          metadata["dist"]["tarball"]: data}), data


def test_scoped_exact_release_and_digest(tmp_path: Path) -> None:
    client, data = _fixture()
    with EvidenceStore(tmp_path / "evidence.db") as store:
        artifact = fetch_npm("@team/tool", "1.2.3", BlobStore(tmp_path / "blobs"),
                             store, max_bytes=100, transport=client)
        assert store.get_artifact(artifact.sha256) == artifact
    assert artifact.sha256 == hashlib.sha256(data).hexdigest()
    assert len(client.calls) == 2


def test_integrity_failure_is_logged(tmp_path: Path) -> None:
    client, _ = _fixture()
    tarball = next(url for url in client.responses if url.endswith(".tgz"))
    client.responses[tarball] = b"tampered"
    error_log = tmp_path / "events.jsonl"
    blobs = BlobStore(tmp_path / "blobs")
    with EvidenceStore(tmp_path / "evidence.db") as store:
        with pytest.raises(AcquisitionError, match="integrity mismatch"):
            fetch_npm("@team/tool", "1.2.3", blobs, store, max_bytes=100,
                      transport=client, error_log=error_log)
    assert "acquisition_failed" in error_log.read_text()
    assert list(blobs.root.iterdir()) == []


def test_wrong_metadata_is_rejected(tmp_path: Path) -> None:
    client, _ = _fixture()
    endpoint = next(url for url in client.responses if not url.endswith(".tgz"))
    client.responses[endpoint] = b'{"name":"other","version":"1.2.3"}'
    with EvidenceStore(tmp_path / "evidence.db") as store:
        with pytest.raises(AcquisitionError, match="does not match"):
            fetch_npm("@team/tool", "1.2.3", BlobStore(tmp_path / "blobs"),
                      store, max_bytes=100, transport=client)


def test_verified_cache_skips_download_and_repairs_corruption(tmp_path: Path) -> None:
    client, data = _fixture()
    blobs = BlobStore(tmp_path / "blobs")
    with EvidenceStore(tmp_path / "evidence.db") as store:
        first = fetch_npm("@team/tool", "1.2.3", blobs, store,
                          max_bytes=100, transport=client)
        assert fetch_npm("@team/tool", "1.2.3", blobs, store,
                         max_bytes=100, transport=client) == first
        assert len(client.calls) == 3
        blobs.path_for(first.sha256).write_bytes(b"corrupt")
        assert fetch_npm("@team/tool", "1.2.3", blobs, store,
                         max_bytes=100, transport=client) == first
        assert blobs.path_for(first.sha256).read_bytes() == data
        assert len(client.calls) == 5
