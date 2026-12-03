"""Bounded multi-agent schedule with a single skeptical follow-up experiment."""

from __future__ import annotations

from dataclasses import dataclass

from .agent_runtime import AgentRuntime, run_specialists
from .agent_tools import TOOL_SCHEMAS
from .budget import BudgetExceeded
from .experiment_agent import ExperimentDispatcher, _valid_proposal, run_experiment_agent
from .models import InvestigationState, Post


@dataclass(frozen=True, slots=True)
class HarnessResult:
    state: InvestigationState
    post_ids: tuple[str, ...]
    experiment_ids: tuple[str, ...]
    reason: str


async def run_skeptic(runtime: AgentRuntime,
                      dispatcher: ExperimentDispatcher) -> tuple[Post, ...]:
    candidates = runtime.store.list_posts(runtime.investigation_id)
    if not candidates:
        return ()
    base: tuple[dict[str, object], ...] = (
        {"kind": "instruction", "text":
         "Challenge a specific claim with a cited counterargument."
         " You may request at most one allowlisted follow-up scenario."},
        {"kind": "posts", "items": [item.to_dict() for item in candidates[:20]]},
    )
    context = base + runtime.trace_context()
    runtime.budget.check()
    reply = await runtime.model.respond("skeptic", context, TOOL_SCHEMAS)
    runtime.record_usage("skeptic", reply)
    candidate_ids = {item.id for item in candidates}
    challenges: list[Post] = []
    for claim in reply.claims[:3]:
        if claim.parent_post_id not in candidate_ids:
            continue
        challenges.append(runtime.post("skeptic", claim))
    existing = {item.scenario for item in runtime.store.list_experiments(runtime.investigation_id)}
    if challenges:
        for proposal in reply.experiments[:1]:
            if not _valid_proposal(runtime, proposal) or proposal.scenario in existing:
                continue
            runtime.budget.check()
            observations: list[dict[str, object]] = []
            for experiment_id in dispatcher.dispatch(proposal):
                observations.append({"kind": "tool_result", "name": "trace",
                                     "result": runtime.tools.call(
                                         "trace", {"experiment_id": experiment_id, "limit": 20}
                                     )})
            if observations:
                feedback = await runtime.run_role(
                    "skeptic_followup",
                    brief="Assess the challenged claim using the follow-up observation."
                          " Cite existing evidence IDs.",
                    context=tuple(observations),
                )
                challenges.extend(feedback)
            break
    return tuple(challenges)


async def run_harness(runtime: AgentRuntime,
                      dispatcher: ExperimentDispatcher) -> HarnessResult:
    """Run specialists, experiments, and skeptic once; stop on budget/no evidence."""
    store = runtime.store
    investigation_id = runtime.investigation_id
    record = store.get_investigation(investigation_id)
    if record is None:
        raise ValueError("investigation does not exist")
    if record.state in (InvestigationState.CHALLENGED, InvestigationState.REPORTED):
        return HarnessResult(record.state,
                             tuple(item.id for item in store.list_posts(investigation_id)),
                             tuple(item.id for item in store.list_experiments(investigation_id)),
                             "investigation already challenged")
    if not store.list_facts(investigation_id):
        store.set_investigation_state(investigation_id, InvestigationState.PARTIAL)
        return HarnessResult(InvestigationState.PARTIAL, (), (), "no static evidence")
    try:
        specialists = await run_specialists(runtime)
        if not specialists:
            store.set_investigation_state(investigation_id, InvestigationState.PARTIAL)
            return HarnessResult(InvestigationState.PARTIAL, (), (), "no specialist claims")
        await run_experiment_agent(runtime, dispatcher)
        challenges = await run_skeptic(runtime, dispatcher)
        if not challenges:
            store.set_investigation_state(investigation_id, InvestigationState.PARTIAL)
            reason = "no skeptic challenge"
            state = InvestigationState.PARTIAL
        else:
            store.set_investigation_state(investigation_id, InvestigationState.CHALLENGED)
            reason = "skeptic challenge recorded"
            state = InvestigationState.CHALLENGED
    except (BudgetExceeded, ValueError, OSError, TimeoutError) as exc:
        store.set_investigation_state(investigation_id, InvestigationState.PARTIAL)
        state, reason = InvestigationState.PARTIAL, str(exc)
    posts = store.list_posts(investigation_id)
    experiments = store.list_experiments(investigation_id)
    return HarnessResult(state, tuple(item.id for item in posts),
                         tuple(item.id for item in experiments), reason)
