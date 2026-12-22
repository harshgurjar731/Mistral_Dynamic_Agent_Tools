"""
The backend's way to run step code in the isolated runner (design §5).

Two routes to the same entrypoint and ports SDK:

* ``RUNNER_URL`` set — the runner service (``runner/service/main.py``) over
  HTTP with ``RUNNER_TOKEN``. This is the hosted layout: containers, gVisor.
* ``RUNNER_URL`` empty — this process loads ``runner/service/execution.py``
  from ``RUNNER_HOME`` (default: the repository's ``runner/``) and runs the
  entrypoint in a child process (``process`` isolation, development only).

Either way the result has the runner's shapes: :func:`execute` returns
``execute_one``'s ``{"envelope", "provenance", "isolation", "ports_calls", …}``
and :func:`test` returns ``run_request``'s ``{"phase", "results", …}``.

Code gets a run token for the gateway (``app/gateway/tokens.py``): the step's
context and its grant, nothing more. The gateway URL the code uses is
``GATEWAY_RUNNER_URL`` (default ``http://127.0.0.1:8000/gateway``, this
backend's mounted gateway endpoint).
"""

from __future__ import annotations

import importlib.util
import logging
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from app.config import settings

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_module: Any = None

DEFAULT_GATEWAY_URL = "http://127.0.0.1:8000/gateway"


def home() -> Path:
    """Where the runner's files are: RUNNER_HOME, else ``runner/`` beside the
    backend's ``app`` (a deployment package), else the repository's ``runner/``."""
    configured = str(getattr(settings, "RUNNER_HOME", "") or "")
    if configured:
        return Path(configured)
    here = Path(__file__).resolve()
    for candidate in (here.parents[1] / "runner", here.parents[2] / "runner"):
        if (candidate / "entrypoint.py").is_file():
            return candidate
    return here.parents[2] / "runner"


def gateway_url() -> str:
    return str(getattr(settings, "GATEWAY_RUNNER_URL", "") or DEFAULT_GATEWAY_URL).rstrip("/")


def remote() -> bool:
    return bool(str(getattr(settings, "RUNNER_URL", "") or "").strip())


def _local():
    """``runner/service/execution.py``, loaded once from RUNNER_HOME."""
    global _module
    with _lock:
        if _module is not None:
            return _module
        path = home() / "service" / "execution.py"
        if not path.is_file():
            raise FileNotFoundError(f"The runner is not at {home()} (set RUNNER_HOME or RUNNER_URL).")
        spec = importlib.util.spec_from_file_location("platform_runner_execution", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module           # dataclasses look their module up by name
        spec.loader.exec_module(module)
        _module = module
        return module


def _options(timeout_seconds: Optional[float]):
    module = _local()
    options = module.Options(isolation="process",
                             timeout_seconds=float(timeout_seconds or settings.RUNNER_TIMEOUT_SECONDS),
                             memory_mb=int(settings.RUNNER_MEMORY_MB),
                             output_bytes=int(settings.RUNNER_OUTPUT_BYTES))
    return module, options


def available() -> tuple[bool, str]:
    """Whether code steps can run now, and why not (prerequisites show it)."""
    if remote():
        try:
            import httpx

            r = httpx.get(f"{settings.RUNNER_URL.rstrip('/')}/v1/health", timeout=5)
            body = r.json()
            return body.get("status") == "ok", str(body.get("reason") or "")
        except Exception as e:  # noqa: BLE001
            return False, f"The runner at {settings.RUNNER_URL} is not answering: {type(e).__name__}."
    try:
        _local()
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    return True, ""


def _post(path: str, payload: dict, timeout_seconds: float) -> dict:
    import httpx

    headers = {"Authorization": f"Bearer {settings.RUNNER_TOKEN}"} if settings.RUNNER_TOKEN else {}
    r = httpx.post(f"{settings.RUNNER_URL.rstrip('/')}{path}", json=payload, headers=headers,
                   timeout=timeout_seconds + 15)
    if r.status_code == 429:
        return {"envelope": r.json(), "isolation": "unknown"} if path == "/v1/execute" else \
            {"phase": "runner", "ok": False, "error": "The runner is at capacity."}
    r.raise_for_status()
    return r.json()


def _payload(source: str, *, contract: Optional[str], gateway: Optional[dict], grant: Optional[dict],
             mode: str, as_of: Optional[str], seed: Optional[str], deadline_ms: int) -> dict:
    return {"source": source, "contract": contract, "gateway": gateway, "grant": dict(grant or {}),
            "mode": mode, "as_of": as_of, "seed": seed, "deadline_ms": int(deadline_ms or 0)}


def execute(source: str, inputs: dict, *, contract: Optional[str] = None, gateway: Optional[dict] = None,
            grant: Optional[dict] = None, mode: str = "live", as_of: Optional[str] = None,
            seed: Optional[str] = None, deadline_ms: int = 0,
            timeout_seconds: Optional[float] = None, legacy_internet: bool = False) -> dict:
    """Run one step invocation. Never raises for the code's failures; a runner
    that cannot be reached comes back as an ``internal_error`` envelope.

    ``legacy_internet`` (v2 only): the code may reach public internet
    addresses itself — old-style API activities in a deployment package."""
    timeout = float(timeout_seconds or settings.RUNNER_TIMEOUT_SECONDS)
    payload = {**_payload(source, contract=contract, gateway=gateway, grant=grant, mode=mode, as_of=as_of,
                          seed=seed, deadline_ms=deadline_ms), "inputs": inputs}
    if legacy_internet and contract == "v2":
        payload["legacy_internet"] = True
    try:
        if remote():
            return _post("/v1/execute", {**payload, "limits": {"timeout_seconds": timeout}}, timeout)
        module, options = _options(timeout)
        return module.execute_one(payload, options)
    except Exception as e:  # noqa: BLE001 — the runner's failure, not the step's
        logger.exception("The runner failed")
        return {"envelope": {"status": "error", "error_type": "internal_error", "retryable": True,
                             "message": f"The step runner is unavailable: {type(e).__name__}: {e}"},
                "isolation": "unknown"}


def test(source: str, cases: list[dict], *, contract: Optional[str] = None, gateway: Optional[dict] = None,
         grant: Optional[dict] = None, mode: str = "copy", as_of: Optional[str] = None,
         seed: Optional[str] = None, timeout_seconds: Optional[float] = None) -> dict:
    """Run a module on ``cases`` (``[{"id", "inputs", "repeat"}]``)."""
    timeout = float(timeout_seconds or settings.RUNNER_TIMEOUT_SECONDS)
    payload = {**_payload(source, contract=contract, gateway=gateway, grant=grant, mode=mode, as_of=as_of,
                          seed=seed, deadline_ms=0), "cases": cases}
    if remote():
        return _post("/v1/test", {**payload, "limits": {"timeout_seconds": timeout}}, timeout)
    module, options = _options(timeout)
    return module.run_request(payload, options)


def step_gateway(ctx, grant: dict, *, ttl_seconds: Optional[int] = None,
                 as_of: Optional[str] = None) -> dict:
    """``{"url", "token"}`` for code acting in ``ctx`` with ``grant`` (``{ref: effect}``)."""
    from dataclasses import replace

    from app.gateway import tokens

    # Code is the caller: the connections' masks apply to what it reads (§4.9.3).
    if not str(ctx.actor or "").startswith(("code", "agent")):
        ctx = replace(ctx, actor=f"code:{ctx.step_id or 'step'}")
    return {"url": gateway_url(), "token": tokens.for_call(ctx, grant, ttl_seconds=ttl_seconds, as_of=as_of)}
