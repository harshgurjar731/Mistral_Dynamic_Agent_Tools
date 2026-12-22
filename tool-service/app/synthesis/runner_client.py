"""
Testing contract v3 code in the isolated runner (design §5.3.1, §10.5).

v3 code — ``run(inputs, ports)`` — is never run in this service's sandbox: it
goes to the runner (``RUNNER_URL``), or, with no runner service configured,
to the runner's own execution core loaded from ``RUNNER_HOME`` and run as a
child process. Either way it is the same entrypoint and ports SDK the backend
and deployment packages use, so a step behaves alike everywhere (I5).

The test gateway (``spec.test_gateway``: ``{"url", "token", "mode", "as_of"}``)
comes from the caller — the backend mints a run token for a copy or for
simulate mode. Without one, port calls answer ``configuration_error`` and only
cases that do not need a system can pass.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from app.config import settings
from app.synthesis.sandbox import SandboxRun

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_module: Any = None


def home() -> Path:
    if settings.RUNNER_HOME:
        return Path(settings.RUNNER_HOME)
    return Path(__file__).resolve().parents[3] / "runner"


def _local():
    global _module
    with _lock:
        if _module is None:
            path = home() / "service" / "execution.py"
            if not path.is_file():
                raise FileNotFoundError(f"The runner is not at {home()} — set RUNNER_URL or RUNNER_HOME.")
            spec = importlib.util.spec_from_file_location("tool_service_runner_execution", path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            _module = module
        return _module


def run(payload: dict, timeout_seconds: Optional[float] = None) -> dict:
    """The runner's ``run_request`` result for ``payload``."""
    timeout = float(timeout_seconds or settings.SANDBOX_TIMEOUT_SECONDS)
    if settings.RUNNER_URL:
        import httpx

        headers = {"Authorization": f"Bearer {settings.RUNNER_TOKEN}"} if settings.RUNNER_TOKEN else {}
        r = httpx.post(f"{settings.RUNNER_URL.rstrip('/')}/v1/test",
                       json={**payload, "limits": {"timeout_seconds": timeout}}, headers=headers,
                       timeout=timeout + 15)
        r.raise_for_status()
        return r.json()
    module = _local()
    options = module.Options(isolation="process", timeout_seconds=timeout,
                             memory_mb=int(settings.SANDBOX_MEMORY_MB))
    return module.run_request(payload, options)


def to_sandbox_run(result: dict) -> SandboxRun:
    """The runner's answer in the shape the verifiers judge."""
    phase = result.get("phase")
    if phase == "timeout":
        return SandboxRun(timed_out=True, hung_case=result.get("hung_case"))
    if phase == "runner":
        return SandboxRun(harness_error=str(result.get("error") or "the runner failed"))
    if phase in ("import", "limit"):
        return SandboxRun(import_error=str(result.get("error") or "import failed"),
                          import_traceback=str(result.get("traceback") or ""))
    entries = []
    for entry in result.get("results") or []:
        entry = dict(entry)
        if entry.get("port_usage_error"):
            entry["exception"] = f"{entry.get('exception')} — ports used wrongly"
        entries.append(entry)
    return SandboxRun(results=entries)


def payload_for(spec, code: str, cases: list[dict]) -> dict:
    gateway = spec.test_gateway or {}
    return {"source": code, "contract": "v3", "cases": cases, "grant": spec.grant,
            "gateway": {"url": gateway["url"], "token": gateway["token"]}
            if gateway.get("url") and gateway.get("token") else None,
            "mode": str(gateway.get("mode") or "copy"), "as_of": gateway.get("as_of"),
            "seed": spec.name}


def test_candidate(spec, code: str, cases: list[dict]) -> SandboxRun:
    try:
        return to_sandbox_run(run(payload_for(spec, code, cases)))
    except Exception as e:  # noqa: BLE001 — the runner's failure, never the code's
        logger.exception("Runner test failed")
        return SandboxRun(harness_error=f"The runner is unavailable: {type(e).__name__}: {e}")


def check_imports(code: str) -> Optional[str]:
    """Load v3 ``code`` in the runner without calling it. None when it loads."""
    try:
        result = run({"source": code, "contract": "v3", "cases": [], "grant": {}, "gateway": None})
    except Exception as e:  # noqa: BLE001
        return f"runner failure: {type(e).__name__}: {e}"
    if result.get("phase") == "runner":
        return f"runner failure: {result.get('error')}"
    if result.get("phase") == "timeout":
        return "module import timed out"
    if result.get("phase") in ("import", "limit"):
        return f"{result.get('error')}\n{result.get('traceback') or ''}".strip()
    return None
