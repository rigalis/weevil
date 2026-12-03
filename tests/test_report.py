import json
import time
from pathlib import Path

import pytest

from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Fact,
    Investigation,
    InvestigationState,
    Post,
)
from weevil.presentation import render_html, terminal_summary, write_html_report
from weevil.report import build_report, validate_report, write_report
from weevil.storage import EvidenceStore


def test_report_links_every_finding_to_evidence(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "manifest.json").write_text(json.dumps({
        "target_artifacts": [], "baselines": [], "source": "local",
    }))
    now = time.time()
    with EvidenceStore(run_dir / "evidence.db") as store:
        store.add_investigation(Investigation("run", Ecosystem.PYPI, "pkg", "1",
                                            InvestigationState.CHALLENGED,
                                            "a" * 64, now, now))
        store.add_artifact(Artifact("b" * 64, Ecosystem.PYPI, "pkg", "1",
                                    ArtifactKind.PYPI_WHEEL, "pkg.whl", 1,
                                    "file:///pkg.whl", now))
        store.add_fact(Fact("fact-1", "run", "b" * 64, "network_call", "request"))
        store.add_post(Post("post-1", "run", "diff", "a claim", ("fact-1",), now))
        report = build_report(run_dir, "run", store)
        assert report["summary"]["finding_statuses"] == {"suspicious": 1}
        assert report["findings"][0]["supporting_ids"] == ["fact-1"]
        assert "suspicious=1" in terminal_summary(report)
        report["facts"][0]["value"] = '<script>alert("x")</script>'
        html = render_html(report)
        assert "&lt;script&gt;" in html
        assert '<a href="#fact-1">fact-1</a>' in html
        assert "<script>" not in html
        assert write_html_report(run_dir / "report.html", report).is_file()
        path = write_report(run_dir, "run", store)
        assert json.loads(path.read_text())["schema_version"] == 1
        report["findings"][0]["supporting_ids"] = ["missing"]
        with pytest.raises(ValueError, match="missing evidence"):
            validate_report(report)
