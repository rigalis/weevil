"""Capture raw syscall traces and loopback sink observations from the worker."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from .models import Event
from .worker import DockerWorker, WorkerResult, WorkerUnavailable

_LINE = re.compile(
    r"^(?:(?:\[pid\s+)?(?P<pid>\d+)\]?\s+)?"
    r"(?P<timestamp>\d+\.\d+)\s+(?P<call>[a-zA-Z0-9_]+)\((?P<args>.*)\)\s+=",
)
_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
_MAX_TRACE_BYTES = 32_000_000


@dataclass(frozen=True, slots=True)
class TracedResult:
    worker: WorkerResult
    events: tuple[Event, ...]
    sink_requests: tuple[dict[str, object], ...]
    trace_sha256: str
    trace_path: Path
    sink_path: Path
    decoy_sha256: str


def normalize_strace(raw: str, experiment_id: str) -> tuple[Event, ...]:
    """Retain a small event vocabulary, with each event linked to its raw line digest."""
    events: list[Event] = []
    for ordinal, line in enumerate(raw.splitlines()):
        match = _LINE.match(line)
        if match is None:
            continue
        call = match.group("call")
        args = match.group("args")
        quoted = _QUOTED.search(args)
        if call in ("execve", "execveat"):
            operation = "process_exec"
            target = quoted.group(1) if quoted else args[:256]
        elif call in ("open", "openat", "openat2"):
            operation = "file_write" if any(flag in args for flag in (
                "O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC",
            )) else "file_open"
            target = quoted.group(1) if quoted else args[:256]
        elif call in ("unlink", "unlinkat", "rename", "renameat", "renameat2"):
            operation = "file_change"
            target = quoted.group(1) if quoted else args[:256]
        elif call == "connect":
            operation = "network_connect"
            target = args[:256]
        else:
            continue
        identity = f"{experiment_id}:{ordinal}:{line}"
        events.append(Event(
            "event-" + hashlib.sha256(identity.encode()).hexdigest(), experiment_id,
            float(match.group("timestamp")), int(match.group("pid") or 0),
            operation, target, hashlib.sha256(line.encode()).hexdigest(),
        ))
    return tuple(events)


def run_traced(
    worker: DockerWorker, input_dir: Path, output_dir: Path,
    command: tuple[str, ...], experiment_id: str,
) -> TracedResult:
    """Run with root-owned tracer output and a synthetic credential decoy."""
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    trace_path = output_dir / "trace.log"
    sink_path = output_dir / "sink.jsonl"
    trace_path.touch(mode=0o644)
    sink_path.touch(mode=0o644)
    token = secrets.token_hex(16)
    result = worker.run(input_dir, command, trace_output=output_dir, decoy_token=token)
    if (result.stderr.startswith("docker:")
            or result.stderr.startswith("Error response from daemon:")):
        raise WorkerUnavailable(result.stderr[:500])
    if trace_path.stat().st_size > _MAX_TRACE_BYTES:
        raise WorkerUnavailable("worker trace exceeded capture limit")
    raw = trace_path.read_bytes()
    if not raw and not result.timed_out:
        raise WorkerUnavailable("worker produced no syscall trace")
    sink_requests: list[dict[str, object]] = []
    for line in sink_path.read_text(encoding="utf-8").splitlines():
        value = json.loads(line)
        if isinstance(value, dict):
            sink_requests.append(value)
    sink_events: list[Event] = []
    for ordinal, request in enumerate(sink_requests):
        path = str(request.get("path", "/")).split("?", 1)[0][:256]
        body = str(request.get("body", ""))
        payload_sha256 = hashlib.sha256(body.encode()).hexdigest()
        secret_seen = token in body or token in str(request.get("path", ""))
        observed = request.get("at", 0)
        if not isinstance(observed, (int, float)):
            observed = 0
        identity = f"{experiment_id}:sink:{ordinal}:{path}:{payload_sha256}"
        sink_events.append(Event(
            "event-" + hashlib.sha256(identity.encode()).hexdigest(),
            experiment_id, float(observed), 0,
            "decoy_exfiltration" if secret_seen else "sink_request",
            path, payload_sha256,
        ))
    return TracedResult(
        result, normalize_strace(raw.decode("utf-8", "replace"), experiment_id)
        + tuple(sink_events),
        tuple(sink_requests), hashlib.sha256(raw).hexdigest(), trace_path, sink_path,
        hashlib.sha256(token.encode()).hexdigest(),
    )
