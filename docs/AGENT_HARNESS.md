# Multi-agent harness

The harness operates on an acquired and statically analyzed run. It starts with two
concurrent specialists: `diff` examines release changes and `provenance` examines
provenance signals. Both receive bounded `facts` and `history` views. Their claims
are appended as posts only when every cited ID exists in the run.

The `experiment_plan` role may request at most two new, distinct named scenarios.
Requests select from `npm_install`, `npm_import`, `pypi_build`,
`pypi_build_import`, `pypi_import`, and `pypi_cli`; no model-supplied shell command
is accepted. The dispatcher invokes the existing offline Docker worker, records
experiments and events, then returns a bounded trace view to the `experiment` role.
A prior scenario name is not run again.

The `skeptic` receives the posts and must point a counterargument at an existing
post. It may request one additional named scenario that has not been run. The
resulting observation is sent to `skeptic_followup`. The scheduler stops after this
pass, when the configured time or token budget is exhausted, or when no static
evidence or specialist claim exists. It records `partial` for incomplete runs and
`challenged` when a counterargument is recorded.

`AgentModel.respond` is an asynchronous structured response interface.
`ModelReply` carries claims, tool requests, experiment requests, and token and cost
measurements. `model_http.OpenAIChatModel` is the live OpenAI-compatible adapter; the
integration tests and the benchmark use a scripted model. The `HarnessResult`
contains post and experiment IDs. Deterministic finding status and analyst reporting
are implemented separately, so the harness never promotes model prose directly to a
verdict.

Evidence tools are read-only and scoped to the investigation. Facts, release
history, source spans, and trace events have validated arguments and capped page
sizes; source spans are read from digest-verified artifacts using the archive
extraction policy. Model text is treated as a claim, never as an observed event.

For the deterministic status rules and report format, see
[ARCHITECTURE.md](ARCHITECTURE.md). For the execution boundary, see
[SECURITY.md](SECURITY.md).
