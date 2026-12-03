"""Versioned, referentially validated JSON investigation report."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from .manifest import write_manifest
from .models import InvestigationState
from .replay import verify_replay
from .storage import EvidenceStore
from .verdict import record_findings

REPORT_SCHEMA_VERSION = 1


def build_report(run_dir: Path, investigation_id: str,
                 store: EvidenceStore) -> dict[str, Any]:
    investigation = store.get_investigation(investigation_id)
    if investigation is None:
        raise ValueError("investigation does not exist")
    facts = store.list_facts(investigation_id)
    experiments = store.list_experiments(investigation_id)
    events = [event for experiment in experiments
              for event in store.list_events(experiment.id)]
    findings = record_findings(store, investigation_id)
    posts = store.list_posts(investigation_id)
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    replay = verify_replay(run_dir, investigation_id) if (
        run_dir / "replay_bundle.json"
    ).exists() else None
    report: dict[str, Any] = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "investigation": investigation.to_dict(),
        "acquisition": {"source": manifest.get("source", "registry"),
                        "target_artifacts": manifest["target_artifacts"],
                        "baseline_count": len(manifest["baselines"]),
                        "skipped_versions": manifest.get("skipped_versions", [])},
        "replay_bundle_sha256": (hashlib.sha256(
            (run_dir / "replay_bundle.json").read_bytes()
        ).hexdigest() if replay else None),
        "findings": [item.to_dict() for item in findings],
        "facts": [item.to_dict() for item in facts],
        "events": [item.to_dict() for item in events],
        "experiments": [item.to_dict() for item in experiments],
        "posts": [item.to_dict() for item in posts],
        "summary": {"finding_statuses": dict(Counter(item.status.value for item in findings)),
                    "fact_count": len(facts), "event_count": len(events),
                    "experiment_count": len(experiments), "post_count": len(posts),
                    "tokens_used": store.total_tokens(investigation_id)},
        "limits": [
            "Static signals are leads, not proof of malicious intent.",
            "Observed worker events establish behavior only for executed scenarios.",
            "Missing dependencies and incomplete runs reduce coverage.",
        ],
    }
    validate_report(report)
    return report


def validate_report(report: dict[str, Any]) -> None:
    if report.get("schema_version") != REPORT_SCHEMA_VERSION:
        raise ValueError("unsupported report schema")
    run_id = report["investigation"]["id"]
    facts = {item["id"] for item in report["facts"]}
    experiments = {item["id"] for item in report["experiments"]}
    events = {item["id"] for item in report["events"]}
    posts = {item["id"] for item in report["posts"]}
    evidence = facts | events
    if any(item["experiment_id"] not in experiments for item in report["events"]):
        raise ValueError("report event has no experiment")
    for item in report["posts"]:
        if item["investigation_id"] != run_id:
            raise ValueError("foreign post in report")
        if set(item["evidence_ids"]) - (evidence | posts):
            raise ValueError("post cites missing evidence")
    for item in report["findings"]:
        if item["investigation_id"] != run_id:
            raise ValueError("foreign finding in report")
        if (set(item["supporting_ids"]) | set(item["contradicting_ids"])) - evidence:
            raise ValueError("finding cites missing evidence")


def write_report(run_dir: Path, investigation_id: str,
                 store: EvidenceStore) -> Path:
    report = build_report(run_dir, investigation_id, store)
    path = run_dir / "report.json"
    write_manifest(path, report)
    record = store.get_investigation(investigation_id)
    if record is not None and record.state == InvestigationState.CHALLENGED:
        store.set_investigation_state(investigation_id, InvestigationState.REPORTED)
    return path
