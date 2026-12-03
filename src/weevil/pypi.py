"""Retrieve all selected wheel and sdist files for an exact PyPI release."""

from __future__ import annotations

import hashlib
import io
import re
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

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

_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_METADATA_HOST = frozenset({"pypi.org"})
_FILE_HOST = frozenset({"files.pythonhosted.org"})
_MAX_METADATA_BYTES = 5_000_000


def _normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _files(metadata: dict[str, object], package: str, version: str) -> list[dict[str, object]]:
    info = metadata.get("info")
    urls = metadata.get("urls")
    if (not isinstance(info, dict) or info.get("version") != version
            or not isinstance(info.get("name"), str)
            or _normalize_name(info["name"]) != _normalize_name(package)):
        raise AcquisitionError("PyPI metadata does not match requested version")
    if not isinstance(urls, list) or not urls:
        raise AcquisitionError("PyPI release has no distribution files")
    if not all(isinstance(item, dict) for item in urls):
        raise AcquisitionError("PyPI release has malformed distribution metadata")
    return urls


def fetch_pypi(
    package: str, version: str, blobs: BlobStore, store: EvidenceStore,
    *, max_bytes: int, filenames: set[str] | None = None,
    transport: Transport | None = None, error_log: Path | None = None,
) -> list[Artifact]:
    """Fetch every wheel and sdist by default; verify PyPI SHA-256 and size."""
    client = transport or RegistryTransport()
    try:
        if _NAME.fullmatch(package) is None or version in ("", ".", "..") or "/" in version:
            raise AcquisitionError("invalid PyPI package name or version")
        endpoint = f"https://pypi.org/pypi/{quote(package)}/{quote(version, safe='')}/json"
        metadata = fetch_json(client, endpoint, max_bytes=_MAX_METADATA_BYTES,
                              hosts=_METADATA_HOST)
        selected = _files(metadata, package, version)
        names = {item.get("filename") for item in selected}
        if filenames is not None and (not filenames or not filenames <= names):
            raise AcquisitionError("requested distribution filename is unavailable")
        artifacts: list[Artifact] = []
        for item in selected:
            kind_value = item.get("packagetype")
            if kind_value not in ("bdist_wheel", "sdist"):
                continue
            filename = item.get("filename")
            url = item.get("url")
            digests = item.get("digests")
            size = item.get("size")
            if not isinstance(filename, str) or not filename or "/" in filename:
                raise AcquisitionError("invalid PyPI distribution filename")
            if filenames is not None and filename not in filenames:
                continue
            if not isinstance(url, str):
                raise AcquisitionError(f"missing PyPI file URL: {filename}")
            require_url(url, _FILE_HOST)
            if unquote(urlparse(url).path.rsplit("/", 1)[-1]) != filename:
                raise AcquisitionError(f"PyPI URL and filename disagree: {filename}")
            if not isinstance(digests, dict) or not isinstance(digests.get("sha256"), str):
                raise AcquisitionError(f"missing PyPI SHA-256: {filename}")
            expected = digests["sha256"]
            if _SHA256.fullmatch(expected) is None:
                raise AcquisitionError(f"invalid PyPI SHA-256: {filename}")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise AcquisitionError(f"invalid PyPI file size: {filename}")
            cached = store.get_artifact(expected)
            if cached is not None and (
                cached.ecosystem, cached.package, cached.version,
                cached.filename, cached.source_url, cached.size,
            ) == (Ecosystem.PYPI, package, version, filename, url, size):
                if blobs.verify(expected):
                    artifacts.append(cached)
                    continue
            data = client.get(url, max_bytes=max_bytes, allowed_hosts=_FILE_HOST)
            if len(data) != size or hashlib.sha256(data).hexdigest() != expected:
                raise AcquisitionError(f"PyPI file size or SHA-256 mismatch: {filename}")
            sha256, actual_size = blobs.import_stream(io.BytesIO(data), max_bytes=max_bytes)
            kind = (
                ArtifactKind.PYPI_WHEEL
                if kind_value == "bdist_wheel" else ArtifactKind.PYPI_SDIST
            )
            artifact = Artifact(sha256, Ecosystem.PYPI, package, version, kind,
                                filename, actual_size, url, time.time())
            existing = store.get_artifact(sha256)
            if existing is not None:
                if (existing.ecosystem, existing.package, existing.version, existing.filename) != (
                    Ecosystem.PYPI, package, version, filename
                ):
                    raise AcquisitionError("digest already belongs to another distribution")
                artifacts.append(existing)
            else:
                store.add_artifact(artifact)
                artifacts.append(artifact)
        if not artifacts:
            raise AcquisitionError("PyPI release has no selected wheel or sdist")
        return artifacts
    except AcquisitionError as exc:
        record_failure(error_log, "pypi", package, version, exc)
        raise
