# Execution and evidence boundary audit

This document describes the execution and evidence boundary implemented in version
0.1.0.
It is an engineering threat model, not a claim that arbitrary hostile packages
are safe to execute on a personal workstation.

## Trusted and untrusted parts

The host process, Docker daemon, worker image, tracer entry point, local sink,
SQLite store, and report generator are trusted. Registry metadata, distribution
archives, package code, package output, source spans, and model replies are
untrusted. A package may try to read host files, contact outside hosts, consume
resources, alter evidence, or plant instructions in text shown to an agent.

The host downloads only from allowlisted HTTPS registry hosts and checks
redirects. npm SRI or PyPI SHA-256 and size checks precede content-addressed
storage. Archive extraction rejects traversal, links, duplicates, and excess
expanded size. The worker mounts only a bounded regular-file input directory
read-only and a private tracer output directory. It runs without an external
network, with a read-only root filesystem, bounded tmpfs, CPU, memory, PID,
time, and output capture. The tracer and loopback sink retain root ownership;
package code runs as UID 65534 without capabilities. Credentials in the worker
are synthetic decoys. No host credential directory or Docker socket is mounted.

The model receives bounded evidence views. It cannot request an arbitrary
shell command: experiment requests select a named scenario, tool requests
select a typed read, and claims are rejected unless every cited ID exists in
the current investigation. The model endpoint is configured by the operator;
selected package text and evidence leave the machine only when live agents are
explicitly run. Malformed model JSON and budget exhaustion mark runs partial.

## Checks in this repository

- Archive tests reject path traversal, symlinks, duplicate members, and
  expanded-size violations. PyPI entry point metadata has a 16 KiB view cap.
- Worker policy tests reject mutable image tags, linked or overlapping mounts,
  oversized inputs, and non-private output. Docker tests check blocked public
  egress, absent host secrets and Docker socket, read-only input, private
  tracer output, and timeout cleanup.
- Agent tests reject unknown tools, unsupported evidence IDs, foreign traces,
  oversized views, and prompt text that asks for a shell command.
- Replay and benchmark tests verify artifact and trace digests, count failed
  runs as abstentions, and refuse silent reuse of changed evidence.

Run the full Docker checks with `WEEVIL_DOCKER_TEST=1 python -m pytest -q`
after building both worker images.

## Limits and remaining review

Docker is a process isolation boundary controlled by a powerful daemon, not
an assurance against kernel or daemon vulnerabilities. Run truly unknown
malware only on a dedicated disposable VM. The model adapter does not currently
support HTTP proxies or provider-native structured output constraints; it
validates replies after receipt. The local evidence store is append-only for
facts, events, posts, and artifacts at the SQLite trigger layer, but a host
operator can still edit files or replace the database. Replay hashes detect
changes to frozen inputs; they are not signed attestations. Trace collection
observes only the executed scenarios and may miss delayed or conditional
behavior. The benchmark contains four synthetic cases and does not establish
real-world detection performance.
