"""Run the replica and collect (target, replica) response pairs (docs/architecture.md §4.7).

Two modes:

``docker`` (the sandbox)
    The replica container runs on its own ``--internal`` Docker network: no route out,
    so it cannot reach the target, the host or the internet. It is ``--read-only`` with a
    small ``/tmp`` tmpfs, runs as a non-root user with every capability dropped and
    ``no-new-privileges``, and is limited to 256 MB, half a CPU and 128 processes. The
    spec is mounted read-only. Nothing publishes its port. A separate *runner* container
    from the same image joins both the internal network (to reach the replica) and the
    default bridge (to reach the target via ``host.docker.internal``). It runs
    ``mirror.difftest.collect`` and hands the pairs back through a mounted work directory.

``local_unsandboxed`` (development fallback, clearly labelled)
    ``uvicorn`` in a subprocess on 127.0.0.1, collection in-process. No isolation beyond
    the replica's own code. A warning is logged every time this mode is used.

``auto`` picks ``docker`` when the Docker daemon answers, else ``local_unsandboxed``.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx

from mirror.difftest.collect import collect
from mirror.errors import MirrorError
from mirror.jsonutil import dumps, loads
from mirror.logging import get_logger

log = get_logger(__name__)

Mode = Literal["docker", "local_unsandboxed"]
REPO = Path(__file__).resolve().parents[3]
IMAGE = "mirror-replica:dev"
DOCKERFILE = REPO / "docker" / "replica.Dockerfile"
UNSANDBOXED_WARNING = (
    "REPLICA RUNNING UNSANDBOXED (local_unsandboxed): a plain subprocess on 127.0.0.1 with "
    "no network, filesystem or resource isolation. Development fallback only; use "
    "MIRROR_REPLICA_MODE=docker for the sandbox."
)


class SandboxError(MirrorError):
    """The replica or its sandbox could not be started or reached."""


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        done = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def choose_mode(requested: str | None = None) -> Mode:
    mode = requested or os.environ.get("MIRROR_REPLICA_MODE", "auto")
    if mode == "auto":
        return "docker" if docker_available() else "local_unsandboxed"
    if mode not in ("docker", "local_unsandboxed"):
        raise SandboxError(f"unknown replica mode {mode!r}")
    return mode  # type: ignore[return-value]


def collect_pairs(
    spec_path: Path, cases: list[dict[str, Any]], target_url: str, mode: Mode
) -> list[dict[str, Any]]:
    """Start the replica for ``spec_path``, send every case to it and to the target,
    stop the replica, and return the pairs (``mirror.difftest.collect`` format)."""
    if mode == "docker":
        return _collect_docker(spec_path, cases, target_url)
    return _collect_local(spec_path, cases, target_url)


# --------------------------------------------------------------------------- local


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_healthy(url: str, proc: subprocess.Popen[bytes], seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise SandboxError(f"replica exited with status {proc.returncode}")
        try:
            if httpx.get(f"{url}/__mirror/health", timeout=0.5).status_code == 200:
                return
        except httpx.TransportError:
            time.sleep(0.1)
    raise SandboxError("replica did not become healthy")


def _collect_local(
    spec_path: Path, cases: list[dict[str, Any]], target_url: str
) -> list[dict[str, Any]]:
    log.warning(UNSANDBOXED_WARNING)
    port = _free_port()
    env = {
        **os.environ,
        "MIRROR_SPEC_PATH": str(spec_path.resolve()),
        "PYTHONPATH": str(REPO / "backend"),
    }
    cmd = [sys.executable, "-m", "uvicorn", "mirror.replica.app:app"]
    cmd += ["--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"]
    proc = subprocess.Popen(cmd, env=env, cwd=REPO)
    url = f"http://127.0.0.1:{port}"
    try:
        _wait_healthy(url, proc)
        return collect(cases, target_url, url)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# -------------------------------------------------------------------------- docker


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if check and done.returncode != 0:
        raise SandboxError(f"docker {' '.join(args[:2])} failed: {done.stderr.strip()}")
    return done


def build_image() -> None:
    _docker("build", "-q", "-f", str(DOCKERFILE), "-t", IMAGE, str(REPO))


def _host_url(url: str) -> str:
    """A target URL as seen from inside a container."""
    parts = urlsplit(url)
    if parts.hostname in ("127.0.0.1", "localhost", "0.0.0.0"):
        netloc = f"host.docker.internal:{parts.port}" if parts.port else "host.docker.internal"
        return urlunsplit(parts._replace(netloc=netloc))
    return url


def _collect_docker(
    spec_path: Path, cases: list[dict[str, Any]], target_url: str
) -> list[dict[str, Any]]:
    build_image()
    tag = uuid.uuid4().hex[:10]
    network, replica, runner = f"mirror-sbx-{tag}", f"mirror-replica-{tag}", f"mirror-run-{tag}"
    with tempfile.TemporaryDirectory(prefix="mirror-sbx-") as tmp:
        spec_dir, work = Path(tmp) / "spec", Path(tmp) / "work"
        spec_dir.mkdir()
        work.mkdir()
        shutil.copy(spec_path, spec_dir / "spec.json")
        (work / "cases.json").write_text(dumps(cases))
        os.chmod(work, 0o777)  # the runner writes as a non-root user
        try:
            _docker("network", "create", "--internal", network)
            _docker(
                "run", "-d", "--name", replica, "--network", network,
                "--read-only", "--tmpfs", "/tmp:size=16m",
                "--memory", "256m", "--cpus", "0.5", "--pids-limit", "128",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--user", "10001:10001",
                "-v", f"{spec_dir}:/spec:ro", "-e", "MIRROR_SPEC_PATH=/spec/spec.json",
                IMAGE,
                "uvicorn", "mirror.replica.app:app", "--host", "0.0.0.0", "--port", "8000",
            )  # fmt: skip
            _docker(
                "create", "--name", runner,
                "--add-host", "host.docker.internal:host-gateway",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--user", "10001:10001", "-v", f"{work}:/work",
                IMAGE,
                "python", "-m", "mirror.difftest.collect",
                "--cases", "/work/cases.json", "--target", _host_url(target_url),
                "--replica", f"http://{replica}:8000", "--wait", "30",
                "--out", "/work/pairs.json",
            )  # fmt: skip
            _docker("network", "connect", network, runner)
            done = _docker("start", "-a", runner, check=False)
            if done.returncode != 0:
                logs = _docker("logs", replica, check=False).stderr[-2000:]
                raise SandboxError(
                    f"runner failed: {done.stderr.strip()[-2000:]}\nreplica logs: {logs}"
                )
            result = loads((work / "pairs.json").read_text())
            assert isinstance(result, list)
            return result
        finally:
            _docker("rm", "-f", runner, replica, check=False)
            _docker("network", "rm", network, check=False)
