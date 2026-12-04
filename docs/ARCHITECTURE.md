# Architecture guide

Weevil investigates one exact release at a time. It records what it acquired, what
it observed, what each agent claimed, and how a deterministic rule turned those
records into a finding. Every claim in a report points at an evidence ID that exists
in the same run.

This guide describes the code that ships at version 0.1.0. For the trust boundary,
read [SECURITY.md](SECURITY.md). For a runnable walkthrough, read
[TUTORIAL.md](TUTORIAL.md).

## Pipeline

```text
 new -> acquire -> analyze -> (run-npm | run-pypi) -> run-agents
                          \-> report-json / report-html / summary
 acquire -> freeze-replay -> replay
 benchmark -> static / single / multi scoring
```

1. **Create.** `cli.new` writes an immutable `config.json` with the wall-clock,
   token, and artifact-size ceilings, then inserts an `Investigation` row. The
   budget starts at creation and survives resumes.
2. **Acquire.** `manifest.acquire_release_set` resolves the exact release, verifies
   registry integrity, stores content-addressed blobs, and records earlier releases
   as baselines. `acquire_local` imports an offline archive with no baselines.
   `archive.extract_archive` rejects traversal, links, duplicates, and excess size.
3. **Analyze.** `diff.compare_trees` compares a target with each baseline.
   `npm_trace` and `python_trace` map lifecycle, import, build, and CLI surfaces
   without executing package code. `signals.scan_static_signals` records facts with
   source spans. Output goes to `static.json`.
4. **Execute.** `worker.DockerWorker` runs one named scenario in a fresh container
   with no external network, a read-only root, bounded tmpfs and resources, and a
   loopback sink. `npm_scenarios` and `pypi_scenarios` record experiments, raw
   syscall traces, bounded output, and sink observations.
5. **Challenge.** `agent_runtime` runs specialists against typed read-only views.
   `orchestrator` schedules the diff and provenance roles, a bounded experiment
   request, and one skeptic follow-up. `model_http` is the live provider adapter;
   `benchmark.ScriptedEvidenceModel` is the deterministic evaluation model.
6. **Judge.** `verdict.derive_findings` applies fixed rules. A finding is
   `observed` only when a supporting ID is an event; a challenge yields
   `inconclusive`; otherwise it is `suspicious`. `report` validates referential
   integrity, and `presentation` renders HTML and terminal output.
7. **Replay.** `replay.freeze_replay` pins manifest, artifact, image, command, and
   trace digests. `verify_replay` rejects changed inputs before a fresh run.

## Evidence model

The SQLite store (`storage.py`, `schema.sql`) holds investigations, artifacts,
facts, experiments, events, posts, findings, and token usage. Facts and events are
observations. Posts are claims and must cite existing evidence. Findings are
derived from posts, not written by the model.

IDs are stable and content-derived. Artifacts are addressed by SHA-256, and blobs
are verified before extraction or mounting. The store is append-only at the trigger
layer for facts, events, posts, and artifacts. A host operator can still edit files
or replace the database; replay digests detect changed inputs but are not signed
attestations.

## Deterministic verdict rules

| Input | Status |
|---|---|
| Supporting evidence includes an observed event | `observed` |
| No event, and a skeptic challenge exists | `inconclusive` |
| No event and no challenge | `suspicious` |
| Prior release explains the signal | `benign_explanation` |

The model never sets a status directly. It can only add a claim with valid evidence
IDs, request a named scenario, or request a typed read.

## Module map

| Area | Modules |
|---|---|
| CLI and config | `cli.py`, `config.py`, `budget.py` |
| Registry and archives | `acquire.py`, `npm.py`, `pypi.py`, `manifest.py`, `history.py`, `archive.py` |
| Static analysis | `diff.py`, `signals.py`, `npm_trace.py`, `python_trace.py` |
| Execution boundary | `worker.py`, `trace.py`, `npm_scenarios.py`, `pypi_scenarios.py` |
| Agents | `agent_runtime.py`, `agent_tools.py`, `orchestrator.py`, `experiment_agent.py`, `model_http.py` |
| Verdicts and reports | `verdict.py`, `report.py`, `presentation.py`, `replay.py` |
| Evaluation | `benchmark.py`, `benchmark_cases.py`, `evaluation.py` |
| Shared records and storage | `models.py`, `storage.py`, `schema.sql` |

## Run artifacts

| Path | Contents |
|---|---|
| `config.json` | Immutable ceilings and canonical digest |
| `manifest.json` | Target artifacts, baselines, gaps, and source |
| `static.json` | Extracted facts, source traces, and baseline comparisons |
| `evidence.sqlite3` | Append-only evidence board and usage |
| `events.jsonl` | Run lifecycle events |
| `experiments/<id>/` | Replay manifest, raw trace, output, and sink log |
| `replay_bundle.json` | Frozen input and trace digests |
| `report.json`, `report.html` | Versioned, evidence-linked reports |

## Failure behavior

Acquisition errors, missing dependencies, malformed model replies, and budget
exhaustion are recorded explicitly. Interrupted investigations can resume, and the
benchmark treats failed cases as abstentions rather than negatives. A partial run is
never reported as a benign verdict.

## Limitations

- The benchmark has four synthetic cases. It is a pipeline smoke test, not a
  real-world detection claim.
- The scripted model is deterministic. Live-model behavior and cost are not
  validated by the default suite.
- Docker is controlled by a powerful daemon. It is not a defense against kernel or
  daemon vulnerabilities.
- Trace collection sees only executed scenarios. An empty trace is not proof of
  safety.
- npm and PyPI are supported. Other ecosystems are out of scope.
- The live adapter validates structured replies after receipt; it does not use
  provider-native schema constraints or HTTP proxies.
- Reports are reproducible from the local store, not cryptographically signed.

See [CASE_STUDIES.md](CASE_STUDIES.md) for worked examples of these behaviors.
