"""Inspect Python build, import, and CLI surfaces without executing package code."""

from __future__ import annotations

import ast
import configparser
import hashlib
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .models import ArtifactKind

_HOOKS = frozenset({
    "build_wheel", "build_sdist", "build_editable", "get_requires_for_build_wheel",
    "get_requires_for_build_sdist", "prepare_metadata_for_build_wheel",
    "prepare_metadata_for_build_editable",
})
_MAX_FILES = 1000
_MAX_BYTES = 1_000_000


@dataclass(frozen=True, slots=True)
class PythonFile:
    path: str
    sha256: str
    parse_error: bool


@dataclass(frozen=True, slots=True)
class PythonSurface:
    kind: str
    path: str
    line: int
    detail: str


@dataclass(frozen=True, slots=True)
class PythonTrace:
    artifact_kind: ArtifactKind
    files: tuple[PythonFile, ...]
    surfaces: tuple[PythonSurface, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_kind": self.artifact_kind.value,
            "files": [asdict(item) for item in self.files],
            "surfaces": [asdict(item) for item in self.surfaces],
        }


@dataclass(frozen=True, slots=True)
class PythonDistributionDiff:
    source_only: tuple[str, ...]
    wheel_only: tuple[str, ...]
    changed: tuple[str, ...]
    source_entry_points: tuple[str, ...]
    wheel_entry_points: tuple[str, ...]


def _files(root: Path, kind: ArtifactKind) -> dict[str, Path]:
    if not root.is_dir():
        raise ValueError(f"extracted tree does not exist: {root}")
    paths = sorted(path for path in root.rglob("*") if path.is_file() or path.is_symlink())
    if len(paths) > _MAX_FILES:
        raise ValueError("Python distribution has too many files")
    if any(path.is_symlink() for path in paths):
        raise ValueError("Python distribution contains a symbolic link")
    names = [path.relative_to(root).as_posix() for path in paths]
    tops = {name.split("/", 1)[0] for name in names}
    strip = (kind == ArtifactKind.PYPI_SDIST and len(tops) == 1
             and all("/" in name for name in names))
    result: dict[str, Path] = {}
    for path, name in zip(paths, names, strict=True):
        if path.stat().st_size > _MAX_BYTES:
            raise ValueError(f"Python file exceeds size limit: {name}")
        normalized = name.split("/", 1)[1] if strip else name
        result[normalized] = path
    return result


def _line(text: str, needle: str) -> int:
    return next((number for number, row in enumerate(text.splitlines(), 1)
                 if needle in row), 1)


def _module_path(module: str, files: dict[str, Path]) -> str | None:
    stem = module.replace(".", "/")
    for candidate in (f"{stem}.py", f"{stem}/__init__.py",
                      f"src/{stem}.py", f"src/{stem}/__init__.py"):
        if candidate in files:
            return candidate
    return None


def _entry_points(files: dict[str, Path]) -> list[PythonSurface]:
    result: list[PythonSurface] = []
    if "pyproject.toml" in files:
        text = files["pyproject.toml"].read_text(encoding="utf-8")
        value = tomllib.loads(text)
        build = value.get("build-system", {})
        if isinstance(build, dict) and isinstance(build.get("build-backend"), str):
            result.append(PythonSurface("build_backend", "pyproject.toml",
                                        _line(text, "build-backend"), build["build-backend"]))
        if isinstance(build, dict) and isinstance(build.get("requires"), list):
            for requirement in build["requires"]:
                if isinstance(requirement, str):
                    result.append(PythonSurface("build_requirement", "pyproject.toml",
                                                _line(text, "requires"), requirement))
        project = value.get("project", {})
        if isinstance(project, dict):
            scripts = project.get("scripts", {})
            if isinstance(scripts, dict):
                for name, target in sorted(scripts.items()):
                    if isinstance(name, str) and isinstance(target, str):
                        result.append(PythonSurface("console_script", "pyproject.toml",
                                                    _line(text, name), f"{name}={target}"))
    if "setup.cfg" in files:
        text = files["setup.cfg"].read_text(encoding="utf-8")
        parser = configparser.RawConfigParser()
        parser.read_string(text)
        if parser.has_option("options.entry_points", "console_scripts"):
            for item in parser.get("options.entry_points", "console_scripts").splitlines():
                if "=" in item:
                    name, target = item.split("=", 1)
                    result.append(PythonSurface("console_script", "setup.cfg",
                                                _line(text, name.strip()),
                                                f"{name.strip()}={target.strip()}"))
    for name, path in sorted(files.items()):
        if not name.endswith(".dist-info/entry_points.txt"):
            continue
        text = path.read_text(encoding="utf-8")
        parser = configparser.RawConfigParser()
        parser.read_string(text)
        if parser.has_section("console_scripts"):
            for command, target in sorted(parser.items("console_scripts")):
                result.append(PythonSurface("console_script", name, _line(text, command),
                                            f"{command}={target}"))
    return result


