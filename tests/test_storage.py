import io
import sqlite3

import pytest

from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Event,
    Experiment,
    ExperimentStatus,
    Fact,
    Investigation,
    InvestigationState,
    Post,
)
from weevil.storage import BlobStore, EvidenceStore

SHA = "a" * 64


def _seed(store: EvidenceStore) -> None:
    store.add_investigation(
        Investigation("run", Ecosystem.NPM, "pkg", "1", InvestigationState.QUEUED, SHA, 1, 1)
    )
    store.add_artifact(
        Artifact(
            SHA, Ecosystem.NPM, "pkg", "1", ArtifactKind.NPM_TARBALL,
            "pkg.tgz", 1, "https://example.test/pkg.tgz", 1,
        )
    )


def test_evidence_persists_and_is_append_only(tmp_path) -> None:
    db_path = tmp_path / "evidence.db"
    with EvidenceStore(db_path) as store:
        _seed(store)
        fact = Fact("fact1", "run", SHA, "lifecycle", "postinstall", "package.json", 2)
        store.add_fact(fact)
        store.add_post(Post("post1", "run", "analyst", "new lifecycle hook", ("fact1",), 2))
        store.add_experiment(
            Experiment(
                "experiment1", "run", "install", "sha256:image", SHA,
                ExperimentStatus.PLANNED, 2,
            )
        )
        store.add_event(Event("event1", "experiment1", 3, 101, "connect", "example.test"))
        assert store.get_investigation("run") is not None
        assert store.get_artifact(SHA) is not None
        assert store.list_facts("run") == [fact]
        assert store.list_events("experiment1")[0].operation == "connect"
        assert store.list_posts("run")[0].evidence_ids == ("fact1",)

    with sqlite3.connect(db_path) as raw:
        for statement in (
            "UPDATE facts SET kind = 'other' WHERE id = 'fact1'",
            "DELETE FROM facts WHERE id = 'fact1'",
            "UPDATE posts SET agent = 'other' WHERE id = 'post1'",
            "DELETE FROM events WHERE id = 'event1'",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="append only"):
                raw.execute(statement)


def test_foreign_keys_reject_orphan_evidence(tmp_path) -> None:
    with EvidenceStore(tmp_path / "evidence.db") as store:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            store.add_fact(Fact("fact1", "missing", SHA, "x", "y"))


def test_blob_store_is_content_addressed_and_bounded(tmp_path) -> None:
    blobs = BlobStore(tmp_path / "blobs")
    digest, size = blobs.import_stream(io.BytesIO(b"package bytes"), max_bytes=20)
    assert size == 13
    assert blobs.path_for(digest).read_bytes() == b"package bytes"
    assert blobs.verify(digest)
    with pytest.raises(ValueError, match="exceeds"):
        blobs.import_stream(io.BytesIO(b"too large"), max_bytes=4)
    assert list(blobs.root.glob(".incoming-*")) == []
