"""Self-contained analyst HTML and concise terminal summaries."""

from __future__ import annotations

import html
import os
import tempfile
from pathlib import Path
from typing import Any

from .report import validate_report


def terminal_summary(report: dict[str, Any]) -> str:
    validate_report(report)
    run = report["investigation"]
    counts = report["summary"]["finding_statuses"]
    lines = [f"{run['ecosystem']} {run['package']}@{run['version']}  run {run['id']}",
             f"state: {run['state']}",
             "findings: " + ", ".join(f"{key}={counts.get(key, 0)}" for key in (
                 "observed", "suspicious", "inconclusive", "benign_explanation")),
             f"evidence: {report['summary']['fact_count']} facts, "
             f"{report['summary']['event_count']} events, "
             f"{report['summary']['experiment_count']} experiments",
             f"model tokens: {report['summary']['tokens_used']}"]
    for finding in report["findings"][:20]:
        lines.append(f"- {finding['status']}: {finding['summary']} "
                     f"[{', '.join(finding['supporting_ids'][:3])}]")
    if len(report["findings"]) > 20:
        lines.append(f"... {len(report['findings']) - 20} more findings in report.json")
    return "\n".join(lines)


def _e(value: object) -> str:
    return html.escape(str(value), quote=True)


def render_html(report: dict[str, Any]) -> str:
    validate_report(report)
    run = report["investigation"]
    title = f"Weevil · {run['package']}@{run['version']}"
    findings = []
    for item in report["findings"]:
        links = " ".join(f'<a href="#{_e(evidence_id)}">{_e(evidence_id)}</a>'
                         for evidence_id in item["supporting_ids"])
        contradiction = " ".join(
            f'<a href="#{_e(evidence_id)}">{_e(evidence_id)}</a>'
            for evidence_id in item["contradicting_ids"]
        )
        findings.append(
            f'<li><strong>{_e(item["status"])}</strong> · {_e(item["summary"])}'
            f'<p>Evidence: {links or "none"}</p>'
            f'<p>Counterevidence: {contradiction or "none"}</p></li>'
        )
    evidence = []
    for fact in report["facts"]:
        location = f"{fact.get('path') or 'unknown'}:{fact.get('line') or '?'}"
        evidence.append(f'<li id="{_e(fact["id"])}"><code>{_e(fact["id"])}</code> '
                        f'{_e(fact["kind"])} · {_e(location)} · {_e(fact["value"])}</li>')
    for event in report["events"]:
        evidence.append(f'<li id="{_e(event["id"])}"><code>{_e(event["id"])}</code> '
                        f'{_e(event["operation"])} · {_e(event["target"])}</li>')
    timeline = [
        f'<li><code>{_e(item["id"])}</code> {_e(item["scenario"])} · '
        f'{_e(item["status"])}</li>' for item in report["experiments"]
    ]
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        f'<title>{_e(title)}</title><style>'
        'body{font:16px/1.5 system-ui;max-width:960px;margin:2rem auto;padding:0 1rem;'
        'color:#17212b;background:#f7f9fb}h1,h2{line-height:1.2}'
        'li{margin:.6rem 0;padding:.5rem;background:white;border:1px solid #d7dfe8;'
        'border-radius:.35rem;overflow-wrap:anywhere}code{font-size:.85em}'
        'a{color:#165c9b}small{color:#52606d}</style>'
        f'<h1>{_e(title)}</h1><p>Run <code>{_e(run["id"])}</code> · '
        f'{_e(run["state"])}</p>'
        f'<p>{_e(report["summary"]["fact_count"])} facts · '
        f'{_e(report["summary"]["event_count"])} events · '
        f'{_e(report["summary"]["experiment_count"])} experiments</p>'
        '<h2>Findings</h2><ol>' + "".join(findings) + '</ol>'
        '<h2>Experiment timeline</h2><ol>' + "".join(timeline) + '</ol>'
        '<h2>Evidence</h2><ol>' + "".join(evidence) + '</ol>'
        '<h2>Limits</h2><ul>' + "".join(
            f'<li>{_e(item)}</li>' for item in report["limits"]
        ) + '</ul><small>Generated from the versioned Weevil JSON report.</small></html>'
    )


def write_html_report(path: Path, report: dict[str, Any]) -> Path:
    rendered = render_html(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=".html-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(rendered)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path