def _ast_surfaces(path: str, tree: ast.Module, import_surface: bool,
                  backend_module: bool) -> list[PythonSurface]:
    surfaces: list[PythonSurface] = []
    if import_surface:
        surfaces.append(PythonSurface("import_surface", path, 1, "module import"))
    if path == "setup.py":
        surfaces.append(PythonSurface("setup_script", path, 1, "legacy build script"))
    for node in tree.body:
        if isinstance(node, ast.Import):
            surfaces.append(PythonSurface("top_level_import", path, node.lineno,
                                          ",".join(alias.name for alias in node.names)))
        elif isinstance(node, ast.ImportFrom):
            surfaces.append(PythonSurface("top_level_import", path, node.lineno,
                                          "." * node.level + (node.module or "")))
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            surfaces.append(PythonSurface("top_level_call", path, node.lineno,
                                          ast.unparse(node.value.func)))
        elif backend_module and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in _HOOKS:
                surfaces.append(PythonSurface("build_hook", path, node.lineno, node.name))
    return surfaces


def trace_python_distribution(root: Path, kind: ArtifactKind) -> PythonTrace:
    """Record syntactic execution surfaces in an extracted sdist or wheel."""
    if kind not in (ArtifactKind.PYPI_WHEEL, ArtifactKind.PYPI_SDIST):
        raise ValueError("Python tracing requires a wheel or sdist")
    files = _files(root, kind)
    surfaces = _entry_points(files)
    entry_modules = {
        item.detail.split("=", 1)[1].split(":", 1)[0].strip()
        for item in surfaces if item.kind == "console_script"
    }
    backend_modules = {
        item.detail.split(":", 1)[0]
        for item in surfaces if item.kind == "build_backend"
    }
    entry_paths = {
        entry_path for module in entry_modules
        if (entry_path := _module_path(module, files))
    }
    backend_paths = {
        backend_path for module in backend_modules
        if (backend_path := _module_path(module, files))
    }
    python_files: list[PythonFile] = []
    for name, file_path in sorted(files.items()):
        if not name.endswith(".py"):
            continue
        data = file_path.read_bytes()
        try:
            tree = ast.parse(data, filename=name)
        except (SyntaxError, ValueError):
            tree = None
        python_files.append(PythonFile(name, hashlib.sha256(data).hexdigest(), tree is None))
        if tree is not None:
            import_surface = name.endswith("/__init__.py") or name == "__init__.py"
            import_surface = import_surface or name in entry_paths
            surfaces.extend(_ast_surfaces(name, tree, import_surface, name in backend_paths))
    return PythonTrace(
        kind, tuple(python_files),
        tuple(sorted(surfaces, key=lambda item: (item.path, item.line, item.kind, item.detail))),
    )


def compare_python_distributions(source: PythonTrace, wheel: PythonTrace) -> PythonDistributionDiff:
    """Show source and wheel code differences that may alter installed behavior."""
    if (source.artifact_kind != ArtifactKind.PYPI_SDIST
            or wheel.artifact_kind != ArtifactKind.PYPI_WHEEL):
        raise ValueError("comparison requires source distribution and wheel")
    old = {item.path.removeprefix("src/"): item.sha256 for item in source.files}
    new = {item.path.removeprefix("src/"): item.sha256 for item in wheel.files}

    def entries(trace: PythonTrace) -> tuple[str, ...]:
        return tuple(sorted(item.detail for item in trace.surfaces
                            if item.kind == "console_script"))

    return PythonDistributionDiff(
        tuple(sorted(old.keys() - new.keys())), tuple(sorted(new.keys() - old.keys())),
        tuple(sorted(path for path in old.keys() & new.keys() if old[path] != new[path])),
        entries(source), entries(wheel),
    )
