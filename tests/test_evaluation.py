import asyncio
import json
import time
from pathlib import Path

from weevil.agent_runtime import AgentClaim, AgentRuntime, ModelReply
from weevil.agent_tools import EvidenceTools
from weevil.budget import RunBudget
from weevil.config import RunConfig
from weevil.evaluation import evaluate_mode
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
)
from weevil.storage import EvidenceStore


class ScriptedModel:
    async def respond(self, role: str, messages: tuple[dict[str, object], ...],
                      schemas: object) -> ModelReply:
        if role in ("single", "diff", "provenance"):
            assert "event-1" in str(messages)
            return ModelReply((AgentClaim("observed decoy", ("event-1",)),),
                              tokens_in=10, tokens_out=5)
        if role == "skeptic":
            post_id = messages[1]["items"][0]["id"]  # type: ignore[index]
            return ModelReply((AgentClaim("challenge", ("fact-1",), post_id),),
                              tokens_in=10, tokens_out=5)
        return ModelReply(tokens_in=10, tokens_out=5)


def test_modes_share_evidence_and_respect_token_cap(tmp_path: Path) -> None:
    results = []
    for mode in ("static", "single", "multi"):
        run_dir = tmp_path / mode
        run_dir.mkdir()
        now = time.time()
        config = RunConfig(max_seconds=60, max_tokens=100)
        (run_dir / "static.json").write_text(json.dumps({
            "investigation_id": "run", "artifacts": [],
        }))
        with EvidenceStore(run_dir / "evidence.db") as store:
            store.add_investigation(Investigation("run", Ecosystem.PYPI, "pkg", "1",
                                                InvestigationState.STATICALLY_ANALYZED,
                                                config.sha256, now, now))
            store.add_artifact(Artifact("b" * 64, Ecosystem.PYPI, "pkg", "1",
                                        ArtifactKind.PYPI_WHEEL, "pkg.whl", 1,
                                        "file:///pkg.whl", now))
            store.add_fact(Fact("fact-1", "run", "b" * 64, "network_call", "urlopen"))
            store.add_experiment(Experiment("experiment-1", "run", "pypi_import",
                                            "image", "b" * 64,
                                            ExperimentStatus.COMPLETED, now))
            store.add_event(Event("event-1", "experiment-1", now, 1,
                                  "decoy_exfiltration", "/collect"))
            runtime = AgentRuntime("run", store, EvidenceTools(run_dir, "run", store),
                                   ScriptedModel(), RunBudget(config, now))
            results.append(asyncio.run(evaluate_mode(mode, runtime)))
    assert all(item.positive for item in results)
    assert results[0].tokens_used == 0
    assert results[1].tokens_used == 15
    assert results[2].tokens_used <= 100
