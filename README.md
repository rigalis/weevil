<p align="center">
  <img src="assets/good_banner.png" alt="weevil logo" width="640">
</p>

Release forensics for npm and PyPI. Weevil examines a suspicious package release to establish what it actually does, and presents the supporting evidence.

It pins the exact artifact selected (verified by hash), scans the source for concerning behavior, executes the install and import steps inside an isolated container with no network access, and produces a report in which every finding is linked to a specific piece of evidence. A static signal is treated as a lead for investigation, not as proof of malicious intent. Where a check cannot be completed, that limitation is recorded explicitly rather than treated as a clean result.

<p align="center">
  <img src="assets/flow.png" alt="Weevil flow: get the package, scan the source, run it locked down, save the evidence, make the report" width="980">
</p>

## quickstart

you need python 3.12 or newer. the offline demo needs no docker and never touches a registry.

```sh
pip install -e .
# make the test packages first, steps are in docs/TUTORIAL.md section 3
weevil_demo() { python -m weevil --workspace .weevil-demo "$@"; }
RUN_ID=$(weevil_demo new npm weevil-fixture-npm-positive 1.0.0)
weevil_demo acquire "$RUN_ID" --local-file fixtures/weevil-fixture-npm-positive-1.0.0.tgz
weevil_demo analyze "$RUN_ID"
weevil_demo report-html "$RUN_ID"
weevil_demo summary "$RUN_ID"
```

<p align="center">
  <img src="assets/real-run-terminal.png" alt="weevil real run in a terminal" width="920">
</p>

that screenshot is the real six run from the table below, not the offline demo commands above. same flow tho: acquire with baselines, scan, run it in docker, then let a local model look at the evidence. 6 static facts, both docker scenarios completed, 3,057 trace events, and the model stage added 3 cited posts using 30,978 tokens.

want to actually run the package? build the two workers first:

```sh
docker build -t weevil-worker:local worker
docker build -f worker/Dockerfile.python -t weevil-python-worker:local worker
weevil --workspace .weevil run-npm RUN_ID --timeout 90
weevil --workspace .weevil run-pypi RUN_ID --module package_module --timeout 90
weevil --workspace .weevil freeze-replay RUN_ID
weevil --workspace .weevil replay RUN_ID EXPERIMENT_ID
```

## stuff it can do

| part | status | notes |
|---|---|---|
| runs and evidence store | done, tested | one sqlite db per run, config hash saved, budgets stay after a resume |
| getting packages | done, tested | from a registry or a local file, pinned by hash, old versions saved as baselines too |
| source scanning | done, tested | javascript with tree-sitter, python with the stdlib ast, every signal has a file and line |
| npm runs | done, tested | offline container, fresh one per run, loopback sink catches data being sent out |
| pypi runs | done, tested | build, import and console entry points, no internet and no deps fetched inside |
| replay | done, tested | hashes are frozen first, then it checks the inputs again before rerunning |
| reports | done, tested | json, html and a short summary, all of it linked to evidence ids |
| agent modes | done, tested live | ran end to end against a local ollama model on a real pypi run, see real runs below |

## the locked box bit

the package only ever runs on a docker host you control. inside, it gets no special permissions, no credentials, no docker socket and no internet. we trace what it does, and there is a loopback sink sitting there in case it tries to send data out. if it tries, that attempt shows up as evidence. more detail is in [docs/SECURITY.md](docs/SECURITY.md).

this is an isolation boundary, not a magic safe box. only run the included test packages, or use a disposable vm for anything real.

## real runs, not test data

these are runs against actual registry packages, on this laptop, with the docker workers and a local model. no cloud key needed.

