import json
from pathlib import Path

from weevil.diff import compare_trees


def _write(root: Path, path: str, data: bytes) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def test_normalized_roots_and_deterministic_changes(tmp_path: Path) -> None:
    before = tmp_path / "before"
    after = tmp_path / "after"
    _write(before, "pkg-1.0/module.py", b"old = 1\n")
    _write(after, "pkg-2.0/module.py", b"new = 2\n")
    _write(after, "pkg-2.0/data.bin", b"\x00\xff")
    diff = compare_trees(before, after)
    assert (diff.baseline_root, diff.target_root) == ("pkg-1.0", "pkg-2.0")
    assert [(item.path, item.status) for item in diff.files] == [
        ("data.bin", "added"), ("module.py", "modified"),
    ]
    assert diff.files[0].binary is True
    assert diff.files[0].preview is None
    assert "-old = 1" in diff.files[1].preview
    assert compare_trees(before, after).to_json() == diff.to_json()


def test_npm_manifest_changes(tmp_path: Path) -> None:
    before = tmp_path / "before"
    after = tmp_path / "after"
    old = {"scripts": {"test": "echo ok"}, "dependencies": {"left-pad": "1"}}
    new = {"scripts": {"test": "echo ok", "postinstall": "node setup.js"},
           "dependencies": {"left-pad": "2"}}
    _write(before, "package/package.json", json.dumps(old).encode())
    _write(after, "package/package.json", json.dumps(new).encode())
    diff = compare_trees(before, after)
    assert [item.field for item in diff.manifest] == [
        "dependencies.left-pad", "scripts.postinstall",
    ]
    assert diff.files[0].status == "modified"


def test_python_build_manifest_changes(tmp_path: Path) -> None:
    before = tmp_path / "before"
    after = tmp_path / "after"
    _write(
        before, "demo-1/pyproject.toml",
        b'[build-system]\nbuild-backend = "setuptools.build_meta"\n',
    )
    _write(after, "demo-2/pyproject.toml", b'[build-system]\nbuild-backend = "evil.backend"\n')
    diff = compare_trees(before, after)
    assert diff.manifest[0].field == "build-system.build-backend"
    assert diff.manifest[0].before == '"setuptools.build_meta"'


def test_removed_file_and_no_change(tmp_path: Path) -> None:
    before = tmp_path / "before"
    after = tmp_path / "after"
    _write(before, "a.txt", b"hello\n")
    _write(before, "b.txt", b"same")
    _write(after, "b.txt", b"same")
    diff = compare_trees(before, after)
    assert [item.status for item in diff.files] == ["removed"]
    assert diff.files[0].after_sha256 is None
