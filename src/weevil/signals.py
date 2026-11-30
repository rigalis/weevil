"""Syntax-backed candidate signals with stable evidence IDs and source spans."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import tree_sitter_javascript
from tree_sitter import Language, Node, Parser

from .models import Ecosystem, Fact
from .storage import EvidenceStore

_JS = Language(tree_sitter_javascript.language())
_MAX_FILES = 10_000
_MAX_SOURCE_BYTES = 1_000_000
_MAX_PROMPT_CHARS = 2_000


def _fact(
    investigation_id: str, artifact_sha256: str, kind: str, value: str,
    path: str, line: int, column: int, end_line: int, end_column: int,
) -> Fact:
    identity = json.dumps(
        [artifact_sha256, kind, value, path, line, column, end_line, end_column],
        separators=(",", ":"), ensure_ascii=True,
    )
    fact_id = "fact-" + hashlib.sha256(identity.encode()).hexdigest()
    return Fact(fact_id, investigation_id, artifact_sha256, kind, value,
                path, line, column, end_line, end_column)


def _python_calls(data: bytes, path: str, run_id: str, sha256: str) -> list[Fact]:
    try:
        tree = ast.parse(data, filename=path)
    except (SyntaxError, ValueError):
        return []
    aliases: dict[str, str] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Import):
            for item in statement.names:
                aliases[item.asname or item.name.split(".")[0]] = item.name
        elif isinstance(statement, ast.ImportFrom) and statement.module:
            for item in statement.names:
                aliases[item.asname or item.name] = f"{statement.module}.{item.name}"
    signals: list[Fact] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Call, ast.Attribute)):
            continue
        if isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            kind = "command_execution" if name in (
                "subprocess.run", "subprocess.Popen", "subprocess.call", "os.system",
            ) else "network_call" if name in (
                "requests.get", "requests.post", "urllib.request.urlopen", "socket.socket",
            ) else "dynamic_execution" if name in ("eval", "exec", "__import__") else (
                "file_access" if name in ("open", "pathlib.Path.open") else None
            )
        else:
            name = ast.unparse(node)
            kind = "environment_access" if name in ("os.environ", "os.getenv") else None
        root, dot, suffix = name.partition(".")
        resolved = aliases.get(root)
        if resolved is not None:
            name = resolved + (dot + suffix if dot else "")
            if name in ("subprocess.run", "subprocess.Popen", "os.system"):
                kind = "command_execution"
            elif name in ("requests.get", "requests.post", "urllib.request.urlopen"):
                kind = "network_call"
            elif name == "os.environ":
                kind = "environment_access"
        if kind is None:
            continue
        signals.append(_fact(
            run_id, sha256, kind, name[:200], path, node.lineno, node.col_offset + 1,
            node.end_lineno or node.lineno, (node.end_col_offset or node.col_offset) + 1,
        ))
    return signals


def _javascript_calls(data: bytes, path: str, run_id: str, sha256: str) -> list[Fact]:
    parser = Parser(_JS)
    tree = parser.parse(data)
    stack: list[Node] = [tree.root_node]
    signals: list[Fact] = []
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.children))
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            if function is None:
                continue
            name = data[function.start_byte:function.end_byte].decode("utf-8", "replace")
            kind = "command_execution" if (
                "child_process" in name
                or name in ("exec", "spawn", "execSync", "spawnSync", "execFile")
                or name.endswith((".exec", ".spawn", ".execSync", ".spawnSync", ".execFile"))
            ) else (
                "network_call" if name in ("fetch", "http.request", "https.request",
                                            "http.get", "https.get") else (
                    "dynamic_execution" if name in ("eval", "Function") else (
                        "file_access" if name.startswith(("fs.readFile", "fs.writeFile")) else None
                    )
                )
            )
        elif node.type == "member_expression":
            name = data[node.start_byte:node.end_byte].decode("utf-8", "replace")
            kind = "environment_access" if name == "process.env" else None
        else:
            continue
        if kind is None:
            continue
        signals.append(_fact(
            run_id, sha256, kind, name[:200], path,
            node.start_point.row + 1, node.start_point.column + 1,
            node.end_point.row + 1, node.end_point.column + 1,
        ))
    return signals


def scan_static_signals(
    root: Path, ecosystem: Ecosystem, investigation_id: str, artifact_sha256: str,
) -> list[Fact]:
    """Scan extracted source only; a signal is a lead, never a malicious verdict."""
    if not root.is_dir():
        raise ValueError("extracted source directory does not exist")
    candidates = sorted(path for path in root.rglob("*") if path.is_file() or path.is_symlink())
    if len(candidates) > _MAX_FILES:
        raise ValueError("source tree exceeds file limit")
    if any(path.is_symlink() for path in candidates):
        raise ValueError("source tree contains a symbolic link")
    names = [path.relative_to(root).as_posix() for path in candidates]
    tops = {name.split("/", 1)[0] for name in names}
    strip = len(tops) == 1 and all("/" in name for name in names)
    facts: dict[str, Fact] = {}
    for path, name in zip(candidates, names, strict=True):
        if path.stat().st_size > _MAX_SOURCE_BYTES:
            continue
        normalized = name.split("/", 1)[1] if strip else name
        if ecosystem == Ecosystem.NPM and path.suffix in (".js", ".cjs", ".mjs"):
            found = _javascript_calls(path.read_bytes(), normalized, investigation_id,
                                      artifact_sha256)
        elif ecosystem == Ecosystem.PYPI and path.suffix == ".py":
            found = _python_calls(path.read_bytes(), normalized, investigation_id,
                                  artifact_sha256)
        else:
            continue
        facts.update((fact.id, fact) for fact in found)
    return [facts[key] for key in sorted(facts)]


def record_static_signals(store: EvidenceStore, facts: list[Fact]) -> int:
    """Append only unseen facts; rescans are idempotent."""
    if not facts:
        return 0
    existing = {item.id for item in store.list_facts(facts[0].investigation_id)}
    added = 0
    for fact in facts:
        if fact.investigation_id != facts[0].investigation_id:
            raise ValueError("facts must belong to one investigation")
        if fact.id not in existing:
            store.add_fact(fact)
            existing.add(fact.id)
            added += 1
    return added


def prompt_evidence(fact: Fact, excerpt: str) -> str:
    """Serialize bounded, untrusted source text as data for later agent tools."""
    value = {
        "trust": "untrusted_package_source", "fact_id": fact.id,
        "path": fact.path, "line": fact.line, "kind": fact.kind,
        "excerpt": excerpt[:_MAX_PROMPT_CHARS],
        "truncated": len(excerpt) > _MAX_PROMPT_CHARS,
    }
    return json.dumps(value, sort_keys=True, ensure_ascii=True).replace("<", "\\u003c").replace(
        ">", "\\u003e"
    )
