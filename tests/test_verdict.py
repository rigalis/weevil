import time
from pathlib import Path

from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Event,
    Experiment,
    ExperimentStatus,
    Fact,
    FindingStatus,
    Investigation,
    InvestigationState,
    Post,
)
from weevil.storage import EvidenceStore
from weevil.verdict import derive_findings, record_findings


def test_status_comes_from_evidence_and_challenge(tmp_path: Path) -> None:
    now = time.time()
    with EvidenceStore(tmp_path / "evidence.db") as store:
        store.add_investigation(Investigation("run", Ecosystem.PYPI, "pkg", "1",
                                            InvestigationState.CHALLENGED,
                                            "a" * 64, now, now))
        store.add_artifact(Artifact("b" * 64, Ecosystem.PYPI, "pkg", "1",
                                    ArtifactKind.PYPI_WHEEL, "pkg.whl", 1,
                                    "file:///pkg.whl", now))
        store.add_fact(Fact("fact-1", "run", "b" * 64, "network_call", "request"))
        store.add_experiment(Experiment("experiment-1", "run", "pypi_import", "image",
                                        "b" * 64, ExperimentStatus.COMPLETED, now))
        store.add_event(Event("event-1", "experiment-1", now, 1,
                              "network_connect", "127.0.0.1"))
        store.add_post(Post("post-static", "run", "diff", "definitely malware",
                            ("fact-1",), now))
        store.add_post(Post("post-observed", "run", "experiment", "probably safe",
                            ("event-1",), now + 1))
        before = derive_findings(store, "run")
        assert [item.status for item in before] == [
            FindingStatus.SUSPICIOUS, FindingStatus.OBSERVED,
        ]
        assert all("malware" not in item.summary for item in before)
        store.add_post(Post("post-challenge", "run", "skeptic", "plausible context",
                            ("fact-1",), now + 2, "post-static"))
        after = record_findings(store, "run")
        assert after[0].status == FindingStatus.INCONCLUSIVE
        assert after[0].contradicting_ids == ("fact-1",)
        assert after[1].status == FindingStatus.OBSERVED
        assert record_findings(store, "run") == after
        assert len(store.list_findings("run")) == 2
