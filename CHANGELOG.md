# Changelog

All notable changes are recorded here. The project follows semantic versioning for
its command-line and report schema.

## 0.1.0 - 2026-12-04

Initial public release: an evidence-backed, multi-agent forensics harness for npm
and PyPI releases.

### Added

- Bounded acquisition for exact npm and PyPI releases, with registry integrity
  checks, content-addressed storage, offline local archives, and historical
  baselines.
- Safe archive extraction that rejects traversal, links, duplicates, and excess
  expanded size.
- Static release comparison, npm lifecycle tracing, Python build/import tracing,
  and syntax-backed facts with source spans.
- Isolated Docker workers for offline npm install/import and PyPI build/import/CLI
  scenarios, with raw syscall traces, bounded output, synthetic decoy credentials,
  and a loopback sink.
- A typed, read-only evidence tool surface; independent diff and provenance
  specialists; a bounded experiment role; and a skeptic follow-up.
- A live OpenAI-compatible Chat Completions adapter with token and cost accounting.
- Deterministic finding statuses, evidence-linked JSON and HTML reports, terminal
  summaries, and replay manifests that pin artifact, image, command, and trace
  digests.
- A locked four-case synthetic benchmark that scores static, single-agent, and
  multi-agent modes under equal budgets and reports explicit limitations.
- Retry, resume, and partial-run handling for interrupted investigations.
- An execution and evidence boundary audit in `docs/SECURITY.md`.
- Setup tutorial, architecture guide, and worked case studies in `docs/`.

### Known limitations

- The benchmark has four authored cases. It is a pipeline check, not a real-world
  detection claim.
- The default benchmark model is deterministic and scripted; live-model accuracy and
  cost are not validated by the default suite.
- Only npm and PyPI are supported.
- Trace coverage is limited to executed scenarios. An empty trace is not proof of
  safety.
- Docker is a process-isolation boundary controlled by a privileged daemon, not a
  defense against kernel or daemon vulnerabilities.
- Replay digests detect changed inputs but are not signed attestations.

See [docs/RELEASE.md](docs/RELEASE.md) for the reproducible release checklist.
