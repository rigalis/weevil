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
  <img src="assets/demo-terminal.png" alt="weevil demo running in a terminal" width="920">
</p>

that is mostly it. you get 2 facts from the source (`fs.readFileSync` on line 3 and `http.request` on line 4 in index.js) and zero findings. those facts are leads to look at, not a verdict.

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
| npm runs | done, tested | offline container, fresh one per run, fake local server catches data being sent out |
| pypi runs | done, tested | build, import and console entry points, no internet and no deps fetched inside |
| replay | done, tested | hashes are frozen first, then it checks the inputs again before rerunning |
| reports | done, tested | json, html and a short summary, all of it linked to evidence ids |
| agent modes | done, tested with a fake model | the live llm mode is written too, key stays in your env var |

## the locked box bit

the package only ever runs on a docker host you control. inside, it gets no special permissions, no credentials, no docker socket and no internet. we trace what it does, and there is a fake local server sitting there in case it tries to send data out. if it tries, that attempt shows up as evidence. more detail is in [docs/SECURITY.md](docs/SECURITY.md).

this is an isolation boundary, not a magic safe box. only run the included test packages, or use a disposable vm for anything real.

## benchmark stuff

4 fake packages, 2 bad and 2 fine, all pinned by hash and run in docker. full results are in [bench/RESULTS.md](bench/RESULTS.md).

| way of checking | tp | fp | tn | fn | precision | recall | est tokens per case |
|---|---:|---:|---:|---:|---:|---:|---:|
| just static scanning | 2 | 1 | 1 | 0 | 0.667 | 1.000 | 0 |
| one scripted agent | 2 | 0 | 2 | 0 | 1.000 | 1.000 | 1,244 |
| scripted multi agent | 2 | 0 | 2 | 0 | 1.000 | 1.000 | 3,935 |

honest bit: running the package removed the one false positive from static scanning. but multi agent did not beat the single agent here and it used about 3x the tokens. also this is only 4 fake cases so please do not quote it as real world accuracy. the scripted model is fake too, it just picks which evidence to cite.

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
src/weevil/benchmark*.py       the 4 fake test cases and the runner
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

## Honest limitations

- The dynamic execution stage requires Docker on a machine under your control. The offline demonstration does not.
- Tracing can miss behavior that is not exercised. An empty trace therefore does not, by itself, establish that a package is safe.
- Live model mode transmits the selected evidence to the API endpoint you configure. Your API key remains in an environment variable.
- The benchmark comprises four synthetic cases. It should be read as a pipeline smoke test, not as a measure of detection accuracy on real world packages.
