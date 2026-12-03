# Synthetic benchmark v1

This is a **four-case pipeline smoke test**, run against Docker workers with
locally generated, SHA-256-pinned packages. Two authored packages read a
synthetic credential and POST it to the worker's loopback sink. Two authored
controls have a matching npm postinstall or PyPI import path without sending
the credential. Labels come from the authored fixture source and are checked
against observed sink events before scoring.

Run from a checkout with both worker images built:

```sh
docker build -t weevil-worker:local worker
docker build -f worker/Dockerfile.python -t weevil-python-worker:local worker
python -m weevil benchmark --output-dir .weevil/benchmark
```

The measured [result manifest](results.json) records artifact hashes, local
image IDs, replay bundle hashes, case predictions, budgets, and counts. The
positive and benign manifests pin the expected fixture hashes. The benchmark
runner verifies those hashes and runs one package scenario per case, then
clones the same collected evidence into separate mode runs. Each agent mode
has the same 25,000-token ceiling and 300-second wall-clock ceiling. The
scripted model sees evidence, not case IDs or labels.

| Mode | TP | FP | TN | FN | Precision | Recall | Mean estimated tokens/case |
|---|---:|---:|---:|---:|---:|---:|---:|
| Static network-call lead | 2 | 1 | 1 | 0 | 0.667 | 1.000 | 0 |
| Scripted single agent | 2 | 0 | 2 | 0 | 1.000 | 1.000 | 1,244 |
| Scripted multi-agent | 2 | 0 | 2 | 0 | 1.000 | 1.000 | 3,935 |

The static false positive is `pypi-benign-import`: its source defines a
networking helper that is never called on import. Dynamic observation removes
that false positive in the scripted modes. The multi-agent mode showed **no
gain over one agent** on this fixture set while consuming about 3.16 times
as many estimated tokens.

There are only two positive and two negative cases. A 95% Wilson interval for
2/2 recall spans roughly 0.342–1.000; for 0/2 false positives it spans
0.000–0.658. These numbers cannot establish real-world detection accuracy or
multi-agent benefit. The scripted model is a deterministic evidence-selection
check, not a live LLM evaluation; its token counts are character-based
estimates, not billable provider tokens. Real malicious releases, matched
registry controls, repeated live-model runs, and independent labels remain
necessary for an external performance claim.
