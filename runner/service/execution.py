"""
Running a step module under an isolation level (design §5.2, §5.3).

``run_request(request, options)`` takes the entrypoint's request (see
``runner/entrypoint.py``) and returns its parsed result plus the isolation it
ran under. The runner service wraps it in HTTP; the backend and the Tool
Service load this same file directly when no runner service is configured
(development, ``RUNNER_ISOLATION=process``), so the entrypoint, the ports SDK
and the parsing are identical on every path (I5).

Isolation levels:

``process``  a child Python process with a stripped environment, rlimits
             (POSIX) and the entrypoint's network guard. Weak: the same kernel
             and filesystem view. Development and unit tests only.
``docker``   ``docker run`` per invocation: no network but the runner network,
             read-only root, tmpfs ``/tmp``, memory/CPU/pids limits, non-root,
             all capabilities dropped.
``gvisor``   ``docker`` with ``--runtime=runsc``: system calls served by a
             user-space kernel. The default of the hosted runner (docker-compose).
``firecracker``  ``docker`` with a microVM runtime (Kata Containers' Firecracker
             runtime, ``RUNNER_FIRECRACKER_RUNTIME``, default ``kata-fc``): each
             step its own kernel. Optional; needs KVM on the host.

The runner service refuses ``process`` unless ``RUNNER_ALLOW_PROCESS_ISOLATION``
is set (phase 7): a hosted runner never runs code beside itself. The backend
and Tool Service, loading this file directly for development, may still.

Standard library only.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import Optional

HERE = os.path.dirname(os.path.abspath(__file__))
RUNNER_HOME = os.path.dirname(HERE)
ENTRYPOINT = os.path.join(RUNNER_HOME, "entrypoint.py")
MARKER = "@@RUNNER_RESULT@@"
ISOLATIONS = ("process", "docker", "gvisor", "firecracker")


@dataclass
class Options:
    isolation: str = "process"
    timeout_seconds: float = 20.0
    memory_mb: int = 512
    cpus: float = 1.0
    pids: int = 32
    output_bytes: int = 2_000_000
    #: docker / gvisor
    image: str = "runner-base:latest"
    network: str = "runner-net"
    docker: str = "docker"
    #: The gateway URL as seen from inside a container, when it differs from the one in the request.
    gateway_url_override: str = ""
    extra_env: dict = field(default_factory=dict)
    #: firecracker: the Docker runtime that starts a Firecracker microVM.
    firecracker_runtime: str = "kata-fc"
    #: Whether ``process`` isolation may be used at all (the service: only when allowed).
    allow_process: bool = True

    @classmethod
    def from_env(cls, env: Optional[dict] = None) -> "Options":
        env = env if env is not None else os.environ

        def num(name, default, kind=float):
            try:
                return kind(env.get(name) or default)
            except ValueError:
                return default

        return cls(isolation=str(env.get("RUNNER_ISOLATION") or "process"),
                   timeout_seconds=num("RUNNER_TIMEOUT_SECONDS", 20.0),
                   memory_mb=num("RUNNER_MEMORY_MB", 512, int), cpus=num("RUNNER_CPUS", 1.0),
                   output_bytes=num("RUNNER_OUTPUT_BYTES", 2_000_000, int),
                   image=str(env.get("RUNNER_IMAGE") or "runner-base:latest"),
                   network=str(env.get("RUNNER_NETWORK") or "runner-net"),
                   gateway_url_override=str(env.get("RUNNER_GATEWAY_URL") or ""),
                   firecracker_runtime=str(env.get("RUNNER_FIRECRACKER_RUNTIME") or "kata-fc"),
                   allow_process=str(env.get("RUNNER_ALLOW_PROCESS_ISOLATION") or "").strip().lower()
                   in ("1", "true", "yes", "on"))


def available(options: Options) -> tuple[bool, str]:
    """Whether this isolation level can run here, and why not."""
    if options.isolation == "process":
        if not options.allow_process:
            return False, ("Process isolation runs code beside the runner itself; it is refused unless "
                           "RUNNER_ALLOW_PROCESS_ISOLATION is set (development only). Use gvisor or docker.")
        return True, ""
    if options.isolation not in ISOLATIONS:
        return False, f"Unknown isolation '{options.isolation}'."
    if shutil.which(options.docker) is None:
        return False, "Docker is not installed or not on PATH."
    try:
        probe = subprocess.run([options.docker, "info", "--format", "{{json .Runtimes}}"],
                               capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"Docker is not answering: {e}"
    if probe.returncode != 0:
        return False, "Docker is not running."
    if options.isolation == "gvisor" and b"runsc" not in probe.stdout:
        return False, "The gVisor runtime (runsc) is not installed in Docker."
    if options.isolation == "firecracker" and options.firecracker_runtime.encode() not in probe.stdout:
        return False, (f"The Firecracker runtime ({options.firecracker_runtime}) is not installed in Docker: "
                       "install Kata Containers with its Firecracker configuration, or set "
                       "RUNNER_FIRECRACKER_RUNTIME to its runtime name.")
    return True, ""


def _env() -> dict:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/usr/local/bin"), "PYTHONHASHSEED": "0",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}
    for key in ("SYSTEMROOT", "SystemRoot", "TEMP", "TMP", "WINDIR"):  # Windows' interpreter needs these
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _command(options: Options) -> tuple[list[str], Optional[str]]:
    """The command line and working directory for one invocation."""
    if options.isolation == "process":
        workdir = tempfile.mkdtemp(prefix="runner_")
        return [sys.executable, "-I", "-B", ENTRYPOINT], workdir
    cmd = [options.docker, "run", "--rm", "-i", "--network", options.network, "--read-only",
           "--tmpfs", "/tmp:rw,size=64m", "--memory", f"{options.memory_mb}m", "--memory-swap",
           f"{options.memory_mb}m", "--cpus", str(options.cpus), "--pids-limit", str(options.pids),
           "--user", "10001:10001", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
           "--env", "PYTHONHASHSEED=0", "--env", "TMPDIR=/tmp"]
    if options.isolation == "gvisor":
        cmd += ["--runtime", "runsc"]
    elif options.isolation == "firecracker":
        cmd += ["--runtime", options.firecracker_runtime]
    cmd += [options.image, "python", "-I", "-B", "/opt/runner/entrypoint.py"]
    return cmd, None


def run_request(request: dict, options: Optional[Options] = None) -> dict:
    """Run the entrypoint on ``request``. Returns the entrypoint's result with
    ``isolation`` and ``duration_ms`` added, or ``{"phase": "runner"|"timeout", …}``."""
    options = options or Options.from_env()
    ok, why = available(options)
    if not ok:
        return {"phase": "runner", "ok": False, "error": f"The runner cannot use '{options.isolation}' "
                                                         f"isolation: {why}", "isolation": options.isolation}
    request = dict(request)
    request["limits"] = {"memory_mb": options.memory_mb, "cpu_seconds": int(options.timeout_seconds) + 1,
                         **(request.get("limits") or {})}
    # The network namespace blocks containers; a plain process needs the guard.
    request["network_guard"] = options.isolation == "process"
    if options.gateway_url_override and request.get("gateway"):
        request["gateway"] = {**request["gateway"], "url": options.gateway_url_override}

    cmd, workdir = _command(options)
    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, input=json.dumps(request, default=str).encode("utf-8"),
                              capture_output=True, timeout=options.timeout_seconds,
                              env=_env() if options.isolation == "process" else None, cwd=workdir)
    except subprocess.TimeoutExpired as e:
        stderr = (e.stderr or b"").decode(errors="replace")
        hung = [ln.split(" ", 1)[1] for ln in stderr.splitlines() if ln.startswith("@@case ")]
        return {"phase": "timeout", "ok": False, "hung_case": hung[-1] if hung else None,
                "isolation": options.isolation, "duration_ms": int((time.monotonic() - started) * 1000)}
    except OSError as e:
        return {"phase": "runner", "ok": False, "error": f"Could not start the step: {e}",
                "isolation": options.isolation}
    finally:
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)
    result = parse(proc.stdout, proc.stderr, proc.returncode, output_bytes=options.output_bytes)
    result["isolation"] = options.isolation
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    return result


def parse(stdout: bytes, stderr: bytes, returncode: int, *, output_bytes: int = 2_000_000) -> dict:
    out = stdout.decode("utf-8", errors="replace")
    err = stderr.decode("utf-8", errors="replace")
    line = next((ln for ln in reversed(out.splitlines()) if ln.startswith(MARKER)), None)
    if line is None:
        cases = [ln.split(" ", 1)[1] for ln in err.splitlines() if ln.startswith("@@case ")]
        detail = (err.strip() or out.strip() or f"exit code {returncode}")[-3000:]
        if cases:
            return {"phase": "import", "ok": False, "died": True,
                    "error": f"The process died while running case '{cases[-1]}' (exit code {returncode}) "
                             f"— often the memory or CPU limit. Output:\n{detail}", "traceback": ""}
        return {"phase": "runner", "ok": False, "error": f"The step produced no result: {detail}"}
    if len(line) > output_bytes + 4096:
        return {"phase": "limit", "ok": False,
                "error": f"The step's output is {len(line)} bytes; the limit is {output_bytes}."}
    try:
        return json.loads(line[len(MARKER):])
    except ValueError as e:
        return {"phase": "runner", "ok": False, "error": f"Unreadable result: {e}"}


def execute_one(request: dict, options: Optional[Options] = None) -> dict:
    """``POST /v1/execute``: one invocation, answered as an envelope (design §5.3.1)."""
    inputs = request.get("inputs") or {}
    result = run_request({**request, "cases": [{"id": "run", "inputs": inputs}]}, options)
    base = {"isolation": result.get("isolation"), "duration_ms": result.get("duration_ms")}
    phase = result.get("phase")
    if phase == "timeout":
        return {**base, "envelope": {"status": "error", "error_type": "timeout", "retryable": False,
                                     "message": "The step did not finish within its time limit."}}
    if phase == "limit":
        return {**base, "envelope": {"status": "error", "error_type": "limit_exceeded", "retryable": False,
                                     "message": result.get("error")}}
    if phase in ("runner", "import"):
        error_type = "internal_error" if phase == "runner" else "runtime_crash"
        return {**base, "envelope": {"status": "error", "error_type": error_type, "retryable": False,
                                     "message": "The step could not run.",
                                     "detail": str(result.get("error") or "")[-2000:]}}
    entry = (result.get("results") or [{}])[0]
    out = {**base, "contract": result.get("contract"), "ports_calls": entry.get("ports_calls") or [],
           "provenance": entry.get("provenance"), "stdout_tail": (entry.get("stdout") or "")[-1000:],
           "logs": entry.get("logs") or []}
    if entry.get("raised"):
        out["envelope"] = {"status": "error", "error_type": "runtime_crash", "retryable": False,
                           "message": "The step raised an exception.",
                           "detail": str(entry.get("exception") or "")[:2000]}
    elif not entry.get("serialisable", True):
        out["envelope"] = {"status": "error", "error_type": "output_contract_error", "retryable": False,
                           "message": "The step returned a value that is not JSON.",
                           "detail": entry.get("serialise_error")}
    else:
        envelope = entry.get("result")
        if not isinstance(envelope, dict) or envelope.get("status") not in ("success", "error"):
            envelope = {"status": "error", "error_type": "output_contract_error", "retryable": False,
                        "message": "The step did not return a result envelope.",
                        "detail": json.dumps(envelope, default=str)[:500]}
        envelope = dict(envelope)
        # The runner sets provenance from the port calls; the code cannot (design §4.7.3).
        envelope.pop("provenance", None)
        if out["provenance"]:
            envelope["provenance"] = out["provenance"]
        out["envelope"] = envelope
    return out
