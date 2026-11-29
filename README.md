# Weevil

Weevil is an evidence-backed, multi-agent forensics harness for npm and PyPI releases.
It will compare exact release artifacts, run selected behaviors in isolated workers, and
produce replayable investigation reports. The repository currently has acquisition,
archive extraction, release comparison, and source tracing primitives; a complete
investigation command and verdict report are not implemented yet.

## Run management

Create and inspect a run without downloading or executing a package:

```sh
weevil --workspace .weevil new npm example-package 1.0.0 --max-seconds 1800 --max-tokens 100000
weevil --workspace .weevil status RUN_ID
weevil --workspace .weevil resume RUN_ID
weevil --workspace .weevil acquire RUN_ID --baselines 5
```

Each run has its own SQLite evidence store, immutable configuration digest, and JSONL event log.
The budget starts when the run is created and persists across resumes.
The acquire command records verified target artifacts and up to five earlier releases,
selected by publication time, in `manifest.json`. Missing historical files are recorded
as gaps. Use `--local-file path/to/archive.tgz` to import an offline artifact without
contacting a registry; local imports have no historical baselines.

The [technical roadmap](docs/PROJECT_PLAN.md) defines the architecture, evaluation,
and planned implementation sequence.

## Development

Use Python 3.12 or newer. To install development tools in a virtual environment:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check src tests
.venv/bin/python -m mypy
```

JavaScript source tracing uses Tree-sitter; Python source tracing uses the standard
library AST. Development checks do not download or execute an investigated package.
