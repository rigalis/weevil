"""Concurrent evidence-cited specialist loops over a structured model protocol."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from .agent_tools import TOOL_SCHEMAS, EvidenceTools
from .budget import RunBudget
from .models import Post, Usage
from .storage import EvidenceStore


@dataclass(frozen=True, slots=True)
class AgentClaim:
    text: str
    evidence_ids: tuple[str, ...]
    parent_post_id: str | None = None


@dataclass(frozen=True, slots=True)
class ToolRequest:
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True, slots=True)
class ExperimentProposal:
    scenario: str
    module: str | None = None
    console: str | None = None


@dataclass(frozen=True, slots=True)
class ModelReply:
    claims: tuple[AgentClaim, ...] = ()
    tool_calls: tuple[ToolRequest, ...] = ()
    experiments: tuple[ExperimentProposal, ...] = ()
    model: str = "scripted"
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    cost_microusd: int = 0


class AgentModel(Protocol):
    async def respond(
        self, role: str, messages: tuple[dict[str, object], ...],
        tool_schemas: tuple[dict[str, object], ...],
    ) -> ModelReply: ...


class AgentRuntime:
    def __init__(self, investigation_id: str, store: EvidenceStore,
                 tools: EvidenceTools, model: AgentModel, budget: RunBudget) -> None:
        self.investigation_id = investigation_id
        self.store = store
        self.tools = tools
        self.model = model
        self.budget = budget

    def evidence_ids(self) -> set[str]:
        ids = {fact.id for fact in self.store.list_facts(self.investigation_id)}
        for experiment in self.store.list_experiments(self.investigation_id):
            ids.update(event.id for event in self.store.list_events(experiment.id))
        ids.update(post.id for post in self.store.list_posts(self.investigation_id))
        return ids

    def trace_context(self) -> tuple[dict[str, object], ...]:
        experiments = self.store.list_experiments(self.investigation_id)[:5]
        views: list[dict[str, object]] = []
        for experiment in experiments:
            events = self.store.list_events(experiment.id)
            priority = {"decoy_exfiltration": 0, "sink_request": 1,
                        "network_connect": 2}
            selected = sorted(events, key=lambda item: (
                priority.get(item.operation, 3), item.observed_at, item.id,
            ))[:10]
            views.append({"kind": "tool_result", "name": "trace",
                          "result": {"experiment": experiment.to_dict(),
                                     "total": len(events),
                                     "items": [item.to_dict() for item in selected]}})
        return tuple(views)

    def post(self, role: str, claim: AgentClaim) -> Post:
        if not claim.text.strip() or len(claim.text) > 2000:
            raise ValueError("claim must contain 1..2000 characters")
        if not claim.evidence_ids or len(claim.evidence_ids) > 20:
            raise ValueError("claim must cite 1..20 evidence IDs")
        if set(claim.evidence_ids) - self.evidence_ids():
            raise ValueError("claim cites missing or foreign evidence")
        if claim.parent_post_id is not None and claim.parent_post_id not in {
            item.id for item in self.store.list_posts(self.investigation_id)
        }:
            raise ValueError("claim refers to a missing parent post")
        post = Post("post-" + uuid.uuid4().hex, self.investigation_id, role,
                    claim.text, claim.evidence_ids, time.time(), claim.parent_post_id)
        self.store.add_post(post)
        return post

    def post_claims(self, role: str, claims: Iterable[AgentClaim]) -> tuple[Post, ...]:
        """Post the valid claims, dropping ones that fail validation.

        Real models occasionally hallucinate an evidence or parent ID.  One
        bad claim should not discard the rest of an otherwise usable reply,
        while post() itself stays strict for direct callers.
        """
        posts: list[Post] = []
        for claim in claims:
            try:
                posts.append(self.post(role, claim))
            except ValueError:
                continue
        return tuple(posts)

    def record_usage(self, role: str, reply: ModelReply) -> None:
        self.budget.consume_tokens(reply.tokens_in + reply.tokens_out)
        self.store.add_usage(Usage(
            "usage-" + uuid.uuid4().hex, self.investigation_id, role,
            reply.model, reply.tokens_in, reply.tokens_out,
            reply.latency_ms, reply.cost_microusd,
        ))

    async def run_role(self, role: str, *, brief: str,
                       seed_tools: tuple[str, ...] = (),
                       context: tuple[dict[str, object], ...] = ()) -> tuple[Post, ...]:
        messages: list[dict[str, object]] = [{"kind": "instruction", "text": brief}]
        messages.extend(context)
        for name in seed_tools:
            messages.append({"kind": "tool_result", "name": name,
                             "result": self.tools.call(name, {})})
        posts: list[Post] = []
        for _ in range(3):
            self.budget.check()
            reply = await self.model.respond(role, tuple(messages), TOOL_SCHEMAS)
            self.record_usage(role, reply)
            posts.extend(self.post_claims(role, reply.claims[:5]))
            if not reply.tool_calls:
                break
            for call in reply.tool_calls[:3]:
                try:
                    result: object = self.tools.call(call.name, call.arguments)
                except (ValueError, OSError) as exc:
                    result = {"error": str(exc)[:300]}
                messages.append({"kind": "tool_result", "name": call.name,
                                 "result": result})
        return tuple(posts)


async def run_specialists(runtime: AgentRuntime) -> tuple[Post, ...]:
    """Run independent diff and provenance agents concurrently."""
    traces = runtime.trace_context()
    diff, provenance = await asyncio.gather(
        runtime.run_role("diff", brief="Find suspicious release changes. Cite evidence IDs.",
                         seed_tools=("facts", "history"), context=traces),
        runtime.run_role("provenance", brief="Examine provenance signals. Cite evidence IDs.",
                         seed_tools=("facts", "history"), context=traces),
    )
    return diff + provenance
