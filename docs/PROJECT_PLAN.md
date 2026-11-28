# Weevil: technical roadmap and evaluation plan

- **Status:** proposed implementation plan, 28 November 2026
- **Repository:** `rigalis/weevil`
- **Owner:** rigalis
- **Planned scope:** npm and PyPI release investigation
**Planning estimate:** 32 focused commits across eight phases; roughly 14–18 weeks at 15–20 focused hours per week for one developer. These are planning estimates, not a delivery promise.

## 1. Project in one paragraph

Weevil is a multi-agent supply-chain forensics harness for published npm and PyPI package releases. It collects the exact release artifact and nearby historical releases, extracts reproducible static facts, runs selected lifecycle behaviors in an isolated and instrumented worker, and lets specialist LLM agents investigate and challenge one another through an append-only evidence board. It produces an evidence-backed verdict with exact artifact hashes, code locations, behavioral traces, uncertainty, and replay instructions. The intended improvement over a conventional scanner is **better decisions and better evidence for the same investigation budget**, not simply more alerts or more agent messages.

## 2. Why this should exist

A dependency scanner can tell a developer that a package version is known to be malicious, but that can happen after the version has been removed. An anomaly scanner can flag a new install hook, but legitimate packages also add hooks. Behavioral systems can record file, command, and network activity, yet a human still has to connect those events to the release diff and decide what they mean. [OpenSSF Package Analysis](https://openssf.org/blog/2022/04/28/introducing-package-analysis-scanning-open-source-packages-for-malicious-behavior/) already performs package behavior collection; Weevil must show a measurable gain from agent-directed experiments, cross-version comparison, explicit challenges, and reproducible explanations.

The primary user is a security engineer or package maintainer reviewing an unfamiliar release. The input is an ecosystem, package name, and version or a local release artifact. The output is an investigation folder and machine-readable report, not an automatic accusation or an unreviewed blocklist entry.

### User-visible success criteria

1. An analyst can run `weevil investigate npm:<name>@<version>` or `weevil investigate pypi:<name>==<version>` and receive a report with the exact inputs and evidence used.
2. A suspicious observation can be replayed in a disposable worker from the saved run manifest and immutable input artifact.
3. The report separates **observed behavior**, **static suspicion**, **agent inference**, and **unknowns**.
4. The tool gives a useful answer when no earlier release exists, a release is withdrawn, a sandbox experiment fails, or the package requires unavailable external services.
5. On a fixed evaluation set, the multi-agent design improves detection or analyst efficiency relative to simpler baselines at a stated false-positive rate and cost.

### Non-goals for the first release

- Live blocking of package-manager traffic or automated registry takedowns.
- Claiming that a package is safe because a sandbox run showed no suspicious behavior.
- Full deobfuscation of every language, packed binary, or staged payload.
- Executing submitted packages on a developer's host machine.
- Supporting every package ecosystem in the first release.

## 3. Architecture

```text
CLI / batch evaluator
    |
    v
orchestrator and run budget ---------------> append-only board
    |                                              ^
    +--> acquisition --> content-addressed store  |
    |         |                                    |
    |         +--> metadata + safe extraction -----+
    |         +--> release history + file diff ----+
    |                                              |
    +--> static fact extractors --------------------+
    |                                              |
    +--> sandbox experiment service --> raw trace --+
    |                                              |
    +--> specialist LLM agents <--------------------+
    |
    +--> deterministic evidence checks --> report exporter
```

The **control plane** is a Python service and CLI. It owns task state, evidence IDs, work queues, token budgets, and report generation. The **data plane** contains downloaded artifacts, extracted trees, diffs, sandbox images, and raw traces. Agents only see bounded, typed tool outputs from the control plane. They never receive host shell access or the ability to mutate an evidence record. A separate worker executes package code; the LLM process does not.

### Concrete implementation choices

| Layer | Initial choice | Reason and boundary |
|---|---|---|
| Orchestration | Python 3.12, `asyncio`, typed data models | Package tooling and LLM APIs are readily accessible; concurrency is mostly waiting on network, models, and workers. |
| Persistence | SQLite in WAL mode plus a content-addressed artifact directory | A single-machine run needs durable resumability without operating a database server. |
| Parsing | Tree-sitter for JavaScript and Python AST facts; bounded textual fallback | Source spans survive formatting differences better than regex-only matching. |
| Model interface | OpenAI-compatible adapter behind one protocol | Model swaps and single-agent ablations should require configuration changes, not agent rewrites. |
| Worker transport | Queue of typed experiment specifications and results | An agent describes a test; a separate service validates and runs it. |
| Runtime capture | Worker-level process/file/socket tracing plus local DNS/HTTP sink logs | Raw events allow review independent of model narration. |
| Reports | Versioned JSON and self-contained HTML | JSON supports scoring and integration; HTML supports analyst review without a service. |

Pin the exact Node, npm, Python, pip, worker image, parser, and model versions in each run manifest. Package-manager behavior changes over time; an unpinned runtime could make two runs of the same artifact observe different lifecycle steps. The initial worker tracer can launch a process under a syscall tracer inside the dedicated worker VM and normalize `exec`, file-open, DNS, and connect events. The tracer and tracee must have separate privileges, and the tracee must not gain control of the tracer; the system should retain raw traces because normalization can lose details. Tracing may change timing or be detected by a package, so a clean trace is evidence only for the scenarios actually run.

The minimum persistent schema is:

| Entity | Important fields | Purpose |
|---|---|---|
| `investigations` | ID, ecosystem, package, version, state, timestamps, configuration hash | Reproduce a run and its limits. |
| `artifacts` | SHA-256, source URL or local path, size, retrieval status | Pin the exact bytes examined. |
| `facts` | ID, kind, artifact hash, file path, line/span, normalized value | Store extracted observations independently of an agent's prose. |
| `experiments` | ID, scenario, image digest, limits, inputs, status | Replay a behavioral test. |
| `events` | experiment ID, timestamp, process, operation, target, data digest | Preserve the raw runtime observation. |
| `posts` | ID, agent, claim, cited fact/event IDs, parent post, timestamp | Append-only agent discussion. |
| `findings` | ID, category, status, supporting IDs, contradicting IDs | Separate the current conclusion from the evidence. |
| `usage` | agent, model, tokens, latency, estimated cost | Make effectiveness per dollar measurable. |

SQLite is sufficient for a single-machine MVP. Database triggers reject updates and deletes to `posts`, `facts`, and `events`; corrections are new records that supersede earlier ones. Large blobs live in a content-addressed directory, and database rows reference hashes. Append-only storage improves traceability but does not make a local database cryptographically tamperproof; artifact digests and an export manifest support independent replay.

### Investigation states

`queued -> acquired -> statically_analyzed -> experiments_planned -> experiments_run -> challenged -> reported`.

An acquisition or sandbox error moves the run to `partial`, with a report that names the missing evidence. A retry creates a new attempt record; it does not erase the failed attempt. Every stage is idempotent against the same artifact hash and configuration hash so interrupted batch runs can resume.

## 4. Package acquisition and static analysis

### Acquisition

The fetcher uses registry metadata only to locate files and historical releases; the artifact bytes are the source of truth. For npm, record the tarball, package metadata, integrity field where available, publication time, maintainers, repository URL, dependencies, and lifecycle scripts. For PyPI, record every distribution file for the chosen version and its digests and metadata; a wheel and source distribution can contain materially different content. [PyPI's JSON API](https://docs.pypi.org/api/json/) exposes release file information, and [npm documents package lifecycle behavior](https://docs.npmjs.com/using-npm/scripts.html/).

Select up to five earlier releases by publication time, not lexicographic version order. If one is unavailable, record the absence rather than silently substituting another version. Accept local artifacts so withdrawn versions and offline benchmark fixtures can still be examined. Save retrieval failures and the chosen baseline policy in the run manifest.

Archives are treated as hostile data. Inspect members before extraction, reject absolute paths, parent traversal, hard links and symlinks in the MVP, and cap member count, individual size, expanded size, path length, and nesting. Extract inside a disposable working directory and scan only regular files. Python's [tarfile guidance](https://docs.python.org/3/library/tarfile.html) explicitly notes that extraction filters alone do not prevent all archive attacks or denial of service.

### Static facts

The static pipeline emits facts rather than verdicts:

- **Release change:** added, removed, and modified files; file-size and entropy changes; manifest changes; new dependencies; new executable and binary files.
- **Lifecycle surface:** npm `preinstall`, `install`, `postinstall`, and other relevant scripts; PyPI build hooks and declared entry points. An import scenario is separate from an installation scenario.
- **Sensitive operations:** reads of credential-like paths or environment variables; process spawning; network APIs; decoding and execution primitives; write targets outside the package directory.
- **Historical deviation:** first-ever install hook, new publisher identity, changed repository, unusual release interval, novel binary, or major payload growth. These are context signals, not proof of malice.
- **Source linkage:** AST location, enclosing function, and references from a manifest hook to the code it invokes. Prefer parsers over regex for JavaScript and Python; keep a fallback text view for unsupported syntax.

Each fact has a stable ID and cites the exact file hash and source span. Agents can ask for a bounded code window or a structured AST summary; they cannot request the entire package as an unbounded prompt. Inputs supplied by packages are untrusted text and are quoted and length-limited in model prompts to reduce prompt injection and runaway context use.

## 5. Behavioral worker and containment

Behavioral analysis is the highest-risk and most valuable part of Weevil. The worker starts from a pinned image and a fresh filesystem, receives only the exact artifact and prefetched dependencies, and has no access to developer credentials, the host home directory, the Docker socket, or source repositories. Use a dedicated worker VM for untrusted-package execution; within it, run disposable, non-root containers with a read-only base filesystem, bounded writable scratch space, dropped capabilities, seccomp, no privilege escalation, and limits on CPU, memory, processes, disk, and wall-clock time. Rootless Docker and its security options help enforce this layer; [Docker's rootless documentation](https://docs.docker.com/engine/security/rootless/) and [resource-limit documentation](https://docs.docker.com/engine/containers/resource_constraints) describe the relevant controls. Container isolation must be tested rather than assumed perfect.

The collector prefetched dependencies **without executing lifecycle scripts**, so the experiment can run offline with pinned inputs. Weevil then executes specific scenarios inside the worker:

| Scenario | npm | PyPI | What it can reveal |
|---|---|---|---|
| Install | Package installation with scripts enabled | Wheel installation or source build with build hooks | Install-time commands and file/network behavior. |
| Import/load | Import main export or selected entry point | Import top-level module or selected entry point | Behavior delayed until application use. |
| Declared CLI | Run a declared binary with benign arguments | Run a declared console script with benign arguments | Behavior behind command entry points. |

The worker supplies a fake home directory, synthetic project files, and recognizable decoy secrets. In the default experiment, real internet egress is blocked and attempted connections are recorded. A separate sinkhole scenario permits traffic only to an isolated local DNS/HTTP collector; the collector logs requests and whether a decoy value was included. A normal Docker bridge network is not a substitute for an egress policy, and `--network none` provides no route to a sinkhole, so these are distinct network modes. [Docker's `none` network documentation](https://docs.docker.com/engine/network/drivers/none/) specifies its isolation behavior.

Collect process trees, command arguments with sensitive values redacted, selected file operations, DNS queries, connection attempts, HTTP requests to the sinkhole, exit codes, stdout/stderr, and timeout/resource failures. Each observation is tied to an experiment ID and pinned image digest. Do not label an unobserved path harmless: dynamic coverage is incomplete and malware may depend on platform, environment, timing, or remote content.

## 6. Agent protocol and verdicts

Weevil uses four specialist agents plus a deterministic orchestrator. The roles are deliberately different so that adding agents produces independent evidence or a useful challenge rather than four paraphrases of the same prompt.

| Agent | Inputs | Required output | Allowed actions |
|---|---|---|---|
| Diff analyst | Current and baseline file/AST facts | Changed behavior hypothesis with source IDs | Read-only fact and code tools. |
| Provenance investigator | Release timeline and metadata facts | Anomaly or continuity assessment with cited history | Read-only metadata tools. |
| Experimenter | Static hypotheses and prior traces | A bounded scenario plan and observation-based claim | Request enumerated sandbox scenarios. |
| Skeptic | All claims and supporting evidence | Specific benign alternative, contradiction, or missing test | Read-only tools and one bounded follow-up experiment request. |

The diff and provenance agents begin independently. The experimenter can inspect initial static facts in parallel, but its targeted experiments run after hypotheses arrive. The skeptic reviews the strongest claims and may request a discriminating replay. Agents post to the board with `claim_type`, `evidence_ids`, `confidence`, and `requested_test`; a post without evidence IDs is kept as a hypothesis and cannot be promoted to an observed finding.

The orchestrator enforces a maximum number of turns, tool calls, experiment requests, wall-clock minutes, and tokens per package. It deduplicates equivalent requests and checks tool arguments before dispatch. The final report is assembled from facts and experiments; an LLM may explain the evidence, but it does not invent a runtime event or override a deterministic check.

### Finding statuses

| Status | Required basis | Example |
|---|---|---|
| `observed` | A stored runtime event with pinned inputs | Install script read a decoy token and sent it to the isolated sink. |
| `suspicious` | Static or historical indicators without a decisive runtime event | First-ever postinstall hook invokes encoded JavaScript. |
| `benign_explanation` | Evidence supports a normal purpose for a signal | Installer downloads a documented platform binary from the package's declared release host. |
| `inconclusive` | Missing artifact, failed setup, or insufficient coverage | Package requires an unavailable external service before the relevant code runs. |

An investigation-level `high_risk` verdict requires explicit rules over findings, such as a decoy-credential read followed by an outbound request containing that value, or similarly strong human-reviewable evidence. An unusual release cadence alone can never trigger it. Reports must display the alternative explanation and the evidence that did or did not rule it out.

## 7. Report and developer experience

The CLI exposes `investigate`, `replay`, `report`, `batch`, and `eval` commands. `investigate` accepts a package reference or local artifact and emits a compact terminal summary plus a run directory. `replay <experiment-id>` reruns the recorded scenario with the same artifact and image digest when those inputs remain available. `report` exports JSON and a self-contained HTML file with the release timeline, changed-file list, agent discussion, evidence graph, process tree, network attempts, and uncertainties. Batch mode writes an aggregate CSV/JSONL suitable for evaluation.

A report should answer, in order: **What changed? What did the package actually do? How does this differ from earlier releases? What did the skeptic challenge? What can be reproduced? What remains untested?** A developer should be able to inspect the cited file and raw event directly from each statement.

### Expected impact and how to prove it

| Intended impact | Evidence needed before claiming it |
|---|---|
| Reduce analyst time spent reading large package diffs | Timed, paired triage study or measured end-to-end report time against a manual or single-agent workflow. |
| Catch malicious releases that simple rules miss | True positives unique to Weevil on a held-out set, with reproduced behavior and a review of why baselines missed them. |
| Avoid blocking legitimate install scripts | False-positive count on matched benign packages that include normal installation behavior. |
| Make findings actionable | A second investigator can reproduce the behavior from the exported manifest and identify the cited source path. |
| Keep analysis affordable | Per-release model tokens, worker CPU minutes, wall-clock latency, and cost per true positive. |

The report should not turn these intentions into claims before measurement. A visually polished timeline is useful, but the reproducible trace and controlled comparison carry the technical result.

Example evidence chain:

```text
artifact sha256:... -> package.json:postinstall -> setup.js:spawn
  -> experiment install-001 -> process reads fake ~/.npmrc
  -> isolated sink receives request containing decoy token
  -> skeptic checks whether earlier releases or documented setup do this
  -> report labels the observed behavior and cites all four links
```

This is an example of the desired report structure, not a claim that Weevil has found such a package.

## 8. Evaluation: numbers that would belong on a résumé

### Dataset and splits

Use [OpenSSF's malicious-packages reports](https://openssf.org/projects/malicious-packages/) as a source of **candidate positive labels**, then verify that exact artifacts are obtainable and the report actually identifies the tested release. Build matched benign controls from the same ecosystem and time window, including packages with legitimate install hooks; matching only against trivial packages would make false positives look artificially low. Keep related packages and campaigns in the same split, and hold out later releases or whole attack families for final evaluation. Freeze the test manifest, package hashes, model version, prompts, worker image, budget, and exclusions before running the final comparison. Do not feed the agents OpenSSF verdict text or a web search result that gives away the label.

The pilot target is **50 malicious + 200 matched benign releases** to validate acquisition and scoring. The final planning target is **200 malicious + 1,000 matched benign releases**, subject to artifact availability and a predeclared exclusion policy. These are sample-size targets, not achieved counts; publish the actual eligible denominators and every excluded case. A 1,000-benign denominator gives finer resolution near a 1% false-positive rate than a 100-benign denominator, but uncertainty remains and should be reported.

### Baselines and primary measures

Run all systems on the same frozen artifacts and within stated resource budgets:

1. Static rules only, built from Weevil's deterministic facts.
2. One LLM agent with the same tools and total token budget as the four-agent system.
3. An existing package scanner, where it supports the ecosystem and artifacts being tested; document setup and limitations rather than force an unfair comparison.

| Measure | Definition | Why it matters |
|---|---|---|
| Recall at <=1% false-positive rate | Malicious releases flagged / eligible malicious releases at a threshold producing <=10 false positives among 1,000 benign releases | Main detection-quality result. |
| Precision | True positives / all positive verdicts at the frozen threshold | Analyst workload, with the test-set prevalence stated. |
| Reproducible trace rate | Flagged malicious releases with replayable raw behavioral evidence / flagged malicious releases | Strength of evidence, not just a plausible story. |
| Median investigation time | Wall-clock from queued to report, excluding dataset preparation | Practical responsiveness. |
| Cost per release and per true positive | Model and worker costs divided by investigated releases and true positives | Whether the agent design is viable. |
| Ablation gain | Four-agent result minus single-agent result under matched budget | Whether the multi-agent structure itself helps. |
| Inconclusive rate | Runs lacking enough evidence / all eligible runs | Prevents failures from being silently counted as benign. |

Publish the full confusion matrix, Wilson 95% confidence intervals for proportions, paired uncertainty for baseline differences, per-ecosystem results, and a failure taxonomy. Pre-register which verdicts count as positive. No target accuracy is promised in advance, and no detected package is presented as a novel discovery until separately verified.

### Acceptance gate for a strong public claim

The public claim should require **a positive measured gain over the single-agent baseline under equal token and sandbox budgets**, while retaining a low false-positive rate and replayable evidence. If four agents do not beat one, simplify the system and report that result. A résumé line can then state actual counts and costs:

> Built Weevil, a four-agent supply-chain investigation harness with an append-only evidence board and isolated behavioral replay; analyzed **N** npm/PyPI releases, detected **X/Y** known malicious releases at **Z%** false-positive rate, and produced **T** reproducible traces at **$C** per investigation.

The placeholders are deliberately unfilled. Code size, commit count, and token volume can support the story but are not substitutes for measured quality.

## 9. Eight-phase timeline and 32-commit plan

The numbers below are a review structure, not a requirement to manufacture exactly 32 commits. Each commit should leave the repository buildable and have a focused change with a test or a reviewable artifact. **No files are to be staged, committed, or pushed unless the user explicitly requests that action.** When commits are requested, every commit message must contain **3–10 lowercase words only**; the proposed messages below follow that rule. Dates are relative to project start because the implementation schedule may change after the sandbox and dataset gates.

### Phase 1 — Foundation and evidence model, weeks 1–2

**Outcome:** a runnable CLI skeleton, stable schemas, a persistent append-only board, and tests for evidence integrity.

| # | Proposed commit message | Deliverable and acceptance evidence | Impact |
|---:|---|---|---|
| 1 | `bootstrap python project and tooling` | Package layout, pinned Python toolchain, lint/type/test commands, CI smoke job; clean checkout runs the checks. | Establishes reproducible development. |
| 2 | `define investigation and evidence schemas` | Typed models for artifacts, facts, experiments, claims, and findings; schema fixtures round-trip through JSON. | Makes agent output inspectable and versionable. |
| 3 | `add append only evidence storage` | SQLite migrations, immutable post/fact/event tables, content hashes, and mutation-rejection tests. | Preserves the record of why a verdict changed. |
| 4 | `add cli configuration and run budgets` | CLI entry point, run directory, structured logs, token/time limits, resume IDs; error-path tests. | Prevents runaway investigations and lost work. |

**Gate:** a synthetic run can record facts, posts, and a report stub, and attempts to alter earlier evidence fail.

### Phase 2 — Acquisition and release history, weeks 3–4

**Outcome:** exact package bytes and historical context can be acquired without executing package code.

| # | Proposed commit message | Deliverable and acceptance evidence | Impact |
|---:|---|---|---|
| 5 | `fetch npm metadata and artifacts` | Version lookup, tarball retrieval, digest verification, recorded errors, mocked registry tests. | Pins npm investigations to exact releases. |
| 6 | `fetch pypi metadata and artifacts` | Wheel and source-distribution lookup, digest checks, file selection, mocked PyPI tests. | Prevents missing behavior in alternate distributions. |
| 7 | `extract package archives with limits` | Safe extraction with traversal/link/bomb limits and hostile-archive fixtures. | Protects the acquisition stage itself. |
| 8 | `build release timelines and baselines` | Historical release selection, missing-version handling, metadata normalization, local-artifact mode. | Provides context without hiding gaps. |

**Gate:** given a package reference or local fixture, the tool produces a manifest of immutable artifacts and chosen baselines; no package script runs.

### Phase 3 — Static evidence, weeks 5–6

**Outcome:** the system can explain source and metadata changes before any LLM call or sandbox execution.

| # | Proposed commit message | Deliverable and acceptance evidence | Impact |
|---:|---|---|---|
| 9 | `normalize cross version file diffs` | Deterministic file diff, manifest changes, binary/size signals, snapshot tests. | Gives all agents the same factual starting point. |
| 10 | `trace npm lifecycle entry points` | JavaScript parser and manifest-to-code links for lifecycle scripts; representative package fixtures. | Identifies code likely to run at install time. |
| 11 | `trace python build and import surfaces` | Python AST facts for build hooks, imports, and console scripts; source/wheel comparison tests. | Covers PyPI's distinct execution paths. |
| 12 | `record static signals with provenance` | Sensitive-operation facts with stable IDs and file spans; dedupe and prompt-boundary tests. | Makes explanations attributable to source. |

**Gate:** a deterministic static report identifies what changed and where, and a reviewer can open every cited span.

### Phase 4 — Behavioral worker, weeks 7–9

**Outcome:** package actions run only in controlled workers and produce raw, replayable observations.

| # | Proposed commit message | Deliverable and acceptance evidence | Impact |
|---:|---|---|---|
| 13 | `create isolated worker execution environment` | Pinned image, fresh filesystem, resource limits, no host credentials or socket mounts; isolation tests. | Establishes the execution boundary. |
| 14 | `capture process file and network events` | Process/file/connection telemetry, decoy setup, local sinkhole, event normalization; fixture traces. | Turns behavior into inspectable evidence. |
| 15 | `run npm install and import scenarios` | Prefetched dependencies, lifecycle and load scenarios, timeouts, deterministic replay manifest. | Observes npm behaviors beyond static patterns. |
| 16 | `run pypi build and import scenarios` | Wheel/source-build and import/CLI scenarios, timeout and failure handling, replay tests. | Observes PyPI behaviors with the same evidence model. |

**Gate:** a harmless fixture that reads a decoy and contacts the isolated sink produces the expected trace; a network attempt cannot reach the public internet. Worker failures produce `partial`, never `benign`.

### Phase 5 — Multi-agent harness, weeks 10–11

**Outcome:** four distinct agents collaborate through evidence IDs under fixed budgets.

| # | Proposed commit message | Deliverable and acceptance evidence | Impact |
|---:|---|---|---|
| 17 | `add typed read only agent tools` | Tool schemas for facts, spans, history, and traces; argument validation and bounded outputs. | Keeps model access narrow and auditable. |
| 18 | `run independent diff and provenance agents` | Concurrent specialist loops, evidence-cited posts, usage logging, mocked-model tests. | Creates independent hypotheses. |
| 19 | `let experiment agent request scenarios` | Bounded experiment planning, dedupe, worker dispatch, observation feedback. | Makes analysis drive new evidence. |
| 20 | `add skeptic challenges and orchestration` | Counterargument protocol, one follow-up test, scheduler and stop conditions; scripted integration run. | Tests claims instead of accumulating consensus. |

**Gate:** the same fixture can be investigated end to end with a fake LLM, and every final claim cites existing evidence IDs.

### Phase 6 — Verdicts and reporting, weeks 12–13

**Outcome:** an analyst can understand and replay a result without reading agent transcripts in full.

| # | Proposed commit message | Deliverable and acceptance evidence | Impact |
|---:|---|---|---|
| 21 | `apply deterministic finding status rules` | Observed/suspicious/inconclusive logic, contradiction handling, verdict tests. | Prevents model prose from becoming false evidence. |
| 22 | `package replayable investigation manifests` | Exact artifact/image/scenario digests, replay command, equality checks on test fixtures. | Enables independent confirmation. |
| 23 | `render evidence linked json reports` | Versioned JSON schema, finding-to-fact/event links, validation tests. | Supports automation and external review. |
| 24 | `render analyst html and cli summaries` | Self-contained HTML timeline and concise terminal result; usability review on fixtures. | Makes the findings practical to triage. |

**Gate:** a second machine with the pinned inputs can replay the showcased fixture and reach the same observed-event conclusion.

### Phase 7 — Benchmark and ablations, weeks 14–16

**Outcome:** the project has a defensible result, including failures and cost.

| # | Proposed commit message | Deliverable and acceptance evidence | Impact |
|---:|---|---|---|
| 25 | `curate reproducible malicious package cases` | Positive-case manifest with hashes, label provenance, exclusions, and pilot checks. | Defines a trustworthy numerator and denominator. |
| 26 | `curate matched benign release controls` | Benign-case selection by ecosystem/time/hook prevalence, manual spot checks. | Makes false-positive measurement credible. |
| 27 | `implement matched budget evaluation baselines` | Static-only and single-agent runners, budget accounting, common evaluation API. | Tests whether four agents add value. |
| 28 | `publish locked benchmark and error analysis` | Frozen run config, confusion matrices, confidence intervals, traces, and failure taxonomy. | Converts the project into a reviewable result. |

**Gate:** final numbers are reproducible from the published manifest and scorer; any benchmark exclusions are visible.

### Phase 8 — Hardening and release, weeks 17–18

**Outcome:** a complete research-quality release that others can install, run, and critique.

| # | Proposed commit message | Deliverable and acceptance evidence | Impact |
|---:|---|---|---|
| 29 | `harden retries caching and partial runs` | Resume/retry behavior, failed-network tests, artifact-cache validation. | Handles real registry and worker failures. |
| 30 | `audit sandbox boundaries and input handling` | Threat-model review, resource and egress tests, archive and prompt-injection cases. | Reduces risk from hostile packages and metadata. |
| 31 | `write setup tutorials and case studies` | Reproducible local demo, architecture guide, limitations, worked benign and malicious cases. | Makes the system understandable to reviewers. |
| 32 | `prepare reproducible initial public release` | Versioned CLI, frozen artifacts/config, release notes, final CI and benchmark check. | Provides a coherent deliverable rather than a collection of scripts. |

**Gate:** clean-machine setup, fixture replay, benchmark scoring, and documentation pass a final review. Publishing, tagging, or pushing remains a separate action requiring the user's explicit instruction.

## 10. Risks, limits, and decisions to revisit

| Risk or uncertainty | Consequence | Planned response |
|---|---|---|
| A malicious release was withdrawn or its tarball changed | Cases become irreproducible or mislabeled. | Pin hashes, preserve available local artifacts, record unavailable cases and exclusions. |
| Malware executes only under special conditions | Dynamic run misses it. | Multiple bounded scenarios, static evidence, explicit `inconclusive` status, coverage notes. |
| Legitimate installers access network or home files | False positives. | Compare prior releases, use context and skeptic, evaluate at fixed false-positive rate. |
| Sandbox telemetry misses events or worker isolation fails | Weak evidence or host risk. | Isolation tests, raw event retention, no real secrets, dedicated worker VM, explicit partial reports. |
| Agent-generated text contains unsupported claims | Misleading reports. | Require evidence IDs, deterministic checks, contradiction records, structured output. |
| Known malicious package names leak labels to the model | Inflated benchmark score. | Artifact-only prompts, no web lookup during evaluation, temporal/family split, publish prompt logs. |
| Four agents cost more than one without improving results | Project loses its main rationale. | Equal-budget ablation, per-agent usage accounting, simplify if gain is absent. |
| PyPI source builds need complex dependencies | Large inconclusive rate. | Support wheels and source builds separately, record setup failures, stratify evaluation. |

The two highest-risk engineering gates are **safe, faithful package execution** and **a fair benchmark**. If either is weak, agent orchestration and polished reports will not rescue the result. These gates should receive the earliest full integration tests and the most explicit documentation.

### Verification layers throughout development

1. **Unit tests:** archive member rejection, version ordering, digest checks, AST span extraction, claim/evidence validation, status transitions, and budget accounting.
2. **Integration tests:** pinned local npm and PyPI fixtures exercise install, import, failure, timeout, resume, and report replay without depending on a live registry.
3. **Containment tests:** worker fixture attempts to read host-only files, reach a public endpoint, exceed resource limits, or modify evidence; each attempt must fail or be recorded exactly as designed.
4. **Golden evidence tests:** controlled fixtures yield expected process and network event chains, while benign fixtures demonstrate that common install activity is not automatically high risk.
5. **Evaluation tests:** scoring code is tested against hand-written confusion matrices, missing runs, duplicate packages, and threshold ties before it handles real benchmark results.
6. **Review of real cases:** sample both correct and incorrect verdicts from each ecosystem; record whether the failure came from acquisition, static extraction, sandbox coverage, agent reasoning, or adjudication.

## 11. Immediate next work after this document

1. Confirm the repository's Python version and packaging toolchain, then implement phase 1 without changing the agreed scope.
2. Assemble a tiny local fixture set: benign npm/PyPI releases, an npm install hook that touches only a documented file, and a controlled fixture that sends a decoy value to the isolated sink. These are test artifacts, not packages to publish.
3. Prototype the worker boundary before building polished agent prompts; its event format determines the evidence schema.
4. Review the pilot dataset acquisition rate and adjust the final sample-size plan only with documented reasons.

## 12. Reference material used to shape the plan

- [OpenSSF Package Analysis: behavior collection and release changes](https://openssf.org/blog/2022/04/28/introducing-package-analysis-scanning-open-source-packages-for-malicious-behavior/)
- [OpenSSF Malicious Packages: public report source](https://openssf.org/projects/malicious-packages/)
- [npm lifecycle script behavior](https://docs.npmjs.com/using-npm/scripts.html/)
- [PyPI JSON API and release files](https://docs.pypi.org/api/json/)
- [Python tarfile extraction guidance](https://docs.python.org/3/library/tarfile.html)
- [Docker rootless mode](https://docs.docker.com/engine/security/rootless/)
- [Docker resource constraints](https://docs.docker.com/engine/containers/resource_constraints)
- [Docker isolated network mode](https://docs.docker.com/engine/network/drivers/none/)

These references explain available interfaces and known constraints. They do not constitute evidence that Weevil works; the repository's own tests, artifacts, and benchmark results must establish that.
