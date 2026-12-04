# Weevil

Weevil is an evidence-backed, multi-agent forensics harness for npm and PyPI releases.
It pins exact release artifacts, compares them with historical baselines, runs selected
behaviors in isolated workers, and produces replayable investigation reports. Findings
are tied to evidence IDs, and deterministic rules separate observations from inference.

## Run management

Create and inspect a run without downloading or executing a package:

```sh
weevil --workspace .weevil new npm example-package 1.0.0 --max-seconds 1800 --max-tokens 100000
weevil --workspace .weevil status RUN_ID
weevil --workspace .weevil resume RUN_ID
weevil --workspace .weevil acquire RUN_ID --baselines 5
weevil --workspace .weevil analyze RUN_ID
```

Each run has its own SQLite evidence store, immutable configuration digest, and JSONL event log.
The budget starts when the run is created and persists across resumes.
The acquire command records verified target artifacts and up to five earlier releases,
selected by publication time, in `manifest.json`. Missing historical files are recorded
as gaps. Use `--local-file path/to/archive.tgz` to import an offline artifact without
contacting a registry; local imports have no historical baselines.
`analyze` safely extracts acquired artifacts, records source-linked candidate signals,
and writes `static.json`. A candidate signal is a lead, not a malicious verdict.

## Isolated npm scenarios

Build the worker image, then run install and import scenarios for an acquired npm release:

```sh
docker build -t weevil-worker:local worker
weevil --workspace .weevil run-npm RUN_ID --timeout 90
```

Use repeated `--dependency name@exact-version` options to prefetch required dependency
tarballs. Weevil verifies these archives before mounting them into the worker. npm runs
with `--offline` and the container has no external network interface. Missing or
unresolved transitive dependencies make a scenario fail; they are not fetched inside
the worker. Each scenario gets a fresh container and writes a replay manifest, raw
syscall trace, bounded stdout/stderr, and local sink observations under the run directory.

The worker runs only on a Docker host you control. Its trusted tracer has the minimum
capabilities needed to trace a package process running under a different UID; the
package has no capabilities, no host credentials, and no Docker socket mount. A local
loopback HTTP sink and synthetic `.npmrc` token make attempted exfiltration observable.
The image ID is recorded for replay. Syscall tracing can miss behavior that a scenario
does not trigger, so an empty trace is never proof that a package is safe.

## Isolated PyPI scenarios

Build the Python worker and run the available source build, wheel import, and
console entry point paths for an acquired release:

```sh
docker build -f worker/Dockerfile.python -t weevil-python-worker:local worker
weevil --workspace .weevil run-pypi RUN_ID --module package_module --timeout 90
```

Pass `--console ENTRY` to select a declared wheel console script. The worker has
no network, installs no dependencies, and uses a fresh container for each path.
Missing dependencies or a failed build are recorded as failures; they do not
imply that the package is safe. Replay manifests and bounded traces are stored
under the run's `experiments/` directory.

Freeze exact artifact, image, command, and trace hashes after experiments, then
rerun one recorded scenario when needed:

```sh
weevil --workspace .weevil freeze-replay RUN_ID
weevil --workspace .weevil replay RUN_ID EXPERIMENT_ID
```

Replay checks the frozen inputs before starting a fresh worker and reports
whether the new scenario has the same completion status. Trace bytes can vary
between runs, so status equality is not a claim of identical behavior.

Generate a versioned, evidence-linked machine-readable report with:

```sh
weevil --workspace .weevil report-json RUN_ID
weevil --workspace .weevil report-html RUN_ID
weevil --workspace .weevil summary RUN_ID
```

To run the four roles with a live model, set `OPENAI_API_KEY` and run:

```sh
weevil --workspace .weevil run-agents RUN_ID --model MODEL_ID
```

The model adapter uses the [Chat Completions API](https://developers.openai.com/api/reference/resources/chat)
and accepts structured JSON replies. The key stays in an environment variable;
package metadata and selected evidence are sent to the configured endpoint.
Use `--api-endpoint` for a compatible HTTPS endpoint, and set the optional
per-million-token rates to record estimated spend. The included benchmark uses
a scripted model unless a live model run is explicitly supplied.

The [synthetic benchmark results](bench/RESULTS.md) include a four-case confusion
matrix, pinned fixture hashes, and an explicit error analysis. Run the same
fixture suite with `weevil benchmark --output-dir .weevil/benchmark` after
building both worker images. Use `--resume` to verify and reuse completed case
replay bundles after an interruption. Failed cases remain explicit abstentions
until a retry succeeds.

## Documentation

- [Setup tutorial](docs/TUTORIAL.md) takes a clean checkout through an offline demo,
  a Docker behavioral run, and the locked benchmark.
- [Architecture guide](docs/ARCHITECTURE.md) maps the pipeline, evidence model, and
  deterministic verdict rules.
- [Multi-agent harness](docs/AGENT_HARNESS.md) describes specialist roles, bounded
  experiments, and challenge handling.
- [Case studies](docs/CASE_STUDIES.md) walk through two malicious and two benign
  fixtures with their observed evidence.
- [Evaluation guide](docs/EVALUATION.md) describes dataset splits, baselines,
  measures, and interpretation guardrails for external evaluation.
- [Release checklist](docs/RELEASE.md) records the frozen inputs and the
  reproducible release, benchmark, and packaging checks.
- [Changelog](CHANGELOG.md) lists the changes in this release.
- [Boundary audit](docs/SECURITY.md) records the worker threat model and checks.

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
