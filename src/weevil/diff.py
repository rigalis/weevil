"""Deterministic file and manifest comparisons between extracted releases."""

from __future__ import annotations

import difflib
import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass
from itertools import islice
from pathlib import Path
from typing import Any

_MAX_PREVIEW_BYTES = 128_000
_MAX_PREVIEW_LINES = 120
_MAX_FILE_BYTES = 20_000_000
_MAX_TOTAL_BYTES = 200_000_000
_MAX_FILES = 10_000


@dataclass(frozen=True, slots=True)
class FileChange:
    path: str
    status: str
    before_sha256: str | None
    after_sha256: str | None
    before_bytes: int
    after_bytes: int
    binary: bool
    line_delta: int | None
    preview: str | None


@dataclass(frozen=True, slots=True)
class ManifestChange:
    path: str
    field: str
    before: str | None
    after: str | None


@dataclass(frozen=True, slots=True)
class TreeDiff:
    baseline_root: str | None
    target_root: str | None
    files: tuple[FileChange, ...]
    manifest: tuple[ManifestChange, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_root": self.baseline_root,
            "target_root": self.target_root,
            "files": [asdict(item) for item in self.files],
            "manifest": [asdict(item) for item in self.manifest],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))


def _snapshot(root: Path) -> tuple[str | None, dict[str, bytes]]:
    if not root.is_dir():
        raise ValueError(f"extracted tree does not exist: {root}")
    paths = sorted(path for path in root.rglob("*") if path.is_file() or path.is_symlink())
    if any(path.is_symlink() for path in paths):
        raise ValueError("extracted tree contains a symbolic link")
    if len(paths) > _MAX_FILES:
        raise ValueError("extracted tree contains too many files")
    relative = [path.relative_to(root).as_posix() for path in paths]
    top = {name.split("/", 1)[0] for name in relative}
    strip = next(iter(top)) if len(top) == 1 and all("/" in name for name in relative) else None
    result: dict[str, bytes] = {}
    total = 0
    for path, name in zip(paths, relative, strict=True):
        size = path.stat().st_size
        total += size
        if size > _MAX_FILE_BYTES or total > _MAX_TOTAL_BYTES:
            raise ValueError(f"file exceeds diff limit: {name}")
        normalized = name.split("/", 1)[1] if strip is not None else name
        if normalized in result:
            raise ValueError(f"duplicate normalized path: {normalized}")
        result[normalized] = path.read_bytes()
    return strip, result


def _text(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _preview(before: str, after: str, path: str) -> str:
    if len(before.encode()) + len(after.encode()) > _MAX_PREVIEW_BYTES:
        return "[preview omitted: file too large]"
    lines = difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile=f"before/{path}", tofile=f"after/{path}", n=3,
    )
    selected = list(islice(lines, _MAX_PREVIEW_LINES + 1))
    if len(selected) > _MAX_PREVIEW_LINES:
        selected = selected[:_MAX_PREVIEW_LINES] + ["[preview truncated]\n"]
    return "".join(selected)


def _manifest_fields(path: str, data: bytes) -> dict[str, str]:
    if path == "package.json":
        try:
            value = json.loads(data)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        if not isinstance(value, dict):
            return {}
        fields: dict[str, str] = {}
        for group in ("scripts", "dependencies", "devDependencies", "optionalDependencies"):
            entries = value.get(group)
            if isinstance(entries, dict):
                for key, item in entries.items():
                    if isinstance(key, str):
                        fields[f"{group}.{key}"] = json.dumps(item, sort_keys=True)
        return fields
    if path == "pyproject.toml":
        try:
            value = tomllib.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {}
        fields = {}
        for group in ("build-system", "project"):
            entries = value.get(group, {})
            if isinstance(entries, dict):
                keys = ("build-backend", "requires") if group == "build-system" else (
                    "dependencies", "scripts", "entry-points",
                )
                for key in keys:
                    if key in entries:
                        fields[f"{group}.{key}"] = json.dumps(entries[key], sort_keys=True)
        return fields
    return {}


def compare_trees(baseline: Path, target: Path) -> TreeDiff:
    """Compare exact extracted bytes without executing either package."""
    before_root, before = _snapshot(baseline)
    after_root, after = _snapshot(target)
    files: list[FileChange] = []
    manifest: list[ManifestChange] = []
    for path in sorted(before.keys() | after.keys()):
        old = before.get(path)
        new = after.get(path)
        if old == new:
            continue
        old_bytes = old or b""
        new_bytes = new or b""
        old_text = _text(old_bytes)
        new_text = _text(new_bytes)
        binary = old_text is None or new_text is None
        files.append(FileChange(
            path=path, status="added" if old is None else "removed" if new is None else "modified",
            before_sha256=hashlib.sha256(old).hexdigest() if old is not None else None,
            after_sha256=hashlib.sha256(new).hexdigest() if new is not None else None,
            before_bytes=len(old_bytes), after_bytes=len(new_bytes), binary=binary,
            line_delta=(len(new_text.splitlines()) - len(old_text.splitlines()))
            if not binary and old_text is not None and new_text is not None else None,
            preview=_preview(old_text, new_text, path)
            if not binary and old_text is not None and new_text is not None else None,
        ))
        old_fields = _manifest_fields(path, old_bytes)
        new_fields = _manifest_fields(path, new_bytes)
        for field in sorted(old_fields.keys() | new_fields.keys()):
            if old_fields.get(field) != new_fields.get(field):
                manifest.append(ManifestChange(
                    path, field, old_fields.get(field), new_fields.get(field)
                ))
    return TreeDiff(before_root, after_root, tuple(files), tuple(manifest))
