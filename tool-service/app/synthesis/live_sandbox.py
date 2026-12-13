"""
5.7 — an extra, advisory run of a verified HTTP tool with real dependencies
(``SYNTHESIS_LIVE_SANDBOX``, empty = off).

The own sandbox (``app.synthesis.sandbox``) stays the gate: it blocks the
network and stubs ``requests``, so an HTTP tool is judged on its contract, not
on someone's API being up. What it cannot show is whether the code works
against the real service with the real libraries. With this setting on
("docker"), a tool that passed the gate is also run, once, in a throw-away
container:

  * network on, the module's third-party imports pip-installed;
  * the same runner script and result protocol as the own sandbox;
  * the worked examples and a few planned success cases as inputs;
  * no secrets (tools that need credentials will report auth errors here).

The outcome goes into the build report (``live_check``) and, when cases fail,
into the job's warnings. It never changes the verdict and never fails a build.

The Agents SDK's ``LocalDockerSandbox`` / managed sandboxes are driven by an
agent session on a Temporal worker; this runs a module directly, so it uses
the Docker CLI with our own runner instead.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Optional

from app import metrics
from app.config import settings
from app.synthesis.layers.base import Layer, NextFn, SynthesisContext
from app.synthesis.sandbox import RUNNER_PATH, SandboxRun, _parse

logger = logging.getLogger(__name__)

#: Import name → pip package, where they differ.
PIP_NAMES = {
    "bs4": "beautifulsoup4", "yaml": "pyyaml", "dateutil": "python-dateutil",
    "PIL": "pillow", "sklearn": "scikit-learn", "cv2": "opencv-python-headless",
    "dotenv": "python-dotenv", "jwt": "pyjwt", "Crypto": "pycryptodome",
    "google": "google-api-python-client", "docx": "python-docx", "pptx": "python-pptx",
}
MAX_CASES = 5


def third_party_imports(code: str) -> list[str]:
    """Top-level modules ``code`` imports that are not in the standard library."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module.split(".")[0])
    stdlib = set(getattr(sys, "stdlib_module_names", ()))
    return sorted(n for n in names if n and n not in stdlib and n != "__future__")


def packages_for(code: str) -> list[str]:
    return sorted({PIP_NAMES.get(n, n) for n in third_party_imports(code)})


def docker_available() -> Optional[str]:
    """The docker executable, or None."""
    return shutil.which("docker")


def live_cases(ctx: SynthesisContext) -> list[dict]:
    """The worked examples, then planned success cases, as runner cases."""
    cases = [{"id": f"example_{i}", "kwargs": ex.input, "repeat": False}
             for i, ex in enumerate(ctx.spec.examples or [], 1)]
    seen = {json.dumps(c["kwargs"], sort_keys=True, default=str) for c in cases}
    for case in (ctx.plan.cases if ctx.plan else []):
        if len(cases) >= MAX_CASES:
            break
        key = json.dumps(case.kwargs, sort_keys=True, default=str)
        if case.expect == "success" and key not in seen:
            seen.add(key)
            cases.append({"id": case.case_id, "kwargs": case.kwargs, "repeat": False})
    return cases[:MAX_CASES]


def run_in_docker(code: str, cases: list[dict], *, image: str, timeout: int) -> SandboxRun:
    """Run ``code`` on ``cases`` in a fresh container, network on."""
    docker = docker_available()
    if not docker:
        return SandboxRun(harness_error="docker is not installed or not on PATH")
    workdir = tempfile.mkdtemp(prefix="live_")
    try:
        with open(os.path.join(workdir, "candidate.py"), "w", encoding="utf-8") as f:
            f.write(code)
        shutil.copy(RUNNER_PATH, os.path.join(workdir, "sandbox_runner.py"))
        payload = json.dumps({"module_path": "/work/candidate.py", "cases": cases,
                              "block_network": False, "http_stub": False, "fixtures": [],
                              "secrets": None, "memory_mb": settings.SANDBOX_MEMORY_MB,
                              "cpu_seconds": timeout}, default=str)
        packages = packages_for(code)
        install = (f"pip install -q --disable-pip-version-check --no-cache-dir "
                   f"{' '.join(packages)} >&2 && ") if packages else ""
        command = [docker, "run", "--rm", "-i", "--memory", f"{settings.SANDBOX_MEMORY_MB * 2}m",
                   "--cpus", "1", "-v", f"{workdir}:/work", "-w", "/work", image,
                   "sh", "-c", f"{install}python -E -B /work/sandbox_runner.py"]
        try:
            proc = subprocess.run(command, input=payload.encode("utf-8"), capture_output=True,
                                  timeout=timeout)
        except subprocess.TimeoutExpired:
            return SandboxRun(timed_out=True)
        except OSError as e:
            return SandboxRun(harness_error=f"Could not start docker: {e}")
        return _parse(proc)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def summarise(run: SandboxRun, cases: list[dict]) -> dict:
    if run.harness_error or run.timed_out:
        return {"ran": False, "error": (run.harness_error or "timed out")[-800:]}
    if run.import_error:
        return {"ran": True, "ok": False, "error": run.import_error[-800:]}
    out = []
    for entry in run.results:
        result = entry.get("result")
        ok = (not entry.get("raised")) and not (
            isinstance(result, dict) and str(result.get("status", "")).lower() in ("error", "failed"))
        out.append({"case": entry.get("id"), "ok": ok,
                    "error": entry.get("exception") or (
                        result.get("message") if isinstance(result, dict) and not ok else None)})
    return {"ran": True, "ok": all(c["ok"] for c in out) if out else False,
            "passed": sum(c["ok"] for c in out), "total": len(cases), "cases": out}


class LiveSandboxLayer(Layer):
    """G7b — advisory live run of a verified HTTP tool. Never fails the build."""

    name = "live_sandbox"
    label = "Live run with real dependencies (advisory)"

    def process(self, ctx: SynthesisContext, next: NextFn) -> SynthesisContext:
        mode = (getattr(settings, "SYNTHESIS_LIVE_SANDBOX", "") or "").strip().lower()
        if mode != "docker" or ctx.verdict is None or not ctx.verdict.ok or ctx.spec.kind != "http":
            return next(ctx)
        cases = live_cases(ctx)
        if not cases:
            return next(ctx)
        ctx.emit("live", f"advisory live run in docker on {len(cases)} case(s), network on")
        started = time.monotonic()
        try:
            run = run_in_docker(ctx.candidate.code, cases,
                                image=settings.SYNTHESIS_LIVE_SANDBOX_IMAGE,
                                timeout=int(settings.SYNTHESIS_LIVE_SANDBOX_TIMEOUT))
            check = summarise(run, cases)
        except Exception as e:  # noqa: BLE001 — advisory: never break a verified build
            logger.warning("live sandbox failed for %s: %s", ctx.spec.name, e)
            check = {"ran": False, "error": f"{type(e).__name__}: {e}"[:800]}
        check["seconds"] = round(time.monotonic() - started, 1)
        check["mode"] = mode
        ctx.live_check = check
        metrics.incr("synthesis.live_check." + ("ok" if check.get("ok") else
                                                 "failed" if check.get("ran") else "not_run"))
        if check.get("ran") and not check.get("ok"):
            ctx.warnings.append(
                f"Live run: {check.get('passed', 0)}/{check.get('total', 0)} case(s) succeeded "
                f"against the real service (no credentials are given to this run)")
        ctx.emit("live", "live run: " + (
            f"{check.get('passed', 0)}/{check.get('total', 0)} ok" if check.get("ran")
            else f"not run ({check.get('error', '')[:120]})"), check)
        return next(ctx)
