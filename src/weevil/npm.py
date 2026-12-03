"""Exact npm release retrieval with registry integrity verification."""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import re
import time
from pathlib import Path
from urllib.parse import quote

from .acquire import (
    AcquisitionError,
    RegistryTransport,
    Transport,
    fetch_json,
    record_failure,
    require_url,
)
from .models import Artifact, ArtifactKind, Ecosystem
from .storage import BlobStore, EvidenceStore

_NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")
_HOSTS = frozenset({"registry.npmjs.org"})
_MAX_METADATA_BYTES = 5_000_000


def _integrity(raw: object, data: bytes) -> None:
    if not isinstance(raw, str):
        raise AcquisitionError("npm release has no SRI integrity digest")
    supported = []
    for item in raw.split():
        algorithm, separator, encoded = item.partition("-")
        if separator and algorithm in ("sha512", "sha384", "sha256"):
            try:
                expected = base64.b64decode(encoded.split("?")[0], validate=True)
            except binascii.Error as exc:
                raise AcquisitionError("invalid npm SRI digest") from exc
            supported.append((algorithm, expected))
    if not supported:
        raise AcquisitionError("npm release has no supported SRI digest")
    algorithm, expected = max(supported, key=lambda item: {"sha256": 1, "sha384": 2,
                                                          "sha512": 3}[item[0]])
    if hashlib.new(algorithm, data).digest() != expected:
        raise AcquisitionError("npm tarball integrity mismatch")


def fetch_npm(
    package: str, version: str, blobs: BlobStore, store: EvidenceStore,
    *, max_bytes: int, transport: Transport | None = None, error_log: Path | None = None,
) -> Artifact:
    """Pin a public npm tarball by explicit version and verified exact bytes."""
    client = transport or RegistryTransport()
    try:
        if _NAME.fullmatch(package) is None or version in ("", ".", "..") or "/" in version:
            raise AcquisitionError("invalid npm package name or version")
        url = f"https://registry.npmjs.org/{quote(package, safe='')}/{quote(version, safe='')}"
        metadata = fetch_json(client, url, max_bytes=_MAX_METADATA_BYTES, hosts=_HOSTS)
        if metadata.get("name") != package or metadata.get("version") != version:
            raise AcquisitionError("npm metadata does not match requested release")
        dist = metadata.get("dist")
        if not isinstance(dist, dict):
            raise AcquisitionError("npm release is missing dist metadata")
        tarball = dist.get("tarball")
        if not isinstance(tarball, str):
            raise AcquisitionError("npm release has no tarball URL")
        require_url(tarball, _HOSTS)
        for cached in store.list_artifacts(Ecosystem.NPM.value, package, version):
            if (cached.source_url == tarball and cached.size <= max_bytes
                    and blobs.verify(cached.sha256)):
                cached_data = blobs.path_for(cached.sha256).read_bytes()
                try:
                    _integrity(dist.get("integrity"), cached_data)
                except AcquisitionError:
                    break
                return cached
        data = client.get(tarball, max_bytes=max_bytes, allowed_hosts=_HOSTS)
        _integrity(dist.get("integrity"), data)
        sha256, size = blobs.import_stream(io.BytesIO(data), max_bytes=max_bytes)
        artifact = Artifact(sha256, Ecosystem.NPM, package, version, ArtifactKind.NPM_TARBALL,
                            tarball.rsplit("/", 1)[-1], size, tarball, time.time())
        existing = store.get_artifact(sha256)
        if existing is not None:
            if (existing.ecosystem, existing.package, existing.version) != (
                Ecosystem.NPM, package, version
            ):
                raise AcquisitionError("digest already belongs to another release")
            return existing
        store.add_artifact(artifact)
        return artifact
    except AcquisitionError as exc:
        record_failure(error_log, "npm", package, version, exc)
        raise
