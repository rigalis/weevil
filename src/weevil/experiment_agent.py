"""Allowlisted model experiments with dedupe, bounded dispatch, and feedback."""

from __future__ import annotations

import json
import re
from typing import Protocol

from .agent_runtime import AgentRuntime, ExperimentProposal
from .agent_tools import TOOL_SCHEMAS
from .models import Artifact, Ecosystem, Post
from .npm_scenarios import run_npm_scenarios
from .pypi_scenarios import run_pypi_scenarios
from .storage import BlobStore
from .worker import DockerWorker

_SCENARIOS = {
    Ecosystem.NPM: {"npm_install", "npm_import"},
    Ecosystem.PYPI: {"pypi_build", "pypi_build_import", "pypi_import", "pypi_cli"},
}
_MODULE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_CONSOLE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*$")


class ExperimentDispatcher(Protocol):
    def dispatch(self, proposal: ExperimentProposal) -> tuple[str, ...]: ...


class WorkerExperimentDispatcher:
    """Route one named scenario to the existing offline worker."""

    def __init__(self, runtime: AgentRuntime, worker: DockerWorker) -> None:
        self.runtime = runtime
        self.worker = worker

    def dispatch(self, proposal: ExperimentProposal) -> tuple[str, ...]:
        run_dir = self.runtime.tools.run_dir
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
        artifacts = tuple(Artifact.from_json(json.dumps(raw))
                          for raw in manifest["target_artifacts"])
        record = self.runtime.store.get_investigation(self.runtime.investigation_id)
        if record is None:
            raise ValueError("investigation does not exist")
        blobs = BlobStore(run_dir / "blobs")
        if record.ecosystem == Ecosystem.NPM:
            if proposal.module is not None or proposal.console is not None:
                raise ValueError("npm scenario accepts no Python entry point")
            npm_results = run_npm_scenarios(
                run_dir, record.id, artifacts[0], (), blobs, self.runtime.store,
                self.worker, budget=self.runtime.budget,
                modes=(proposal.scenario.removeprefix("npm_"),),
            )
            return tuple(item.experiment_id for item in npm_results)
        else:
            if proposal.module is None:
                raise ValueError("PyPI scenario requires an import module")
            pypi_results = run_pypi_scenarios(
                run_dir, record.id, artifacts, blobs, self.runtime.store,
                self.worker, module=proposal.module, console=proposal.console,
                budget=self.runtime.budget,
                modes=(proposal.scenario.removeprefix("pypi_"),),
            )
            return tuple(item.experiment_id for item in pypi_results)


def _valid_proposal(runtime: AgentRuntime, proposal: ExperimentProposal) -> bool:
    record = runtime.store.get_investigation(runtime.investigation_id)
    if record is None or proposal.scenario not in _SCENARIOS[record.ecosystem]:
        return False
    if len(proposal.scenario) > 30:
        return False
    if proposal.module is not None and (
        len(proposal.module) > 120 or _MODULE.fullmatch(proposal.module) is None
    ):
        return False
    if proposal.console is not None and (
        len(proposal.console) > 120 or _CONSOLE.fullmatch(proposal.console) is None
    ):
        return False
    return True


async def run_experiment_agent(runtime: AgentRuntime,
                               dispatcher: ExperimentDispatcher,
                               *, max_new: int = 2) -> tuple[Post, ...]:
    """Request at most two distinct scenarios, then give their observations back."""
    if not 0 <= max_new <= 2:
        raise ValueError("max_new must be 0..2")
    runtime.budget.check()
    seed: tuple[dict[str, object], ...] = ({"kind": "instruction", "text":
             "Choose allowlisted npm_install/npm_import or pypi_build/pypi_import/"
             "pypi_cli scenarios. No arbitrary commands. Cite evidence IDs."},
            {"kind": "tool_result", "name": "facts", "result": runtime.tools.call("facts", {})})
    reply = await runtime.model.respond("experiment_plan", seed, TOOL_SCHEMAS)
    runtime.record_usage("experiment_plan", reply)
    posts = [runtime.post("experiment", claim) for claim in reply.claims[:3]]
    existing = {item.scenario for item in runtime.store.list_experiments(runtime.investigation_id)}
    requested: set[str] = set()
    observations: list[dict[str, object]] = []
    for proposal in reply.experiments:
        if len(requested) >= max_new:
            break
        if (not _valid_proposal(runtime, proposal) or proposal.scenario in existing
                or proposal.scenario in requested):
            continue
        runtime.budget.check()
        requested.add(proposal.scenario)
        for experiment_id in dispatcher.dispatch(proposal):
            observations.append({"kind": "tool_result", "name": "trace",
                                 "result": runtime.tools.call(
                                     "trace", {"experiment_id": experiment_id, "limit": 20}
                                 )})
    if observations:
        posts.extend(await runtime.run_role(
            "experiment", brief="Interpret only observed results; cite event or fact IDs.",
            context=tuple(observations),
        ))
    return tuple(posts)
