# Evaluation guide

Weevil separates observed behavior, static suspicion, agent inference, and unknowns.
This guide describes how to measure the system without overstating what the numbers
mean. It is guidance for researchers and reviewers, not a claim of achieved accuracy.

## Current benchmark

The repository ships a locked four-case synthetic benchmark. Two authored packages
read a synthetic credential and POST it to the worker's loopback sink. Two authored
controls have a matching npm postinstall or PyPI import path without sending the
credential. Labels come from the authored fixture source and are checked against
observed sink events before scoring.

- Results and error analysis: [bench/RESULTS.md](../bench/RESULTS.md)
- Worked cases: [CASE_STUDIES.md](CASE_STUDIES.md)
- Reproduce it: [TUTORIAL.md](TUTORIAL.md)

The benchmark scores three modes on cloned evidence under equal token and time
ceilings: a static network-call rule, a scripted single agent, and the scripted
multi-agent harness. It is a pipeline check. Four cases cannot establish real-world
detection accuracy or a multi-agent benefit.

## External evaluation

A larger evaluation should use frozen artifacts and predeclared rules.

### Dataset and splits

1. Take candidate positive labels from public reports such as
   [OpenSSF malicious packages](https://openssf.org/projects/malicious-packages/).
   Verify that the exact artifact is obtainable and that the report identifies the
   tested release.
2. Build matched benign controls from the same ecosystem and time window, including
   packages with legitimate install hooks. Matching only against trivial packages
   makes false positives look artificially low.
3. Keep related packages and campaigns in the same split. Hold out later releases
   or whole attack families for the final comparison.
4. Freeze the test manifest, package hashes, model version, prompts, worker image,
   budget, and exclusions before running the comparison.
5. Do not give the model public verdict text or search results that reveal a label.

Report the actual eligible denominators and every excluded case. A pilot of roughly
50 malicious and 200 matched benign releases is enough to validate acquisition and
scoring. A final set near 200 malicious and 1,000 matched benign releases gives
finer resolution near a 1% false-positive rate, subject to artifact availability and
the exclusion policy.

### Baselines

Run every system on the same frozen artifacts and within stated resource budgets:

1. Static rules built from Weevil's deterministic facts.
2. One model agent with the same tools and total token budget as the multi-agent
   harness.
3. An existing package scanner where it supports the ecosystem and artifacts being
   tested. Document setup and limitations instead of forcing an unfair comparison.

### Measures

| Measure | Definition | Why it matters |
|---|---|---|
| Recall at <=1% false-positive rate | Malicious releases flagged / eligible malicious releases at a threshold producing <=10 false positives among 1,000 benign releases | Main detection-quality result. |
| Precision | True positives / all positive verdicts at the frozen threshold | Analyst workload, with test-set prevalence stated. |
| Reproducible trace rate | Flagged malicious releases with replayable raw behavioral evidence / flagged malicious releases | Strength of evidence, not just a plausible story. |
| Median investigation time | Wall-clock from queued to report, excluding dataset preparation | Practical responsiveness. |
| Cost per release and per true positive | Model and worker costs divided by investigated releases and true positives | Whether the design is affordable. |
| Ablation gain | Multi-agent result minus single-agent result under matched budget | Whether the multi-agent structure itself helps. |
| Inconclusive rate | Runs lacking enough evidence / all eligible runs | Prevents failures from being counted as benign. |

### Reporting

Publish the full confusion matrix, Wilson 95% confidence intervals for proportions,
paired uncertainty for baseline differences, per-ecosystem results, and a failure
taxonomy. Pre-register which verdicts count as positive. Do not present a detected
package as a novel discovery until it is separately verified.

An investigation-level high-risk verdict requires explicit rules over findings, such
as a decoy-credential read followed by an outbound request containing that value.
An unusual release cadence alone must never trigger it. Reports should display the
alternative explanation and the evidence that did or did not rule it out.

## Interpretation guardrails

- A clean trace is evidence only for the scenarios actually run.
- Missing dependencies and failed setup produce `inconclusive`, not `benign`.
- Static facts are leads, not verdicts.
- Model prose never overrides a deterministic check.
- The default scripted model is deterministic; its token counts are character-based
  estimates, not provider billing tokens.

## Risks and limits

| Risk or uncertainty | Consequence | Mitigation |
|---|---|---|
| A malicious release was withdrawn or its tarball changed | Cases become irreproducible or mislabeled. | Pin hashes, preserve available local artifacts, record unavailable cases and exclusions. |
| Malware executes only under special conditions | A dynamic run misses it. | Multiple bounded scenarios, static evidence, explicit `inconclusive` status, coverage notes. |
| Legitimate installers access network or home files | False positives. | Compare prior releases, use context and the skeptic, evaluate at a fixed false-positive rate. |
| Sandbox telemetry misses events or isolation fails | Weak evidence or host risk. | Isolation tests, raw event retention, no real secrets, dedicated worker VM, explicit partial reports. |
| Model-generated text contains unsupported claims | Misleading reports. | Require evidence IDs, deterministic checks, contradiction records, structured output. |
| Known malicious package names leak labels to the model | Inflated benchmark score. | Artifact-only prompts, no web lookup during evaluation, temporal/family split, publish prompt logs. |
| Multiple agents cost more than one without improving results | The design loses its rationale. | Equal-budget ablation, per-agent usage accounting, simplify if the gain is absent. |
| PyPI source builds need complex dependencies | Large inconclusive rate. | Support wheels and source builds separately, record setup failures, stratify evaluation. |

The two highest-risk engineering areas are safe, faithful package execution and a
fair benchmark. If either is weak, orchestration and polished reports will not
rescue the result.

## Verification layers

1. **Unit tests:** archive member rejection, version ordering, digest checks, AST
   span extraction, claim/evidence validation, status transitions, and budget
   accounting.
2. **Integration tests:** pinned local npm and PyPI fixtures exercise install,
   import, failure, timeout, resume, and report replay without a live registry.
3. **Containment tests:** worker fixtures attempt to read host-only files, reach a
   public endpoint, exceed resource limits, or modify evidence.
4. **Golden evidence tests:** controlled fixtures yield expected process and network
   event chains, while benign fixtures show that common install activity is not
   automatically high risk.
5. **Evaluation tests:** scoring is tested against hand-written confusion matrices,
   missing runs, duplicate packages, and threshold ties.
6. **Case review:** sample correct and incorrect verdicts from each ecosystem and
   record whether a failure came from acquisition, static extraction, sandbox
   coverage, model reasoning, or adjudication.

## References

- [OpenSSF Package Analysis](https://openssf.org/blog/2022/04/28/introducing-package-analysis-scanning-open-source-packages-for-malicious-behavior/)
- [OpenSSF malicious packages](https://openssf.org/projects/malicious-packages/)
- [npm lifecycle scripts](https://docs.npmjs.com/using-npm/scripts.html/)
- [PyPI JSON API](https://docs.pypi.org/api/json/)
- [Python tarfile extraction guidance](https://docs.python.org/3/library/tarfile.html)
- [Docker rootless mode](https://docs.docker.com/engine/security/rootless/)
- [Docker resource constraints](https://docs.docker.com/engine/containers/resource_constraints)
- [Docker isolated network mode](https://docs.docker.com/engine/network/drivers/none/)

These references explain interfaces and constraints. They are not evidence that
Weevil works; the repository's tests, artifacts, and benchmark results must establish
that.
