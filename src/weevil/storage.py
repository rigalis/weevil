"""Durable evidence records and content-addressed artifact bytes."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import time
from dataclasses import replace
from importlib import resources
from pathlib import Path
from typing import BinaryIO, Self

from .models import (
    Artifact,
    Event,
    Experiment,
    Fact,
    Finding,
    Investigation,
    InvestigationState,
    Post,
    Usage,
)

SCHEMA_VERSION = 1
CHUNK_SIZE = 1024 * 1024


class EvidenceStore:
    """SQLite storage; immutable evidence is enforced by database triggers."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(self.path)
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        version = self._connection.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            self._connection.close()
            raise ValueError(f"database schema {version} is newer than supported {SCHEMA_VERSION}")
        if version < SCHEMA_VERSION:
            schema = resources.files("weevil").joinpath("schema.sql").read_text()
            self._connection.executescript(schema)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._connection.close()

    def add_investigation(self, record: Investigation) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO investigations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.id,
                    record.ecosystem.value,
                    record.package,
                    record.version,
                    record.state.value,
                    record.config_sha256,
                    record.created_at,
                    record.updated_at,
                    record.to_json(),
                ),
            )

    def get_investigation(self, investigation_id: str) -> Investigation | None:
        row = self._connection.execute(
            "SELECT payload FROM investigations WHERE id = ?", (investigation_id,)
        ).fetchone()
        return Investigation.from_json(row[0]) if row is not None else None

    def set_investigation_state(
        self, investigation_id: str, state: InvestigationState
    ) -> Investigation:
        current = self.get_investigation(investigation_id)
        if current is None:
            raise ValueError("investigation does not exist")
        updated = replace(current, state=state, updated_at=time.time())
        with self._connection:
            self._connection.execute(
                "UPDATE investigations SET state = ?, updated_at = ?, payload = ? WHERE id = ?",
                (updated.state.value, updated.updated_at, updated.to_json(), investigation_id),
            )
        return updated

    def add_artifact(self, record: Artifact) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO artifacts VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.sha256,
                    record.ecosystem.value,
                    record.package,
                    record.version,
                    record.kind.value,
                    record.to_json(),
                ),
            )

    def get_artifact(self, sha256: str) -> Artifact | None:
        row = self._connection.execute(
            "SELECT payload FROM artifacts WHERE sha256 = ?", (sha256,)
        ).fetchone()
        return Artifact.from_json(row[0]) if row is not None else None

    def list_artifacts(self, ecosystem: str, package: str, version: str) -> list[Artifact]:
        rows = self._connection.execute(
            "SELECT payload FROM artifacts WHERE ecosystem = ? AND package = ? AND version = ?",
            (ecosystem, package, version),
        )
        return [Artifact.from_json(row[0]) for row in rows]

    def add_fact(self, record: Fact) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO facts VALUES (?, ?, ?, ?, ?)",
                (
                    record.id,
                    record.investigation_id,
                    record.artifact_sha256,
                    record.kind,
                    record.to_json(),
                ),
            )

    def list_facts(self, investigation_id: str) -> list[Fact]:
        rows = self._connection.execute(
            "SELECT payload FROM facts WHERE investigation_id = ? ORDER BY id", (investigation_id,)
        )
        return [Fact.from_json(row[0]) for row in rows]

    def add_experiment(self, record: Experiment) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO experiments VALUES (?, ?, ?, ?, ?)",
                (
                    record.id,
                    record.investigation_id,
                    record.artifact_sha256,
                    record.status.value,
                    record.to_json(),
                ),
            )

    def get_experiment(self, experiment_id: str) -> Experiment | None:
        row = self._connection.execute(
            "SELECT payload FROM experiments WHERE id = ?", (experiment_id,)
        ).fetchone()
        return Experiment.from_json(row[0]) if row is not None else None

    def list_experiments(self, investigation_id: str) -> list[Experiment]:
        rows = self._connection.execute(
            "SELECT payload FROM experiments WHERE investigation_id = ? ORDER BY id",
            (investigation_id,),
        )
        return [Experiment.from_json(row[0]) for row in rows]

    def add_event(self, record: Event) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?)",
                (record.id, record.experiment_id, record.operation, record.to_json()),
            )

    def list_events(self, experiment_id: str) -> list[Event]:
        rows = self._connection.execute(
            "SELECT payload FROM events WHERE experiment_id = ? ORDER BY id", (experiment_id,)
        )
        return [Event.from_json(row[0]) for row in rows]

    def add_post(self, record: Post) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO posts VALUES (?, ?, ?, ?, ?)",
                (
                    record.id,
                    record.investigation_id,
                    record.agent,
                    record.created_at,
                    record.to_json(),
                ),
            )

    def list_posts(self, investigation_id: str) -> list[Post]:
        rows = self._connection.execute(
            "SELECT payload FROM posts WHERE investigation_id = ? ORDER BY created_at, id",
            (investigation_id,),
        )
        return [Post.from_json(row[0]) for row in rows]

    def add_finding(self, record: Finding) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO findings VALUES (?, ?, ?, ?)",
                (record.id, record.investigation_id, record.status.value, record.to_json()),
            )

    def list_findings(self, investigation_id: str) -> list[Finding]:
        rows = self._connection.execute(
            "SELECT payload FROM findings WHERE investigation_id = ? ORDER BY id",
            (investigation_id,),
        )
        return [Finding.from_json(row[0]) for row in rows]

    def add_usage(self, record: Usage) -> None:
        with self._connection:
            self._connection.execute(
                "INSERT INTO usage VALUES (?, ?, ?, ?)",
                (record.id, record.investigation_id, record.agent, record.to_json()),
            )

    def total_tokens(self, investigation_id: str) -> int:
        rows = self._connection.execute(
            "SELECT payload FROM usage WHERE investigation_id = ?", (investigation_id,)
        )
        total = 0
        for row in rows:
            record = Usage.from_json(row[0])
            total += record.tokens_in + record.tokens_out
        return total


class BlobStore:
    """Stores exact bytes under their SHA-256 digest, without interpreting them."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, sha256: str) -> Path:
        if len(sha256) != 64 or any(char not in "0123456789abcdef" for char in sha256):
            raise ValueError("invalid lowercase SHA-256 digest")
        return self.root / sha256[:2] / sha256

    def import_stream(self, stream: BinaryIO, *, max_bytes: int) -> tuple[str, int]:
        """Copy a bounded stream atomically and return (digest, byte count)."""
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        digest = hashlib.sha256()
        size = 0
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=self.root, prefix=".incoming-", delete=False
            ) as tmp:
                temp_path = Path(tmp.name)
                while chunk := stream.read(min(CHUNK_SIZE, max_bytes - size + 1)):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError(f"artifact exceeds {max_bytes} bytes")
                    digest.update(chunk)
                    tmp.write(chunk)
            sha256 = digest.hexdigest()
            destination = self.path_for(sha256)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                if self.verify(sha256) is False:
                    os.replace(temp_path, destination)
                    temp_path = None
            else:
                os.replace(temp_path, destination)
                temp_path = None
            return sha256, size
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def verify(self, sha256: str) -> bool:
        path = self.path_for(sha256)
        digest = hashlib.sha256()
        try:
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
                    digest.update(chunk)
        except FileNotFoundError:
            return False
        return digest.hexdigest() == sha256
