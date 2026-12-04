# Setup tutorial

This tutorial takes a clean checkout to a reproducible investigation. It has three
parts: an offline demo that needs no Docker, an optional behavioral demo that runs
the isolated worker, and the locked synthetic benchmark. Commands use
`python -m weevil`; a normal `pip install` also provides a `weevil` console script.

No registry credentials, live model key, or published package are needed.

## 1. Prerequisites

- Python 3.12 or newer, plus `git`.
- Docker Engine for the behavioral demo and the benchmark. The offline demo does
  not use Docker.
- About 1 GB of free disk for the two worker images.
- A checkout of this repository. The examples assume you are in its root.

The worker is a process-isolation boundary, not a safe place for unknown malware.
Run only the included synthetic fixtures unless you control a disposable VM. See
[the boundary audit](SECURITY.md) before executing anything else.

## 2. Clean-machine setup

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
python -m pytest -q
python -m ruff check src tests
python -m mypy
```

Activate the environment in each new shell (`source .venv/bin/activate`). The
remaining commands assume it is active. The default test run skips Docker-dependent
tests. It should report a small number of skips and no failures. The Docker suite is
covered in section 5.

## 3. Offline demo (no Docker)

The synthetic fixtures are generated locally, so the demo never contacts a registry
and never executes package code. It shows acquisition, archive extraction, source
tracing, static signals, and reporting.

Generate the four locked fixtures:

```sh
mkdir -p fixtures
python - <<'PY'
from pathlib import Path
from weevil.benchmark_cases import CASES, build_case

for case in CASES:
    print(build_case(case, Path("fixtures")))
PY
```

Run one investigation end to end:

```sh
weevil_demo() { python -m weevil --workspace .weevil-demo "$@"; }
RUN_ID=$(weevil_demo new npm weevil-fixture-npm-positive 1.0.0)
weevil_demo acquire "$RUN_ID" --local-file fixtures/weevil-fixture-npm-positive-1.0.0.tgz
weevil_demo analyze "$RUN_ID"
weevil_demo report-json "$RUN_ID"
weevil_demo report-html "$RUN_ID"
weevil_demo summary "$RUN_ID"
```

Expected result:

- `acquire` writes `manifest.json` and imports the tarball by SHA-256. Local
  imports have no historical baselines.
- `analyze` writes `static.json` with two candidate facts for this fixture:
  `fs.readFileSync` at `index.js:3` and `http.request` at `index.js:4`.
- `summary` reports `state: statically_analyzed`, `2 facts`, `0 events`, and no
  findings. A static fact is a lead, not a malicious verdict.

Inspect the artifacts:

```sh
ls .weevil-demo/runs/"$RUN_ID"
cat .weevil-demo/runs/"$RUN_ID"/static.json
```

The run directory contains `config.json`, `manifest.json`, `static.json`,
`evidence.sqlite3`, `events.jsonl`, `report.json`, and `report.html`. The SQLite
store is append-only for facts, events, posts, and artifacts.

## 4. Behavioral demo (Docker)

Build both worker images once, and reuse the fixtures generated in section 3:

```sh
docker build -t weevil-worker:local worker
docker build -f worker/Dockerfile.python -t weevil-python-worker:local worker
```

Acquire the malicious npm fixture and run its install and import scenarios:

```sh
weevil_demo() { python -m weevil --workspace .weevil-demo "$@"; }
RUN_ID=$(weevil_demo new npm weevil-fixture-npm-positive 1.0.0)
weevil_demo acquire "$RUN_ID" --local-file fixtures/weevil-fixture-npm-positive-1.0.0.tgz
weevil_demo run-npm "$RUN_ID" --timeout 90
weevil_demo freeze-replay "$RUN_ID"
weevil_demo report-json "$RUN_ID"
weevil_demo summary "$RUN_ID"
```

Expected result:

- Two experiments complete: `npm_install` and `npm_import`.
- Each experiment directory holds `replay.json`, `trace.log`, `stdout.txt`,
  `stderr.txt`, and `sink.jsonl`.
- `sink.jsonl` records a POST to `/collect` carrying the synthetic decoy token.
  The fixture reads `/work/.npmrc` and sends it to the worker's loopback sink.
- The report lists the events and experiments. Findings stay empty until an agent
  mode records cited posts; the benchmark in section 5 does that with a scripted
  model.

Run one PyPI case the same way, substituting the wheel and module name:

```sh
RUN_ID=$(weevil_demo new pypi weevil-fixture-pypi-positive 1.0.0)
weevil_demo acquire "$RUN_ID" --local-file fixtures/weevil_fixture_pypi_positive-1.0.0-py3-none-any.whl
weevil_demo run-pypi "$RUN_ID" --module weevil_fixture_pypi_positive --timeout 90
weevil_demo freeze-replay "$RUN_ID"
```

To replay one frozen experiment in a fresh worker:

```sh
weevil_demo replay "$RUN_ID" EXPERIMENT_ID
```

Replay verifies the frozen manifest, artifact bytes, image ID, command, and trace
digests before starting. Trace bytes can vary between runs, so equal completion
status is not a claim of identical behavior.

## 5. Reproduce the locked benchmark

The benchmark runs the four synthetic cases, verifies their pinned hashes and
labels against observed sink events, then scores three modes on cloned evidence.
It needs both worker images from section 4.

```sh
python -m weevil benchmark --output-dir .weevil/benchmark
```

Expected summary:

```text
{"output": ".weevil/benchmark/results.json", "metrics": {...}}
```

The command exits 0 only when all four cases complete. Inspect
`.weevil/benchmark/results.json` and [the recorded results](../bench/RESULTS.md).
To resume after an interruption, add `--resume`; completed cases are verified and
reused, while failed cases remain explicit abstentions until a retry succeeds.

Run the Docker-gated test suite as well:

```sh
WEEVIL_DOCKER_TEST=1 .venv/bin/python -m pytest -q
```

## 6. Troubleshooting

- `worker image is unavailable`: build the image from section 4, or pass the image
  explicitly with `--image`.
- `run id must be lowercase hexadecimal`: copy the ID printed by `new`; do not
  hand-write one.
- `run already has an acquisition manifest` or `static report`: each run is
  single-use per stage. Create a new run instead of reusing the directory.
- `dependency must be name@exact-version`: npm dependencies are prefetched
  explicitly and mounted read-only. The worker never fetches them.
- A scenario fails while the package looks harmless: missing dependencies and
  incomplete runs reduce coverage. They are recorded as failures, not as a
  benign verdict.
