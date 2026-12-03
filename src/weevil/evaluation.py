"""Common equal-cap evaluation API for static, single, and multi-agent modes."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Literal

from .agent_runtime import AgentRuntime, ExperimentProposal
from .orchestrator import run_harness
from .verdict import derive_findings

EvaluationMode = Literal["static", "single", "multi"]


@dataclass(frozen=True, slots=True)
class Prediction:
    mode: EvaluationMode
    positive: bool | None
    evidence_ids: tuple[str, ...]
    tokens_used: int
    elapsed_ms: int
    reason: str


class FrozenEvidenceDispatcher:
    """Keep the same precollected evidence available to each evaluation mode."""

    def dispatch(self, proposal: ExperimentProposal) -> tuple[str, ...]:
        return ()


async def evaluate_mode(mode: EvaluationMode, runtime: AgentRuntime) -> Prediction:
    """Run one mode in its own store with the same token and time ceilings."""
    if mode not in ("static", "single", "multi"):
        raise ValueError("unknown evaluation mode")
    started = time.monotonic()
    starting_tokens = runtime.budget.tokens_used
    events = {event.id: event for experiment in runtime.store.list_experiments(
        runtime.investigation_id
    ) for event in runtime.store.list_events(experiment.id)}
    if mode == "static":
        evidence = tuple(item.id for item in runtime.store.list_facts(
            runtime.investigation_id
        ) if item.kind == "network_call")
        positive: bool | None = bool(evidence)
        reason = "static network-call lead" if positive else "no static network-call lead"
    elif mode == "single":
        posts = await runtime.run_role(
            "single", brief="Assess observed behavior from evidence; cite exact IDs.",
            seed_tools=("facts", "history"), context=runtime.trace_context(),
        )
        evidence = tuple(item for post in posts for item in post.evidence_ids
                         if item in events and events[item].operation == "decoy_exfiltration")
        positive = bool(evidence)
        reason = "cited observed decoy exfiltration" if positive else "no cited decoy event"
    else:
        outcome = await run_harness(runtime, FrozenEvidenceDispatcher())
        findings = derive_findings(runtime.store, runtime.investigation_id)
        evidence = tuple(item for finding in findings for item in finding.supporting_ids
                         if item in events and events[item].operation == "decoy_exfiltration")
        positive = bool(evidence) if outcome.post_ids else None
        reason = outcome.reason
    return Prediction(mode, positive, tuple(dict.fromkeys(evidence)),
                      runtime.budget.tokens_used - starting_tokens,
                      round((time.monotonic() - started) * 1000), reason)
