import json
from pathlib import Path

from weevil.npm_trace import trace_npm_lifecycle


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_links_lifecycle_to_local_modules_and_spans(tmp_path: Path) -> None:
    root = tmp_path / "release"
    manifest = {
        "scripts": {
            "preinstall": "node scripts/install.js && node scripts/second.js",
            "postinstall": "npm run setup",
            "setup": "node scripts/install.js",
        },
    }
    _write(root, "package/package.json", json.dumps(manifest, indent=2))
    _write(
        root, "package/scripts/install.js",
        "const x = require('./helper');\nimport './other.js';\n",
    )
    _write(root, "package/scripts/second.js", "console.log('ok');\n")
    _write(root, "package/scripts/helper.js", "module.exports = 1;\n")
    _write(root, "package/scripts/other.js", "export const y = 2;\n")
    trace = trace_npm_lifecycle(root)
    assert [item.event for item in trace.scripts] == ["preinstall", "postinstall"]
    assert trace.scripts[0].entry_files == (
        "scripts/install.js", "scripts/second.js",
    )
    assert trace.scripts[0].manifest_line == 3
    assert trace.scripts[1].entry_files == ("scripts/install.js",)
    assert {item.path for item in trace.modules} == {
        "scripts/install.js", "scripts/second.js", "scripts/helper.js", "scripts/other.js",
    }
    assert {(item.target, item.line) for item in trace.links} == {
        ("scripts/helper.js", 1), ("scripts/other.js", 2),
    }
    assert trace_npm_lifecycle(root).to_dict() == trace.to_dict()


def test_marks_invalid_js_and_ignores_external_imports(tmp_path: Path) -> None:
    root = tmp_path / "release"
    _write(root, "package.json", '{"scripts":{"install":"node bad.js"}}')
    _write(root, "bad.js", "const = require('fs');\n")
    trace = trace_npm_lifecycle(root)
    assert trace.modules[0].parse_error is True
    assert trace.links == ()


def test_does_not_escape_package_root(tmp_path: Path) -> None:
    root = tmp_path / "release"
    _write(root, "package.json", '{"scripts":{"install":"node ../secret.js"}}')
    _write(tmp_path, "secret.js", "console.log('secret')")
    trace = trace_npm_lifecycle(root)
    assert trace.scripts[0].entry_files == ()
    assert trace.modules == ()
