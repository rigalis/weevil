"""Acquire target and historical releases into a replayable artifact manifest."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .acquire import AcquisitionError, RegistryTransport, Transport
from .history import build_timeline
from .models import Artifact, ArtifactKind, Ecosystem
from .npm import fetch_npm
from .pypi import fetch_pypi
from .storage import BlobStore, EvidenceStore


def _fetch(
    ecosystem: Ecosystem, package: str, version: str, blobs: BlobStore,
    store: EvidenceStore, *, max_bytes: int, transport: Transport, error_log: Path | None,
) -> list[Artifact]:
    if ecosystem == Ecosystem.NPM:
        return [fetch_npm(package, version, blobs, store, max_bytes=max_bytes,
                          transport=transport, error_log=error_log)]
    if ecosystem == Ecosystem.PYPI:
        return fetch_pypi(package, version, blobs, store, max_bytes=max_bytes,
                          transport=transport, error_log=error_log)
    raise AcquisitionError(f"unsupported ecosystem: {ecosystem}")


def acquire_release_set(
    ecosystem: Ecosystem, package: str, version: str, blobs: BlobStore,
    store: EvidenceStore, *, max_bytes: int, baseline_count: int = 5,
    transport: Transport | None = None, error_log: Path | None = None,
) -> dict[str, Any]:
    """Pin exact target and earlier bytes; retain failed baselines as gaps."""
    client = transport or RegistryTransport()
    timeline = build_timeline(ecosystem, package, version, count=baseline_count,
                              transport=client)
    target = _fetch(ecosystem, package, version, blobs, store, max_bytes=max_bytes,
                    transport=client, error_log=error_log)
    baselines: list[dict[str, Any]] = []
    for release in timeline.baselines:
        entry: dict[str, Any] = {"version": release.version,
                                 "published_at": release.published_at}
        try:
            artifacts = _fetch(ecosystem, package, release.version, blobs, store,
                               max_bytes=max_bytes, transport=client, error_log=error_log)
            entry["artifacts"] = [item.to_dict() for item in artifacts]
        except AcquisitionError as exc:
            entry["artifacts"] = []
            entry["error"] = str(exc)
        baselines.append(entry)
    return {
        "schema_version": 1, "ecosystem": ecosystem.value, "package": package,
        "version": version, "target_published_at": timeline.target.published_at,
        "target_artifacts": [item.to_dict() for item in target],
        "baselines": baselines, "skipped_versions": list(timeline.skipped_versions),
    }


def acquire_local(
    ecosystem: Ecosystem, package: str, version: str, archive: Path,
    blobs: BlobStore, store: EvidenceStore, *, max_bytes: int,
) -> dict[str, Any]:
    """Import a local release without registry or historical metadata."""
    filename = archive.name
    if ecosystem == Ecosystem.NPM and filename.endswith((".tgz", ".tar.gz")):
        kind = ArtifactKind.NPM_TARBALL
    elif ecosystem == Ecosystem.PYPI and filename.endswith(".whl"):
        kind = ArtifactKind.PYPI_WHEEL
    elif ecosystem == Ecosystem.PYPI and filename.endswith((".tar.gz", ".tgz", ".zip")):
        kind = ArtifactKind.PYPI_SDIST
    else:
        raise AcquisitionError("local file extension does not match ecosystem")
    try:
        with archive.open("rb") as stream:
            sha256, size = blobs.import_stream(stream, max_bytes=max_bytes)
    except (OSError, ValueError) as exc:
        raise AcquisitionError(f"local artifact import failed: {exc}") from exc
    artifact = Artifact(sha256, ecosystem, package, version, kind, filename, size,
                        archive.resolve().as_uri(), archive.stat().st_mtime)
    existing = store.get_artifact(sha256)
    if existing is None:
        store.add_artifact(artifact)
    elif (existing.ecosystem, existing.package, existing.version) != (
        ecosystem, package, version
    ):
        raise AcquisitionError("digest already belongs to another release")
    return {
        "schema_version": 1, "ecosystem": ecosystem.value, "package": package,
        "version": version, "target_published_at": None,
        "target_artifacts": [artifact.to_dict()], "baselines": [],
        "skipped_versions": [], "source": "local",
    }


def write_manifest(path: Path, manifest: dict[str, Any]) -> None:
    """Write a complete manifest atomically after all acquisition attempts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".manifest-", delete=False
        ) as stream:
            temp = Path(stream.name)
            json.dump(manifest, stream, sort_keys=True, indent=2)
            stream.write("\n")
        os.replace(temp, path)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
