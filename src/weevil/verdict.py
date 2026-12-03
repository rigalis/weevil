"""Deterministic status rules over stored facts, events, and challenges."""

from __future__ import annotations

import hashlib

from .models import Finding, FindingStatus
from .storage import EvidenceStore


def derive_findings(store: EvidenceStore, investigation_id: str) -> tuple[Finding, ...]:
    """Turn supported leads into findings without trusting model labels or prose."""
    facts = {item.id: item for item in store.list_facts(investigation_id)}
    events = {event.id: event
              for experiment in store.list_experiments(investigation_id)
              for event in store.list_events(experiment.id)}
    posts = store.list_posts(investigation_id)
    challenges = {post.parent_post_id: post for post in posts
                  if post.agent == "skeptic" and post.parent_post_id is not None}
    findings: list[Finding] = []
    for post in posts:
        if post.agent not in {"diff", "provenance", "experiment"}:
            continue
        supporting = tuple(item for item in post.evidence_ids if item in facts or item in events)
        if not supporting or len(supporting) != len(post.evidence_ids):
            continue
        challenge = challenges.get(post.id)
        contradicting = tuple(item for item in challenge.evidence_ids
                              if item in facts or item in events) if challenge else ()
        observed = any(item in events for item in supporting)
        status = (FindingStatus.OBSERVED if observed else
                  FindingStatus.INCONCLUSIVE if challenge else FindingStatus.SUSPICIOUS)
        first = supporting[0]
        category = events[first].operation if first in events else facts[first].kind
        summary = (f"Observed {category} evidence" if observed else
                   f"Challenged {category} signal" if challenge else
                   f"Unconfirmed {category} signal")
        finding_id = "finding-" + hashlib.sha256(post.id.encode()).hexdigest()
        findings.append(Finding(finding_id, investigation_id, category, status,
                                summary, supporting, contradicting))
    return tuple(findings)


def record_findings(store: EvidenceStore, investigation_id: str) -> tuple[Finding, ...]:
    existing = {item.id for item in store.list_findings(investigation_id)}
    findings = derive_findings(store, investigation_id)
    for finding in findings:
        if finding.id not in existing:
            store.add_finding(finding)
    return findings
