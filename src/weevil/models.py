"""Typed, JSON-serializable records shared by acquisition and investigation."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any, Self

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class Ecosystem(StrEnum):
    NPM = "npm"
    PYPI = "pypi"


class InvestigationState(StrEnum):
    QUEUED = "queued"
    ACQUIRED = "acquired"
    STATICALLY_ANALYZED = "statically_analyzed"
    EXPERIMENTS_PLANNED = "experiments_planned"
    EXPERIMENTS_RUN = "experiments_run"
    CHALLENGED = "challenged"
    REPORTED = "reported"
    PARTIAL = "partial"


class ArtifactKind(StrEnum):
    NPM_TARBALL = "npm_tarball"
    PYPI_WHEEL = "pypi_wheel"
    PYPI_SDIST = "pypi_sdist"


class ExperimentStatus(StrEnum):
    PLANNED = "planned"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class FindingStatus(StrEnum):
    OBSERVED = "observed"
    SUSPICIOUS = "suspicious"
    BENIGN_EXPLANATION = "benign_explanation"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True, slots=True)
class JsonRecord:
    """Small stable wire format; constructors validate reconstructed records."""

    def to_dict(self) -> dict[str, Any]:
        # JSON has arrays, not tuples, and enum wire values are plain strings.
        return {key: _jsonable(value) for key, value in asdict(self).items()}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> Self:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("record must be a JSON object")
        return cls(**value)


def _jsonable(value: Any) -> Any:
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, (tuple, list)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    return value


def _require_text(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be nonempty text")


def _require_sha256(value: str, field: str) -> None:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{field} must be a lowercase SHA-256 digest")


def _require_nonnegative(value: int | float, field: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{field} must be nonnegative")


@dataclass(frozen=True, slots=True)
class Investigation(JsonRecord):
    id: str
    ecosystem: Ecosystem
    package: str
    version: str
    state: InvestigationState
    config_sha256: str
    created_at: float
    updated_at: float

    def __post_init__(self) -> None:
        _require_text(self.id, "id")
        _require_text(self.package, "package")
        _require_text(self.version, "version")
        _require_sha256(self.config_sha256, "config_sha256")
        _require_nonnegative(self.created_at, "created_at")
        _require_nonnegative(self.updated_at, "updated_at")
        object.__setattr__(self, "ecosystem", Ecosystem(self.ecosystem))
        object.__setattr__(self, "state", InvestigationState(self.state))


@dataclass(frozen=True, slots=True)
class Artifact(JsonRecord):
    sha256: str
    ecosystem: Ecosystem
    package: str
    version: str
    kind: ArtifactKind
    filename: str
    size: int
    source_url: str
    retrieved_at: float

    def __post_init__(self) -> None:
        _require_sha256(self.sha256, "sha256")
        for field in ("package", "version", "filename", "source_url"):
            _require_text(getattr(self, field), field)
        _require_nonnegative(self.size, "size")
        _require_nonnegative(self.retrieved_at, "retrieved_at")
        object.__setattr__(self, "ecosystem", Ecosystem(self.ecosystem))
        object.__setattr__(self, "kind", ArtifactKind(self.kind))


@dataclass(frozen=True, slots=True)
class Fact(JsonRecord):
    id: str
    investigation_id: str
    artifact_sha256: str
    kind: str
    value: str
    path: str | None = None
    line: int | None = None
    column: int | None = None
    end_line: int | None = None
    end_column: int | None = None

    def __post_init__(self) -> None:
        for field in ("id", "investigation_id", "kind", "value"):
            _require_text(getattr(self, field), field)
        _require_sha256(self.artifact_sha256, "artifact_sha256")
        if self.line is not None and (isinstance(self.line, bool) or self.line < 1):
            raise ValueError("line must be positive")
        for field in ("column", "end_column"):
            value = getattr(self, field)
            if value is not None and (isinstance(value, bool) or value < 1):
                raise ValueError(f"{field} must be positive")
        if self.end_line is not None and (
            isinstance(self.end_line, bool) or self.end_line < (self.line or 1)
        ):
            raise ValueError("end_line must follow line")


@dataclass(frozen=True, slots=True)
class Experiment(JsonRecord):
    id: str
    investigation_id: str
    scenario: str
    image_digest: str
    artifact_sha256: str
    status: ExperimentStatus
    created_at: float
    completed_at: float | None = None
    exit_code: int | None = None

    def __post_init__(self) -> None:
        for field in ("id", "investigation_id", "scenario", "image_digest"):
            _require_text(getattr(self, field), field)
        _require_sha256(self.artifact_sha256, "artifact_sha256")
        _require_nonnegative(self.created_at, "created_at")
        if self.completed_at is not None:
            _require_nonnegative(self.completed_at, "completed_at")
        object.__setattr__(self, "status", ExperimentStatus(self.status))


@dataclass(frozen=True, slots=True)
class Event(JsonRecord):
    id: str
    experiment_id: str
    observed_at: float
    pid: int
    operation: str
    target: str
    data_sha256: str | None = None

    def __post_init__(self) -> None:
        for field in ("id", "experiment_id", "operation", "target"):
            _require_text(getattr(self, field), field)
        _require_nonnegative(self.observed_at, "observed_at")
        _require_nonnegative(self.pid, "pid")
        if self.data_sha256 is not None:
            _require_sha256(self.data_sha256, "data_sha256")


@dataclass(frozen=True, slots=True)
class Post(JsonRecord):
    id: str
    investigation_id: str
    agent: str
    claim: str
    evidence_ids: tuple[str, ...]
    created_at: float
    parent_post_id: str | None = None

    def __post_init__(self) -> None:
        for field in ("id", "investigation_id", "agent", "claim"):
            _require_text(getattr(self, field), field)
        _require_nonnegative(self.created_at, "created_at")
        object.__setattr__(self, "evidence_ids", tuple(self.evidence_ids))
        if any(not isinstance(item, str) or not item for item in self.evidence_ids):
            raise ValueError("evidence_ids must contain nonempty strings")


@dataclass(frozen=True, slots=True)
class Finding(JsonRecord):
    id: str
    investigation_id: str
    category: str
    status: FindingStatus
    summary: str
    supporting_ids: tuple[str, ...]
    contradicting_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        for field in ("id", "investigation_id", "category", "summary"):
            _require_text(getattr(self, field), field)
        object.__setattr__(self, "status", FindingStatus(self.status))
        object.__setattr__(self, "supporting_ids", tuple(self.supporting_ids))
        object.__setattr__(self, "contradicting_ids", tuple(self.contradicting_ids))


@dataclass(frozen=True, slots=True)
class Usage(JsonRecord):
    id: str
    investigation_id: str
    agent: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    cost_microusd: int

    def __post_init__(self) -> None:
        for field in ("id", "investigation_id", "agent", "model"):
            _require_text(getattr(self, field), field)
        for field in ("tokens_in", "tokens_out", "latency_ms", "cost_microusd"):
            _require_nonnegative(getattr(self, field), field)
