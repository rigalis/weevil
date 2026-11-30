import json
import time
import zipfile
from pathlib import Path

import pytest

from weevil.agent_tools import EvidenceTools
from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Experiment,
    ExperimentStatus,
    Fact,
    Investigation,
    InvestigationState,
)
from weevil.storage import BlobStore, EvidenceStore


def test_typed_tools_are_bounded_and_scoped(tmp_path: Path) -> None:
    archive = tmp_path / "sample.whl"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("pkg/main.py", "one\ntwo\nthree\n")
    run_dir = tmp_path / "run"
    blobs = BlobStore(run_dir / "blobs")
    with archive.open("rb") as stream:
        sha, size = blobs.import_stream(stream, max_bytes=1000)
    now = time.time()
    with EvidenceStore(run_dir / "evidence.sqlite3") as store:
        store.add_investigation(Investigation("run", Ecosystem.PYPI, "sample", "1",
                                            InvestigationState.STATICALLY_ANALYZED,
                                            "a" * 64, now, now))
        store.add_artifact(Artifact(sha, Ecosystem.PYPI, "sample", "1",
                                    ArtifactKind.PYPI_WHEEL, archive.name, size,
                                    archive.as_uri(), now))
        store.add_fact(Fact("fact-1", "run", sha, "import", "pkg/main.py"))
        store.add_experiment(Experiment("other-experiment", "run", "pypi_import",
                                        "image", sha, ExperimentStatus.COMPLETED, now))
        (run_dir / "static.json").write_text(json.dumps({
            "investigation_id": "run", "artifacts": [{"artifact_sha256": sha,
                "comparisons": [{"version": "0", "sha256": "b" * 64,
                                 "diff": {"files": [{"path": "pkg/main.py",
                                                      "status": "added",
                                                      "before_sha256": None,
                                                      "after_sha256": sha}]}}]}],
        }))
        tools = EvidenceTools(run_dir, "run", store)
        assert tools.call("facts", {"limit": 1})["total"] == 1
        assert tools.call("history", {})["items"][0]["file_count"] == 1
        assert "2: two" in tools.call("source_span", {
            "artifact": sha, "path": "pkg/main.py", "start": 2, "end": 2,
        })["text"]
        assert tools.call("trace", {"experiment_id": "other-experiment"})["total"] == 0
        for name, arguments in [
            ("facts", {"limit": 51}), ("facts", {"limit": True}),
            ("facts", {"extra": 1}), ("trace", {"experiment_id": "missing"}),
            ("source_span", {"artifact": sha, "path": "../secret", "start": 1, "end": 1}),
        ]:
            with pytest.raises(ValueError):
                tools.call(name, arguments)
