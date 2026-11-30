import asyncio
import json
import time
from pathlib import Path

import pytest

from weevil.agent_runtime import AgentClaim, AgentRuntime, ModelReply, run_specialists
from weevil.agent_tools import EvidenceTools
from weevil.budget import RunBudget
from weevil.config import RunConfig
from weevil.models import (
    Artifact,
    ArtifactKind,
    Ecosystem,
    Fact,
    Investigation,
    InvestigationState,
)
from weevil.storage import EvidenceStore


def _runtime(tmp_path: Path, model: object) -> tuple[AgentRuntime, EvidenceStore]:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    store = EvidenceStore(run_dir / "evidence.db")
    now = time.time()
    store.add_investigation(Investigation("run", Ecosystem.PYPI, "pkg", "1",
                                          InvestigationState.STATICALLY_ANALYZED,
                                          "a" * 64, now, now))
    store.add_artifact(Artifact("b" * 64, Ecosystem.PYPI, "pkg", "1",
                                ArtifactKind.PYPI_WHEEL, "pkg.whl", 1,
                                "file:///pkg.whl", now))
    store.add_fact(Fact("fact-1", "run", "b" * 64, "signal", "value"))
    (run_dir / "static.json").write_text(json.dumps({
        "investigation_id": "run", "artifacts": [],
    }))
    return AgentRuntime("run", store, EvidenceTools(run_dir, "run", store),
                        model, RunBudget(RunConfig(), now)), store  # type: ignore[arg-type]


def test_specialists_run_concurrently_and_cite_evidence(tmp_path: Path) -> None:
    class FakeModel:
        def __init__(self) -> None:
            self.waiting = 0
            self.both = asyncio.Event()

        async def respond(self, role: str, messages: object, schemas: object) -> ModelReply:
            self.waiting += 1
            if self.waiting == 2:
                self.both.set()
            await asyncio.wait_for(self.both.wait(), 1)
            return ModelReply((AgentClaim(role + " claim", ("fact-1",)),),
                              model="fake", tokens_in=5, tokens_out=7)

    model = FakeModel()
    runtime, store = _runtime(tmp_path, model)
    try:
        posts = asyncio.run(run_specialists(runtime))
        assert {item.agent for item in posts} == {"diff", "provenance"}
        assert all(item.evidence_ids == ("fact-1",) for item in posts)
        assert store.total_tokens("run") == 24
        with pytest.raises(ValueError, match="missing or foreign"):
            runtime.post("diff", AgentClaim("unsupported", ("missing",)))
    finally:
        store.close()
