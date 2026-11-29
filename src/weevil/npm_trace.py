"""Map npm lifecycle commands to parsed local JavaScript modules."""

from __future__ import annotations

import ast
import hashlib
import json
import shlex
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import tree_sitter_javascript
from tree_sitter import Language, Node, Parser

_LIFECYCLE = (
    "preinstall", "install", "postinstall", "prepublish", "preprepare", "prepare",
    "postprepare",
)
_MAX_JS_FILES = 1000
_MAX_JS_BYTES = 1_000_000
_LANGUAGE = Language(tree_sitter_javascript.language())


@dataclass(frozen=True, slots=True)
class LifecycleScript:
    event: str
    command: str
    manifest_line: int
    context: str
    entry_files: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ModuleLink:
    source: str
    target: str
    line: int
    kind: str


@dataclass(frozen=True, slots=True)
class JavaScriptFile:
    path: str
    sha256: str
    parse_error: bool


@dataclass(frozen=True, slots=True)
class NpmTrace:
    scripts: tuple[LifecycleScript, ...]
    modules: tuple[JavaScriptFile, ...]
    links: tuple[ModuleLink, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "scripts": [asdict(item) for item in self.scripts],
            "modules": [asdict(item) for item in self.modules],
            "links": [asdict(item) for item in self.links],
        }


def _manifest(root: Path) -> Path:
    direct = root / "package.json"
    nested = root / "package" / "package.json"
    if direct.is_file():
        return direct
    if nested.is_file():
        return nested
    raise ValueError("npm package.json is missing")


def _line(raw: str, key: str) -> int:
    needle = json.dumps(key) + ":"
    for number, line in enumerate(raw.splitlines(), 1):
        if needle in line:
            return number
    return 1


def _command_files(command: str, scripts: dict[str, str], visited: set[str]) -> list[str]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    result: list[str] = []
    for index, token in enumerate(tokens):
        if token in ("node", "nodejs"):
            for candidate in tokens[index + 1:]:
                if candidate in (";", "&&", "||", "|"):
                    break
                if candidate in ("-e", "--eval"):
                    break
                if not candidate.startswith("-"):
                    result.append(candidate)
                    break
        elif token in ("npm", "npm.cmd") and tokens[index + 1:index + 2] == ["run"]:
            name = tokens[index + 2] if index + 2 < len(tokens) else ""
            if name in scripts and name not in visited:
                result.extend(_command_files(scripts[name], scripts, visited | {name}))
        elif token.startswith("./") and token.endswith((".js", ".cjs", ".mjs")):
            result.append(token)
    return result


def _resolve(root: Path, source: Path, specifier: str, *, entry: bool = False) -> Path | None:
    if not specifier.startswith(".") and not entry:
        return None
    if specifier.startswith("/"):
        return None
    base = (source.parent / specifier).resolve()
    if not base.is_relative_to(root.resolve()):
        return None
    candidates = [base]
    if base.suffix == "":
        candidates.extend([base.with_suffix(ext) for ext in (".js", ".cjs", ".mjs")])
        candidates.append(base / "index.js")
    return next((item for item in candidates if item.is_file()), None)


def _literal(node: Node | None, data: bytes) -> str | None:
    if node is None or node.type != "string":
        return None
    try:
        value = ast.literal_eval(data[node.start_byte:node.end_byte].decode("utf-8"))
    except (ValueError, SyntaxError, UnicodeDecodeError):
        return None
    return value if isinstance(value, str) else None


def _imports(root: Node, data: bytes) -> list[tuple[str, int, str]]:
    output: list[tuple[str, int, str]] = []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.children))
        if node.type in ("import_statement", "export_statement"):
            specifier = _literal(node.child_by_field_name("source"), data)
            if specifier is not None:
                output.append((specifier, node.start_point.row + 1, node.type))
        elif node.type == "call_expression":
            function = node.child_by_field_name("function")
            arguments = node.child_by_field_name("arguments")
            if function is None or arguments is None:
                continue
            function_text = data[function.start_byte:function.end_byte]
            if function_text not in (b"require", b"import") or not arguments.named_children:
                continue
            specifier = _literal(arguments.named_children[0], data)
            if specifier is not None:
                output.append((specifier, node.start_point.row + 1, function_text.decode()))
    return output


def trace_npm_lifecycle(root: Path) -> NpmTrace:
    """Resolve explicit node script files and their static local imports."""
    manifest = _manifest(root)
    package_root = manifest.parent.resolve()
    raw = manifest.read_text(encoding="utf-8")
    value = json.loads(raw)
    if not isinstance(value, dict) or not isinstance(value.get("scripts"), dict):
        return NpmTrace((), (), ())
    scripts = {name: command for name, command in value["scripts"].items()
               if isinstance(name, str) and isinstance(command, str)}
    entries: list[LifecycleScript] = []
    pending: list[Path] = []
    for event in _LIFECYCLE:
        command = scripts.get(event)
        if command is None:
            continue
        paths = []
        for specifier in _command_files(command, scripts, {event}):
            path = _resolve(package_root, manifest, specifier, entry=True)
            if path is not None:
                paths.append(path.relative_to(package_root).as_posix())
                pending.append(path)
        entries.append(LifecycleScript(
            event, command, _line(raw, event),
            "install" if event in ("preinstall", "install", "postinstall") else "local_or_publish",
            tuple(sorted(set(paths))),
        ))
    parser = Parser(_LANGUAGE)
    modules: dict[str, JavaScriptFile] = {}
    links: list[ModuleLink] = []
    while pending:
        path = pending.pop()
        name = path.relative_to(package_root).as_posix()
        if name in modules:
            continue
        if len(modules) >= _MAX_JS_FILES:
            raise ValueError("npm trace exceeds module count limit")
        if path.stat().st_size > _MAX_JS_BYTES:
            raise ValueError(f"npm module exceeds size limit: {name}")
        data = path.read_bytes()
        tree = parser.parse(data)
        modules[name] = JavaScriptFile(name, hashlib.sha256(data).hexdigest(),
                                       tree.root_node.has_error)
        for specifier, line, kind in _imports(tree.root_node, data):
            target = _resolve(package_root, path, specifier)
            if target is None:
                continue
            target_name = target.relative_to(package_root).as_posix()
            links.append(ModuleLink(name, target_name, line, kind))
            pending.append(target)
    return NpmTrace(tuple(entries), tuple(modules[key] for key in sorted(modules)),
                    tuple(sorted(links, key=lambda item: (item.source, item.line, item.target))))
