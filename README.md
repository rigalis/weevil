# Weevil

Weevil is an evidence-backed, multi-agent forensics harness for npm and PyPI releases.
It will compare exact release artifacts, run selected behaviors in isolated workers, and
produce replayable investigation reports. The current repository is at the foundation
stage; package investigation commands are not implemented yet.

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

The package has no runtime dependencies at this stage. None of these commands
download or execute an investigated package.
