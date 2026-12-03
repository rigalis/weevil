"""A Docker-only execution boundary for untrusted package scenarios."""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import IO

_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_OUTPUT_LIMIT = 4_000_000


class WorkerUnavailable(RuntimeError):
    """The isolated worker could not be started or its policy could not be met."""


@dataclass(frozen=True, slots=True)
class WorkerLimits:
    timeout_seconds: int = 90
    memory_mb: int = 512
    cpus: float = 1.0
    pids: int = 64

    def __post_init__(self) -> None:
        if self.timeout_seconds < 1 or self.memory_mb < 64 or self.cpus <= 0 or self.pids < 1:
            raise ValueError("invalid worker resource limits")


@dataclass(frozen=True, slots=True)
class WorkerResult:
    image_id: str
    command: tuple[str, ...]
    exit_code: int | None
    timed_out: bool
    stdout: str
    stderr: str
    output_truncated: bool
    duration_seconds: float


def resolve_image_id(reference: str) -> str:
    """Resolve a local image tag once so executions use immutable image bytes."""
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", reference],
        capture_output=True, text=True, check=False, timeout=15,
    )
    image_id = result.stdout.strip()
    if result.returncode != 0 or _IMAGE_ID.fullmatch(image_id) is None:
        raise WorkerUnavailable("worker image is unavailable; build worker/Dockerfile first")
    return image_id


def docker_command(
    image_id: str, input_dir: Path, name: str, command: tuple[str, ...],
    limits: WorkerLimits, *, trace_output: Path | None = None, decoy_token: str | None = None,
) -> list[str]:
    """Construct a fixed containment policy; input is the only host mount."""
    if _IMAGE_ID.fullmatch(image_id) is None:
        raise ValueError("worker image must be an immutable sha256 image ID")
    if not re.fullmatch(r"weevil-[0-9a-f]{32}", name):
        raise ValueError("invalid worker name")
    if input_dir.is_symlink():
        raise ValueError("worker input directory must not be a symlink")
    source = input_dir.resolve(strict=True)
    if not source.is_dir() or "," in str(source):
        raise ValueError("worker input must be a directory with no comma in its path")
    members = list(source.iterdir())
    if len(members) > 256 or any(not item.is_file() or item.is_symlink() for item in members):
        raise ValueError("worker input must contain only bounded regular files")
    sizes = [item.stat().st_size for item in members]
    if any(size > 100_000_000 for size in sizes) or sum(sizes) > 512_000_000:
        raise ValueError("worker input exceeds byte limit")
    if not command or any(not item or "\x00" in item for item in command):
        raise ValueError("worker command must be nonempty")
    uid = os.getuid() or 65534
    gid = os.getgid() or 65534
    traced = trace_output is not None
    work_uid = 65534 if traced else uid
    work_gid = 65534 if traced else gid
    if traced and (decoy_token is None or not re.fullmatch(r"[0-9a-f]{32}", decoy_token)):
        raise ValueError("traced worker requires a random hexadecimal decoy token")
    output_mount: list[str] = []
    if traced:
        assert trace_output is not None
        if trace_output.is_symlink():
            raise ValueError("trace output directory must not be a symlink")
        output = trace_output.resolve(strict=True)
        if not output.is_dir() or "," in str(output):
            raise ValueError("trace output must be a directory with no comma in its path")
        if output == source or output in source.parents or source in output.parents:
            raise ValueError("worker input and trace output must be disjoint")
        if output.stat().st_mode & 0o077:
            raise ValueError("trace output must be private")
        output_mount = ["--mount", f"type=bind,src={output},dst=/output"]
    args = [
        "docker", "run", "--rm", "--pull=never", "--name", name,
        "--network=none", "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges=true", "--security-opt=seccomp=builtin",
        "--pids-limit", str(limits.pids), "--memory", f"{limits.memory_mb}m",
        "--memory-swap", f"{limits.memory_mb}m", "--cpus", str(limits.cpus),
        "--user", "0:0" if traced else f"{uid}:{gid}", "--workdir", "/work",
        "--tmpfs", f"/tmp:rw,nosuid,nodev,size=64m,uid={work_uid},gid={work_gid}",
        "--tmpfs", f"/work:rw,nosuid,nodev,size=128m,uid={work_uid},gid={work_gid}",
        "--mount", f"type=bind,src={source},dst=/input,readonly",
        "--env", "HOME=/work", "--env", "TMPDIR=/tmp",
    ]
    if traced:
        args.extend(["--cap-add=SYS_PTRACE", "--cap-add=DAC_OVERRIDE",
                     "--cap-add=SETUID", "--cap-add=SETGID",
                     "--env", f"WEEVIL_DECOY_TOKEN={decoy_token}", *output_mount])
    args.extend([image_id])
    if traced:
        args.append("/usr/local/bin/weevil-trace-entry")
    args.extend(command)
    return args


def _drain(stream: IO[bytes], buffer: bytearray, seen: list[int]) -> None:
    while chunk := stream.read(65536):
        seen[0] += len(chunk)
        if len(buffer) < _OUTPUT_LIMIT:
            buffer.extend(chunk[:_OUTPUT_LIMIT - len(buffer)])


class DockerWorker:
    """Runs one command in a fresh container with bounded captured output."""

    def __init__(self, image_id: str, limits: WorkerLimits | None = None) -> None:
        if _IMAGE_ID.fullmatch(image_id) is None:
            raise ValueError("worker image must be an immutable sha256 image ID")
        self.image_id = image_id
        self.limits = limits or WorkerLimits()

    def run(self, input_dir: Path, command: tuple[str, ...], *,
            trace_output: Path | None = None, decoy_token: str | None = None) -> WorkerResult:
        name = "weevil-" + uuid.uuid4().hex
        argv = docker_command(self.image_id, input_dir, name, command, self.limits,
                              trace_output=trace_output, decoy_token=decoy_token)
        started = time.monotonic()
        try:
            process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            raise WorkerUnavailable(f"cannot start Docker: {exc}") from exc
        assert process.stdout is not None and process.stderr is not None
        stdout = bytearray()
        stderr = bytearray()
        out_count = [0]
        err_count = [0]
        readers = [
            threading.Thread(target=_drain, args=(process.stdout, stdout, out_count), daemon=True),
            threading.Thread(target=_drain, args=(process.stderr, stderr, err_count), daemon=True),
        ]
        for reader in readers:
            reader.start()
        timed_out = False
        try:
            try:
                process.wait(timeout=self.limits.timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                subprocess.run(["docker", "rm", "-f", name], capture_output=True,
                               check=False, timeout=15)
                process.wait(timeout=15)
        except BaseException:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True,
                           check=False, timeout=15)
            process.kill()
            process.wait(timeout=5)
            raise
        finally:
            for reader in readers:
                reader.join(timeout=5)
            process.stdout.close()
            process.stderr.close()
        return WorkerResult(
            self.image_id, command, None if timed_out else process.returncode, timed_out,
            stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace"),
            out_count[0] > _OUTPUT_LIMIT or err_count[0] > _OUTPUT_LIMIT,
            time.monotonic() - started,
        )
