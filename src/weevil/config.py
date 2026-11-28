"""Immutable per-run settings and canonical configuration digest."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RunConfig:
    max_seconds: int = 3600
    max_tokens: int = 250_000
    max_artifact_bytes: int = 100_000_000

    def __post_init__(self) -> None:
        for name in ("max_seconds", "max_tokens", "max_artifact_bytes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")

    def to_json(self) -> str:
        return json.dumps(
            {
                "max_seconds": self.max_seconds,
                "max_tokens": self.max_tokens,
                "max_artifact_bytes": self.max_artifact_bytes,
            },
            sort_keys=True,
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str) -> RunConfig:
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("configuration must be an object")
        return cls(**value)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.to_json().encode()).hexdigest()
