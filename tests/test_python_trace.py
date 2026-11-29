from pathlib import Path

from weevil.models import ArtifactKind
from weevil.python_trace import compare_python_distributions, trace_python_distribution


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_sdist_build_hooks_imports_and_scripts(tmp_path: Path) -> None:
    root = tmp_path / "sdist"
    _write(root, "demo-1/pyproject.toml", """
[build-system]
requires = ["setuptools"]
build-backend = "build_backend"
[project.scripts]
demo = "demo.cli:main"
""")
    _write(root, "demo-1/build_backend.py", "def build_wheel(wheel_directory):\n    return 'x'\n")
    _write(root, "demo-1/setup.py", "from setuptools import setup\nsetup(name='demo')\n")
    _write(root, "demo-1/src/demo/__init__.py", "import os\nprint('loaded')\n")
    _write(root, "demo-1/src/demo/cli.py", "import sys\ndef main(): pass\n")
    trace = trace_python_distribution(root, ArtifactKind.PYPI_SDIST)
    kinds = {(item.kind, item.path, item.detail) for item in trace.surfaces}
    assert ("build_backend", "pyproject.toml", "build_backend") in kinds
    assert ("build_requirement", "pyproject.toml", "setuptools") in kinds
    assert ("build_hook", "build_backend.py", "build_wheel") in kinds
    assert ("console_script", "pyproject.toml", "demo=demo.cli:main") in kinds
    assert ("top_level_call", "setup.py", "setup") in kinds
    assert ("import_surface", "src/demo/__init__.py", "module import") in kinds
    assert ("import_surface", "src/demo/cli.py", "module import") in kinds
    assert ("top_level_import", "src/demo/__init__.py", "os") in kinds


def test_wheel_entry_point_and_source_comparison(tmp_path: Path) -> None:
    sdist = tmp_path / "sdist"
    wheel = tmp_path / "wheel"
    _write(sdist, "demo-1/src/demo/__init__.py", "x = 1\n")
    _write(sdist, "demo-1/src/demo/only_source.py", "x = 2\n")
    _write(wheel, "demo/__init__.py", "x = 3\n")
    _write(wheel, "demo/only_wheel.py", "x = 4\n")
    _write(wheel, "demo-1.dist-info/entry_points.txt", "[console_scripts]\ndemo = demo:main\n")
    source_trace = trace_python_distribution(sdist, ArtifactKind.PYPI_SDIST)
    wheel_trace = trace_python_distribution(wheel, ArtifactKind.PYPI_WHEEL)
    comparison = compare_python_distributions(source_trace, wheel_trace)
    assert comparison.changed == ("demo/__init__.py",)
    assert comparison.source_only == ("demo/only_source.py",)
    assert comparison.wheel_only == ("demo/only_wheel.py",)
    assert comparison.wheel_entry_points == ("demo=demo:main",)
    assert comparison.source_entry_points == ()


def test_invalid_python_is_recorded(tmp_path: Path) -> None:
    root = tmp_path / "sdist"
    _write(root, "demo-1/demo/__init__.py", "def broken(:\n")
    trace = trace_python_distribution(root, ArtifactKind.PYPI_SDIST)
    assert trace.files[0].parse_error is True
