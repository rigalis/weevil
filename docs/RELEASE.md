# Release checklist

This checklist prepares the 0.1.0 initial public release. It produces and verifies
a buildable package and a reproducible benchmark run. It does not publish, tag, or
push anything; those remain separate actions that require an explicit instruction.

## Frozen inputs

| Input | Pinned value |
|---|---|
| Python | 3.12 or newer |
| Package version | 0.1.0 (`pyproject.toml` and `weevil.__version__`) |
| Runtime dependencies | `tree-sitter>=0.25,<0.27`, `tree-sitter-javascript>=0.25,<0.26` |
| Dev dependencies | `pytest>=8,<10`, `ruff>=0.9,<1`, `mypy>=1.11,<2` |
| npm worker base | `node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb` |
| PyPI worker base | `python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64` |
| PyPI worker tooling | `setuptools==84.2.1`, `wheel==0.48.0`, `packaging==26.4` |
| Report schema | 1 |
| Benchmark | `synthetic-v1`, model `scripted-evidence-v1` |

Fixture hashes (SHA-256) are enforced by the benchmark runner:

| Case | SHA-256 |
|---|---|
| `npm-decoy-postinstall` | `18adeb9b2bcca5533b68d4ed43baa7c796d346e09f575a90a7cfa87bcea414c5` |
| `pypi-decoy-import` | `ac7c8eab4a13c06ed715ec3ac2aab729b5b97461c78bd095d1e53945cdd45c1e` |
| `npm-benign-postinstall` | `140cf76525ef31be5f406600b35577e90b532f1e02711605a858e7116648d218` |
| `pypi-benign-import` | `e4ce70899e18fa25441ea43b729294d8e43df2dbfb3f5ad6fd1b5cb22f00e94d` |

Default run ceilings are recorded in `config.json` per run. The CLI defaults are
3600 seconds, 250,000 tokens, and 100,000,000 artifact bytes. The benchmark uses
300 seconds, 25,000 tokens, and 1,000,000 bytes.

## 1. Clean-machine verification

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
python -m ruff check src tests
python -m mypy
python -m pytest -q
weevil --version
```

Expected: lint and type checks pass, the default suite passes with only the
Docker-dependent tests skipped, and `weevil --version` prints `weevil 0.1.0`.

## 2. Behavioral and benchmark check

```sh
docker build -t weevil-worker:local worker
docker build -f worker/Dockerfile.python -t weevil-python-worker:local worker
WEEVIL_DOCKER_TEST=1 python -m pytest -q
python -m weevil benchmark --output-dir .weevil/benchmark
```

Expected: the Docker suite passes, all four cases complete, and `results.json`
reports two true positives and no false positives for the single and multi modes.
The static mode is expected to report one false positive on the dormant-helper
fixture. The benchmark command exits non-zero if any case is incomplete.

The release workflow in `.github/workflows/release.yml` runs the same steps on a
tag or manual dispatch and uploads `results.json` as an artifact.

## 3. Package check

```sh
python -m pip install --upgrade build
python -m build
python -m pip install --force-reinstall dist/weevil-0.1.0-py3-none-any.whl
weevil --version
python -m pip check
```

Expected: the sdist and wheel build, the console entry point works, and dependency
resolution is consistent. The `package` job in `.github/workflows/ci.yml` runs this
check on every push and pull request.

## 4. Reproducibility review

- Confirm `pyproject.toml` and `weevil.__version__` still agree. `tests/test_package.py`
  enforces this.
- Confirm the fixture hashes above still match `src/weevil/benchmark_cases.py`.
- Confirm the worker base-image digests above still match `worker/Dockerfile` and
  `worker/Dockerfile.python`.
- Keep `bench/results.json` and `bench/RESULTS.md` together; they are a matched
  pair. Re-running the benchmark overwrites local output under `.weevil/`, which is
  ignored by git.
- Re-read [SECURITY.md](SECURITY.md) and the limits in
  [CASE_STUDIES.md](CASE_STUDIES.md) before making a performance claim.

## 5. What this release is not

- It is not a claim of real-world malware detection accuracy. The benchmark has four
  synthetic cases.
- It is not a sandbox for arbitrary unknown malware. Run truly untrusted packages
  only on a dedicated disposable VM.
- It does not include provider credentials, published packages, or a hosted service.
- It does not publish itself. Tagging and pushing are deliberate operator actions.
