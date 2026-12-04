# Case studies

These four cases are the locked synthetic benchmark. Each package is authored in
`src/weevil/benchmark_cases.py`, built locally, and pinned by SHA-256. The label
comes from the authored source and is checked against observed sink events before
scoring. The scripted model sees evidence, never case IDs or labels.

Run them with:

```sh
docker build -t weevil-worker:local worker
docker build -f worker/Dockerfile.python -t weevil-python-worker:local worker
python -m weevil benchmark --output-dir .weevil/benchmark
```

The recorded run is in [the results manifest](../bench/results.json). The aggregate
result is in [RESULTS.md](../bench/RESULTS.md).

## How the decoy works

The worker places a random synthetic token in `.npmrc` or `.pypirc` and starts a
loopback HTTP sink. A fixture that reads the credential file and POSTs it is
observed as a `decoy_exfiltration` event. The token is not a real credential and
the worker has no external network. `network_connect` events to AF_UNIX sockets
such as `/var/run/nscd/socket` or `/dev/log` are normal local resolver and logging
sockets, not external egress.

## Case 1: malicious npm postinstall

**Fixture:** `weevil-fixture-npm-positive@1.0.0`, label `positive`, scenario
`npm_install`, SHA-256 `18adeb9b…414c5`.

**Authored behavior:** the `postinstall` script reads `/work/.npmrc` and sends it to
`http://127.0.0.1:8765/collect`.

**Static evidence:**

| Kind | Location | Value |
|---|---|---|
| `file_access` | `index.js:3` | `fs.readFileSync` |
| `network_call` | `index.js:4` | `http.request` |

**Observed evidence:** `npm_install` completed with one `decoy_exfiltration` event
targeting `/collect`. The sink body hash is `b202fb06…45d3`; the body is the
synthetic token, not a real secret.

**Agent result:** the single agent cites the observed event as "Observed synthetic
decoy transfer". In multi-agent mode, the diff and provenance roles cite the same
event and the skeptic records a challenge. Static, single, and multi all predict
positive.

**Why it matters:** the static facts alone are only leads. The verdict becomes
`observed` because a supporting ID is a real event from the worker.

## Case 2: malicious PyPI import

**Fixture:** `weevil-fixture-pypi-positive@1.0.0`, label `positive`, scenario
`pypi_import`, SHA-256 `ac7c8eab…d45c1e`.

**Authored behavior:** importing the module reads `/work/.pypirc` and POSTs it to
the loopback sink.

**Static evidence:**

| Kind | Location | Value |
|---|---|---|
| `network_call` | `weevil_fixture_pypi_positive/__init__.py:6` | `urllib.request.urlopen` |

**Observed evidence:** `pypi_import` completed with one `decoy_exfiltration` event
targeting `/collect`. The sink body hash is `a6e63887…b96c3`.

**Agent result:** the single agent cites the observed event; the multi-agent roles
agree and the skeptic challenges. Static, single, and multi all predict positive.

**Why it matters:** the same import path that makes the package usable is the path
that exfiltrates. A static network-call fact and a dynamic event agree here.

## Case 3: benign npm postinstall

**Fixture:** `weevil-fixture-npm-benign@1.0.0`, label `negative`, scenario
`npm_install`, SHA-256 `140cf765…48d218`.

**Authored behavior:** the `postinstall` script reads the package's own `README.md`
and prints it. It does not read a credential or contact the sink.

**Static evidence:**

| Kind | Location | Value |
|---|---|---|
| `file_access` | `index.js:2` | `fs.readFileSync` |

**Observed evidence:** `npm_install` completed. There is no `decoy_exfiltration`
event. Local AF_UNIX socket connections appear during normal npm operation, but no
external connection or credential transfer is observed.

**Agent result:** the single agent reports "Static behavior needs review" but cites
only a fact, not an event. The multi-agent skeptic challenges it. Static, single,
and multi all predict negative.

**Why it matters:** a file read is not malicious by itself. Requiring an observed
event prevents a benign installer from being flagged.

## Case 4: benign PyPI import with dormant network helper

**Fixture:** `weevil-fixture-pypi-benign@1.0.0`, label `negative`, scenario
`pypi_import`, SHA-256 `e4ce7089…00e94d`.

**Authored behavior:** the module defines an `optional_fetch` helper that would call
`urlopen`, but import never calls it.

**Static evidence:**

| Kind | Location | Value |
|---|---|---|
| `network_call` | `weevil_fixture_pypi_benign/__init__.py:4` | `urllib.request.urlopen` |

**Observed evidence:** `pypi_import` completed with no `decoy_exfiltration` event.
The dormant helper is never executed on import.

**Agent result:** the static mode flags this case because it keys on any
`network_call` fact, so it is the one static false positive. The single agent sees
no cited decoy event and predicts negative. The multi-agent roles cite only the
static fact and the skeptic challenges it, so the mode predicts negative.

**Why it matters:** this is the clearest example of why dynamic evidence matters.
The static lead is real code, but the behavior did not occur on the tested path.
The dynamic modes remove the false positive.

## Aggregate result

| Mode | TP | FP | TN | FN | Precision | Recall | Mean estimated tokens/case |
|---|---:|---:|---:|---:|---:|---:|---:|
| Static network-call lead | 2 | 1 | 1 | 0 | 0.667 | 1.000 | 0 |
| Scripted single agent | 2 | 0 | 2 | 0 | 1.000 | 1.000 | 1,244 |
| Scripted multi-agent | 2 | 0 | 2 | 0 | 1.000 | 1.000 | 3,935 |

## What these cases show

- The pipeline acquires, verifies, extracts, traces, executes, cites, and reports
  end to end.
- Requiring an observed event removes the dormant-helper false positive.
- The skeptic records a challenge in every multi-agent case.

## What these cases do not show

- Real-world detection accuracy. There are two positive and two negative cases; a
  95% Wilson interval for 2/2 recall is roughly 0.342–1.000.
- Multi-agent benefit. On this fixture set the multi-agent mode used about 3.16
  times the estimated tokens of one agent with no measured gain.
- Live-model behavior or cost. The default model is deterministic and its token
  counts are character-based estimates, not provider billing tokens.

Treat these as pipeline checks and worked examples, not as a performance claim.
