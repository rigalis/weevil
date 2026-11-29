"""Bounded extraction of untrusted npm and PyPI distribution archives."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tarfile
import tempfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO

from .models import ArtifactKind


class ArchiveError(ValueError):
    """An archive violates the extraction policy or cannot be read safely."""


@dataclass(frozen=True, slots=True)
class ArchiveLimits:
    max_archive_bytes: int = 100_000_000
    max_files: int = 10_000
    max_file_bytes: int = 20_000_000
    max_total_bytes: int = 200_000_000
    max_path_bytes: int = 512
    max_depth: int = 16

    def __post_init__(self) -> None:
        for field in self.__dataclass_fields__:
            if getattr(self, field) < 1:
                raise ValueError(f"{field} must be positive")


@dataclass(frozen=True, slots=True)
class ExtractedFile:
    path: str
    sha256: str
    size: int


def _safe_path(name: str, limits: ArchiveLimits) -> PurePosixPath:
    if not name or "\\" in name or "\x00" in name or len(name.encode()) > limits.max_path_bytes:
        raise ArchiveError(f"invalid archive path: {name!r}")
    if name.startswith("/") or any(part in ("", ".", "..") for part in name.rstrip("/").split("/")):
        raise ArchiveError(f"unsafe archive path: {name!r}")
    path = PurePosixPath(name)
    if len(path.parts) > limits.max_depth or ":" in path.parts[0]:
        raise ArchiveError(f"unsafe archive path: {name!r}")
    return path


def _copy_file(stream: IO[bytes], target: Path, expected: int, limits: ArchiveLimits) -> str:
    digest = hashlib.sha256()
    copied = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as output:
        while chunk := stream.read(min(1024 * 1024, limits.max_file_bytes - copied + 1)):
            copied += len(chunk)
            if copied > expected or copied > limits.max_file_bytes:
                raise ArchiveError("archive member exceeded its declared size")
            output.write(chunk)
            digest.update(chunk)
    if copied != expected:
        raise ArchiveError("archive member shorter than declared size")
    return digest.hexdigest()


def _check_members(
    members: Iterable[tuple[str, int, bool]], limits: ArchiveLimits
) -> list[tuple[PurePosixPath, int, bool]]:
    checked: list[tuple[PurePosixPath, int, bool]] = []
    seen: set[str] = set()
    total = 0
    files = 0
    for name, size, directory in members:
        path = _safe_path(name, limits)
        key = path.as_posix()
        if key in seen:
            raise ArchiveError(f"duplicate archive path: {key}")
        seen.add(key)
        if not directory:
            files += 1
            total += size
            if size > limits.max_file_bytes or total > limits.max_total_bytes:
                raise ArchiveError("archive exceeds expanded-size limits")
        if files > limits.max_files:
            raise ArchiveError("archive contains too many files")
        checked.append((path, size, directory))
    file_paths = {path.as_posix() for path, _, directory in checked if not directory}
    for path, _, _ in checked:
        if any(
            parent.as_posix() in file_paths
            for parent in path.parents
            if parent != PurePosixPath(".")
        ):
            raise ArchiveError("archive file is also a parent directory")
    return checked


def extract_archive(
    archive: Path, destination: Path, kind: ArtifactKind,
    *, limits: ArchiveLimits | None = None,
) -> list[ExtractedFile]:
    """Validate first, then write into a fresh directory and atomically publish it."""
    policy = limits or ArchiveLimits()
    if archive.stat().st_size > policy.max_archive_bytes:
        raise ArchiveError("archive exceeds compressed-size limit")
    if destination.exists() or destination.is_symlink():
        raise ArchiveError("destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".extract-", dir=destination.parent))
    try:
        if kind == ArtifactKind.PYPI_WHEEL or (
            kind == ArtifactKind.PYPI_SDIST and zipfile.is_zipfile(archive)
        ):
            result = _extract_zip(archive, temp, policy)
        elif kind in (ArtifactKind.NPM_TARBALL, ArtifactKind.PYPI_SDIST):
            result = _extract_tar(archive, temp, policy)
        else:
            raise ArchiveError(f"unsupported artifact kind: {kind}")
        os.replace(temp, destination)
        return result
    except (OSError, tarfile.TarError, zipfile.BadZipFile, RuntimeError) as exc:
        raise ArchiveError(f"archive extraction failed: {exc}") from exc
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def _extract_tar(archive: Path, root: Path, limits: ArchiveLimits) -> list[ExtractedFile]:
    with tarfile.open(archive, "r:*") as container:
        members = container.getmembers()
        for member in members:
            if not (member.isfile() or member.isdir()):
                raise ArchiveError(f"unsupported tar member: {member.name}")
        checked = _check_members(
            ((member.name, member.size, member.isdir()) for member in members), limits
        )
        output: list[ExtractedFile] = []
        for member, (path, size, directory) in zip(members, checked, strict=True):
            target = root.joinpath(*path.parts)
            if directory:
                target.mkdir(parents=True, exist_ok=True)
                continue
            stream = container.extractfile(member)
            if stream is None:
                raise ArchiveError("tar member could not be opened")
            with stream:
                digest = _copy_file(stream, target, size, limits)
            output.append(ExtractedFile(path.as_posix(), digest, size))
        return sorted(output, key=lambda item: item.path)


def _extract_zip(archive: Path, root: Path, limits: ArchiveLimits) -> list[ExtractedFile]:
    with zipfile.ZipFile(archive) as container:
        members = container.infolist()
        for member in members:
            mode = member.external_attr >> 16
            file_type = stat.S_IFMT(mode)
            if file_type not in (0, stat.S_IFREG, stat.S_IFDIR) or member.flag_bits & 1:
                raise ArchiveError(f"unsupported or encrypted zip member: {member.filename}")
        checked = _check_members(
            ((member.filename, member.file_size, member.is_dir()) for member in members), limits
        )
        output: list[ExtractedFile] = []
        for member, (path, size, directory) in zip(members, checked, strict=True):
            target = root.joinpath(*path.parts)
            if directory:
                target.mkdir(parents=True, exist_ok=True)
                continue
            with container.open(member) as stream:
                digest = _copy_file(stream, target, size, limits)
            output.append(ExtractedFile(path.as_posix(), digest, size))
        return sorted(output, key=lambda item: item.path)