| package | what ran | result |
|---|---|---|
| npm `is-number` 7.0.0 | registry download with baselines, source scan, docker install and import | both runs completed, 5,092 trace events, 0 static facts |
| pypi `six` 1.17.0 | registry download with baselines, source scan, docker build and import | both runs completed, 6 static facts, 3,057 trace events |
| live agents on that six run | local qwen2.5-coder 7b through ollama, no cloud key | 3 cited posts, 3 suspicious findings, 0 observed, 30,978 tokens, agent stage took about 5m 40s |

The claims produced by the local model were limited in depth, largely noting the presence of `exec` and `__import__` in six. This is acceptable in context because the verdict rules recorded them as suspicious and unconfirmed. A finding is classified as observed only when it is supported by actual worker events. A larger model would likely produce stronger claims, but the underlying pipeline is the important part, and it now operates end to end on real packages.

Model used for the live run: `qwen2.5-coder:7b-instruct-q4_K_M-16k`, served locally through Ollama. Qwen2 architecture, 7.6B parameters, Q4_K_M quantized GGUF, 4.7 GB on disk, with context set to 16k for this run. No cloud credentials were required, and all inference stayed on this machine.

Test environment: this laptop, AMD Ryzen 7 7840HS (8 cores, 16 threads), NVIDIA RTX 4050 Laptop GPU (6 GB VRAM), 14 GiB RAM, Arch Linux. Python 3.14, Docker 29, Ollama 0.40. The reported agent time of about 5 minutes 40 seconds reflects this machine and will vary elsewhere.

## benchmark

locked run over 4 cases in docker, artifacts pinned by hash. two malicious ones (npm decoy postinstall and pypi decoy import, both read a decoy credential and post it to the loopback sink) and two benign controls with the same shapes but no sending. labels are checked against the actual sink events before anything gets scored. full results are in [bench/RESULTS.md](bench/RESULTS.md).

| way of checking | tp | fp | tn | fn | precision | recall | est tokens per case |
|---|---:|---:|---:|---:|---:|---:|---:|
| just static scanning | 2 | 1 | 1 | 0 | 0.667 | 1.000 | 0 |
| one agent | 2 | 0 | 2 | 0 | 1.000 | 1.000 | 1,244 |
| multi agent | 2 | 0 | 2 | 0 | 1.000 | 1.000 | 3,935 |

how to read it: static scanning only flags a network-call lead and uses no model tokens. one agent and multi agent then work from the same collected evidence under the same ceilings (25,000 tokens and 300 seconds per case), and the token numbers above are the mean across the 4 cases from the recorded runs. both agent modes scored clean, and multi used about 3x the tokens for no gain. sample is tiny (2 positive, 2 negative) so treat this as a smoke test, not real world accuracy.

## repo map

```
src/weevil/cli.py              every command lives here
src/weevil/acquire.py          getting packages and old versions, pinned by hash
src/weevil/signals.py          sketchy stuff found in source, with tracers next to it
src/weevil/worker.py           the locked down container runs
src/weevil/storage.py          sqlite evidence store
src/weevil/verdict.py          the fixed rules for what counts as a finding
src/weevil/orchestrator.py     agent modes, budgets, agents challenging each other
src/weevil/replay.py           freeze hashes, check them, rerun
src/weevil/report.py           json and html reports
src/weevil/benchmark*.py       the 4 test cases and the runner
worker/                        dockerfiles for the npm and python workers
docs/                          tutorial, architecture, case studies, evaluation, security
```

## docs

- [setup tutorial](docs/TUTORIAL.md) start here, it goes from a fresh clone to a full run
- [architecture](docs/ARCHITECTURE.md) how the pipeline and evidence model fit together
- [multi agent harness](docs/AGENT_HARNESS.md) what the agent roles do
- [case studies](docs/CASE_STUDIES.md) two bad packages and two fine ones, with the actual evidence
- [evaluation](docs/EVALUATION.md) how to evaluate it properly on real data
- [security](docs/SECURITY.md) the worker threat model
- [changelog](CHANGELOG.md)

## dev stuff

```sh
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
python -m pytest -q
python -m ruff check src tests
python -m mypy
```
