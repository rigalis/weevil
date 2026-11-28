import json

import pytest

from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Event,
    Experiment,
    ExperimentStatus,
    Fact,
    Finding,
    FindingStatus,
    Investigation,
    InvestigationState,
    JsonRecord,
    Post,
    Usage,
)

SHA = "a" * 64


@pytest.mark.parametrize(
    "record",
    [
        Investigation("i1", Ecosystem.NPM, "pkg", "1.0", InvestigationState.QUEUED, SHA, 1, 2),
        Artifact(
            SHA,
            Ecosystem.PYPI,
            "pkg",
            "1.0",
            ArtifactKind.PYPI_WHEEL,
            "x.whl",
            4,
            "https://example.test/x.whl",
            1,
        ),
        Fact("f1", "i1", SHA, "hook", "postinstall", "package.json", 3),
        Experiment("e1", "i1", "install", "sha256:image", SHA, ExperimentStatus.PLANNED, 1),
        Event("v1", "e1", 1, 10, "connect", "example.test"),
        Post("p1", "i1", "analyst", "changed hook", ("f1",), 1),
        Finding("g1", "i1", "credential_access", FindingStatus.SUSPICIOUS, "new read", ("f1",), ()),
        Usage("u1", "i1", "analyst", "test-model", 10, 20, 30, 40),
    ],
)
def test_records_round_trip_as_json(record: JsonRecord) -> None:
    raw = record.to_json()
    assert json.loads(raw) == record.to_dict()
    assert type(record).from_json(raw) == record


def test_invalid_digest_is_rejected() -> None:
    with pytest.raises(ValueError, match="SHA-256"):
        Artifact(
            "nope",
            Ecosystem.NPM,
            "pkg",
            "1",
            ArtifactKind.NPM_TARBALL,
            "pkg.tgz",
            1,
            "https://example.test",
            1,
        )


def test_invalid_json_shape_is_rejected() -> None:
    with pytest.raises(ValueError, match="JSON object"):
        Fact.from_json("[]")
