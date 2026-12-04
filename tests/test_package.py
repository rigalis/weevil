import tomllib
from pathlib import Path

from weevil import __version__


def test_package_version() -> None:
    assert __version__ == "0.1.0"


def test_pyproject_version_matches_package() -> None:
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["project"]["version"] == __version__
