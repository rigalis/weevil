import os
from pathlib import Path

import pytest

from weevil.trace import run_traced
from weevil.worker import DockerWorker, WorkerLimits, docker_command, resolve_image_id


def test_worker_policy_is_fixed_and_read_only(tmp_path: Path) -> None:
    image = "sha256:" + "a" * 64
    command = docker_command(image, tmp_path, "weevil-" + "b" * 32,
                             ("node", "-e", "console.log(1)"), WorkerLimits())
    assert "--network=none" in command
    assert "--read-only" in command
    assert "--cap-drop=ALL" in command
    assert "--security-opt=no-new-privileges=true" in command
    assert "--security-opt=seccomp=builtin" in command
    assert "--pids-limit" in command
    assert "--memory" in command
    assert "--cpus" in command
    assert any("dst=/input,readonly" in part for part in command)
    assert not any("docker.sock" in part for part in command)
    assert command[-3:] == ["node", "-e", "console.log(1)"]


def test_rejects_unpinned_image(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="immutable"):
        docker_command("node:latest", tmp_path, "weevil-" + "b" * 32,
                       ("node",), WorkerLimits())


def test_worker_rejects_linked_overlap_and_oversized_mounts(tmp_path: Path) -> None:
    image = "sha256:" + "a" * 64
    source = tmp_path / "input"
    source.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(source, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        docker_command(image, linked, "weevil-" + "b" * 32,
                       ("node",), WorkerLimits())
    with pytest.raises(ValueError, match="disjoint"):
        docker_command(image, source, "weevil-" + "b" * 32,
                       ("node",), WorkerLimits(), trace_output=source,
                       decoy_token="c" * 32)
    public_output = tmp_path / "public-output"
    public_output.mkdir(mode=0o755)
    public_output.chmod(0o755)
    with pytest.raises(ValueError, match="private"):
        docker_command(image, source, "weevil-" + "b" * 32,
                       ("node",), WorkerLimits(), trace_output=public_output,
                       decoy_token="c" * 32)
    large = source / "large"
    with large.open("wb") as stream:
        stream.truncate(100_000_001)
    with pytest.raises(ValueError, match="byte limit"):
        docker_command(image, source, "weevil-" + "b" * 32,
                       ("node",), WorkerLimits())


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires a locally built worker image and Docker daemon")
def test_real_worker_has_no_network_or_host_mounts(tmp_path: Path) -> None:
    image = resolve_image_id("weevil-worker:local")
    script = """
const fs = require('fs');
const net = require('net');
const facts = {
  input: fs.readFileSync('/input/probe.txt', 'utf8'),
  socket: fs.existsSync('/var/run/docker.sock'),
  hostHome: fs.existsSync('/home/rigalis/.aws'),
  secret: Boolean(process.env.AWS_ACCESS_KEY_ID),
};
try { fs.writeFileSync('/input/nope', 'x'); facts.readOnly = false; }
catch { facts.readOnly = true; }
const socket = net.connect(9, '1.1.1.1');
socket.on('error', () => { facts.networkBlocked = true; console.log(JSON.stringify(facts)); });
setTimeout(() => { if (!facts.networkBlocked) process.exit(8); }, 1500);
"""
    (tmp_path / "probe.txt").write_text("fixture")
    worker = DockerWorker(image, WorkerLimits(timeout_seconds=10))
    result = worker.run(tmp_path, ("node", "-e", script))
    assert result.exit_code == 0, result.stderr
    import json
    facts = json.loads(result.stdout.strip())
    assert facts == {
        "input": "fixture", "socket": False, "hostHome": False,
        "secret": False, "readOnly": True, "networkBlocked": True,
    }


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires a locally built worker image and Docker daemon")
def test_real_worker_timeout_stops_container(tmp_path: Path) -> None:
    worker = DockerWorker(resolve_image_id("weevil-worker:local"),
                          WorkerLimits(timeout_seconds=1))
    result = worker.run(tmp_path, ("node", "-e", "setTimeout(() => {}, 10000)"))
    assert result.timed_out is True
    assert result.exit_code is None


@pytest.mark.skipif(os.environ.get("WEEVIL_DOCKER_TEST") != "1",
                    reason="requires local npm worker image and Docker daemon")
def test_traced_package_cannot_read_or_write_tracer_output(tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    input_dir.mkdir(mode=0o755)
    input_dir.chmod(0o755)
    script = """
const fs = require('fs');
let readBlocked = false;
let writeBlocked = false;
try { fs.readFileSync('/output/trace.log'); } catch { readBlocked = true; }
try { fs.writeFileSync('/output/evil', 'x'); } catch { writeBlocked = true; }
console.log(JSON.stringify({readBlocked, writeBlocked,
  hostSecretVisible: fs.existsSync('/home/rigalis/.aws')}));
"""
    worker = DockerWorker(resolve_image_id("weevil-worker:local"),
                          WorkerLimits(timeout_seconds=15))
    traced = run_traced(worker, input_dir, tmp_path / "output",
                        ("node", "-e", script), "experiment-audit")
    import json
    result = json.loads(traced.worker.stdout.strip())
    assert result == {"readBlocked": True, "writeBlocked": True,
                      "hostSecretVisible": False}
    assert not (tmp_path / "output" / "evil").exists()
