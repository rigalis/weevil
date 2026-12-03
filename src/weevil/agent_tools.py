"""Typed, bounded, read-only evidence views for untrusted agent requests."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any

from .archive import extract_archive
from .storage import BlobStore, EvidenceStore

TOOL_SCHEMAS: tuple[dict[str, Any], ...] = (
    {"name": "facts", "required": [], "properties": {"offset": "integer", "limit": "integer"}},
    {"name": "source_span", "required": ["artifact", "path", "start", "end"],
     "properties": {"artifact": "string", "path": "string", "start": "integer", "end": "integer"}},
    {"name": "history", "required": [], "properties": {"offset": "integer", "limit": "integer"}},
    {"name": "trace", "required": ["experiment_id"],
     "properties": {"experiment_id": "string", "offset": "integer", "limit": "integer"}},
)


def _page(arguments: dict[str, object]) -> tuple[int, int]:
    offset = arguments.get("offset", 0)
    limit = arguments.get("limit", 20)
    if (type(offset) is not int or type(limit) is not int or offset < 0
            or offset > 100_000 or not 1 <= limit <= 20):
        raise ValueError("offset must be 0..100000 and limit must be 1..20")
    return offset, limit


class EvidenceTools:
    """Dispatch only declared reads within one investigation."""

    def __init__(self, run_dir: Path, investigation_id: str, store: EvidenceStore) -> None:
        self.run_dir = run_dir
        self.investigation_id = investigation_id
        self.store = store

    def call(self, name: str, arguments: dict[str, object]) -> dict[str, object]:
        schema = next((item for item in TOOL_SCHEMAS if item["name"] == name), None)
        if schema is None or not isinstance(arguments, dict):
            raise ValueError("unknown tool or invalid arguments")
        properties = schema["properties"]
        if set(arguments) - set(properties) or set(schema["required"]) - set(arguments):
            raise ValueError("tool arguments do not match schema")
        for key, value in arguments.items():
            expected = properties[key]
            if expected == "integer" and type(value) is not int:
                raise ValueError(f"{key} must be an integer")
            if expected == "string" and (not isinstance(value, str) or not value):
                raise ValueError(f"{key} must be nonempty text")
        if name == "facts":
            offset, limit = _page(arguments)
            facts = self.store.list_facts(self.investigation_id)
            return {"total": len(facts), "items": [
                {**item.to_dict(), "value": item.value[:500]}
                for item in facts[offset:offset + limit]
            ]}
        if name == "trace":
            offset, limit = _page(arguments)
            experiment_id = str(arguments["experiment_id"])
            experiment = self.store.get_experiment(experiment_id)
            if experiment is None or experiment.investigation_id != self.investigation_id:
                raise ValueError("experiment is not in this investigation")
            events = self.store.list_events(experiment_id)
            return {"experiment": experiment.to_dict(), "total": len(events),
                    "items": [item.to_dict() for item in events[offset:offset + limit]]}
        if name == "history":
            offset, limit = _page(arguments)
            report = self._static_report()
            comparisons = [
                {"artifact": entry["artifact_sha256"], "version": comparison["version"],
                 "baseline": comparison["sha256"],
                 "files": [
                     {"path": change["path"], "status": change["status"],
                      "before_sha256": change["before_sha256"],
                      "after_sha256": change["after_sha256"]}
                     for change in comparison["diff"]["files"][:10]
                 ], "file_count": len(comparison["diff"]["files"])}
                for entry in report["artifacts"] for comparison in entry["comparisons"]
            ]
            return {"total": len(comparisons), "items": comparisons[offset:offset + limit]}
        return self._source_span(arguments)

    def _static_report(self) -> dict[str, Any]:
        path = self.run_dir / "static.json"
        with path.open("rb") as stream:
            data = stream.read(16_000_001)
        if len(data) > 16_000_000:
            raise ValueError("static report exceeds agent view limit")
        report: dict[str, Any] = json.loads(data)
        if report.get("investigation_id") != self.investigation_id:
            raise ValueError("static report belongs to another investigation")
        return report

    def _source_span(self, arguments: dict[str, object]) -> dict[str, object]:
        artifact_id = str(arguments["artifact"])
        path = str(arguments["path"])
        assert isinstance(arguments["start"], int)
        assert isinstance(arguments["end"], int)
        start = arguments["start"]
        end = arguments["end"]
        parts = PurePosixPath(path).parts
        if (path.startswith("/") or "\\" in path or "\x00" in path
                or len(path.encode()) > 512 or not parts
                or any(part in (".", "..") for part in parts)
                or not 1 <= start <= end <= start + 49 or end > 100_000):
            raise ValueError("invalid source span")
        report = self._static_report()
        allowed = {entry["artifact_sha256"] for entry in report["artifacts"]}
        if artifact_id not in allowed:
            raise ValueError("artifact is not in this investigation")
        artifact = self.store.get_artifact(artifact_id)
        blobs = BlobStore(self.run_dir / "blobs")
        if artifact is None or not blobs.verify(artifact_id):
            raise ValueError("artifact is unavailable or corrupt")
        with tempfile.TemporaryDirectory(prefix="source-view-") as temporary:
            root = Path(temporary) / "root"
            extract_archive(blobs.path_for(artifact_id), root, artifact.kind)
            selected = root.joinpath(*parts)
            if not selected.is_file():
                roots = [item for item in root.iterdir() if item.is_dir()]
                if len(roots) == 1:
                    selected = roots[0].joinpath(*parts)
            if not selected.is_file():
                raise ValueError("source path not found")
            with selected.open("rb") as stream:
                data = stream.read(256_001)
            if len(data) > 256_000:
                raise ValueError("source file exceeds view limit")
            lines = data.decode("utf-8", errors="replace").splitlines()
            excerpt = "\n".join(f"{number}: {lines[number - 1][:300]}"
                                for number in range(start, min(end, len(lines)) + 1))
            return {"artifact": artifact_id, "path": path, "start": start,
                    "end": end, "total_lines": len(lines), "text": excerpt[:16_000]}
