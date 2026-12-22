"""
Local tools — run approved Tool Service code inside the backend.

Mistral 2.0 plan, step 5.1. Every dynamic tool call used to be an HTTP round
trip to the Tool Service (``POST /execute/{name}``). The code it runs is fixed
once a version is approved, so the backend fetches that source once, keeps it
compiled, and runs it here with the same contract a deployment package uses
(app/services/bundled_tools.py ``run_entry``):

    coerce    argument values ("12" → 12; agent tools also "true" → True …)
    validate  arguments against the version's input schema
    run       the module's ``run(**kwargs)``
    check     ``data`` against the output schema, for a success envelope
    mask      vault secret values in the result (VAULT_REDACT_RESULTS)

``execute`` returns ``None`` whenever the call should go to the Tool Service
instead, which then runs it exactly as before:

* the setting ``TOOL_EXECUTION_IN_BACKEND`` is off;
* the version cannot be found, is not approved, or has no source;
* the code writes documents (``_needs_file_write``) — the Tool Service owns
  that folder;
* the tool is an agent tool and the Tool Service's LLM fallback
  (``TOOL_RUNTIME_FALLBACK``) is on — only it can write that stand-in answer;
* it declares secrets the vault cannot supply, and the Tool Service's own
  environment may (``VAULT_ENV_FALLBACK``);
* its module cannot be loaded here — usually a package the Tool Service has
  and the backend does not. That version is remembered and not retried;
* it is a legacy (contract v2) activity (phase 7): activities never run in
  this process, unless ``LEGACY_ACTIVITIES_IN_PROCESS`` is on while migrating.

Lookups are cached for ``_TTL`` seconds and dropped whenever the platform
approves, rejects, edits, activates or deletes a tool (``forget``).
"""

from __future__ import annotations

import asyncio
import linecache
import logging
import re
import threading
import time
import types
from collections.abc import Callable
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

#: Seconds a tool's version list is trusted before it is fetched again.
_TTL = 30.0
#: Seconds the Tool Service's TOOL_RUNTIME_FALLBACK value is trusted.
_FLAG_TTL = 60.0

_lock = threading.RLock()
#: name → (fetched at, version records from GET /tools/{name}/versions).
_versions: dict[str, tuple[float, list[dict]]] = {}
#: source hash → the module's run callable.
_runs: dict[str, Callable] = {}
#: source hash → why it cannot run here (the Tool Service runs it).
_remote_only: dict[str, str] = {}
#: (fetched at, value) of the Tool Service's TOOL_RUNTIME_FALLBACK.
_fallback_flag: tuple[float, bool] | None = None


def enabled() -> bool:
    return bool(getattr(settings, "TOOL_EXECUTION_IN_BACKEND", True))


def forget(name: str | None = None) -> None:
    """Drop cached version lists (one tool's, or all); compiled code is kept by hash."""
    global _fallback_flag
    with _lock:
        if name is None:
            _versions.clear()
            _fallback_flag = None
        else:
            _versions.pop(name, None)


def parse_ref(tool_name: str) -> tuple[str, int | None]:
    """``"name@3"`` → ``("name", 3)``; ``"name"`` → ``("name", None)``."""
    if "@" in tool_name:
        name, _, version = tool_name.partition("@")
        version = version.lstrip("v")
        if version.isdigit():
            return name, int(version)
    return tool_name, None


async def _versions_of(name: str) -> list[dict]:
    now = time.monotonic()
    with _lock:
        cached = _versions.get(name)
    if cached and now - cached[0] < _TTL:
        return cached[1]
    from app.services.tool_resolver import tool_resolver

    # No waiting: when the Tool Service is down, the call goes there anyway and
    # waits once, on that path.
    records = await tool_resolver.get_tool_versions(name, wait=0)
    with _lock:
        _versions[name] = (now, records)
    return records


def _pick(records: list[dict], version: int | None) -> dict | None:
    if version is not None:
        return next((r for r in records if int(r.get("version_no") or 1) == int(version)), None)
    return next((r for r in records if r.get("is_active")), None)


async def _tool_service_fallback_on() -> bool:
    """The Tool Service's TOOL_RUNTIME_FALLBACK; off when it cannot be read."""
    global _fallback_flag
    now = time.monotonic()
    with _lock:
        cached = _fallback_flag
    if cached and now - cached[0] < _FLAG_TTL:
        return cached[1]
    value = False
    try:
        from app.app_settings import tool_service

        export = await tool_service.get_settings()
        for section in export.get("sections") or []:
            for item in section.get("settings") or []:
                if item.get("key") == "TOOL_RUNTIME_FALLBACK":
                    value = bool(item.get("value"))
    except Exception as e:  # noqa: BLE001 — unreadable: assume the default (off)
        logger.debug("Tool Service settings unreadable: %s", e)
    with _lock:
        _fallback_flag = (now, value)
    return value


def _key(record: dict) -> str:
    return str(record.get("hash") or f"{record.get('name')}@{record.get('version_no')}")


def _compile(record: dict) -> Callable:
    """The ``run`` callable of a version's source, compiled once per hash."""
    key = _key(record)
    with _lock:
        if key in _runs:
            return _runs[key]
        if key in _remote_only:
            raise ImportError(_remote_only[key])
    name = str(record.get("name") or "tool")
    version_no = int(record.get("version_no") or 1)
    safe = re.sub(r"[^0-9A-Za-z_]", "_", name)
    filename = f"<tool {name} v{version_no}>"
    source = str(record.get("source_code") or "")
    module = types.ModuleType(f"local_tool_{safe}_v{version_no}")
    module.__file__ = filename
    # Tracebacks show the tool's own lines.
    linecache.cache[filename] = (len(source), None, source.splitlines(True), filename)
    try:
        exec(compile(source, filename, "exec"), module.__dict__)  # noqa: S102 — approved tool code
        run = getattr(module, "run", None)
        if not callable(run):
            raise ImportError(f"{name} v{version_no} has no callable `run`")
    except BaseException as e:  # noqa: BLE001 — anything at import time: the Tool Service runs it
        reason = f"{type(e).__name__}: {e}"
        with _lock:
            _remote_only[key] = reason
        raise ImportError(reason) from e
    with _lock:
        _runs[key] = run
    return run


def _entry(record: dict) -> dict:
    spec = record.get("spec") if isinstance(record.get("spec"), dict) else {}
    return {
        "version_no": int(record.get("version_no") or 1),
        "purpose": record.get("purpose") or "tool",
        "schema": record.get("schema") or {},
        "output_schema": record.get("output_schema"),
        "secrets": [str(s) for s in (record.get("secrets") or []) if str(s).strip()],
        # Contract v3 (design §5.4): run in the isolated runner with these ports.
        "contract": str(spec.get("contract") or "v2"),
        "ports": [p for p in (spec.get("ports") or []) if isinstance(p, dict)],
    }


async def _secret_values(name: str, secrets: list[str]) -> tuple[dict[str, str], bool]:
    """``(values, complete)``: what the vault gives ``name`` and whether it is enough
    to run here. Mirrors tool_resolver._vault_values."""
    from app.vault import store as vault

    if not vault.enabled():
        # The Tool Service's environment is then the only source.
        return {}, False
    resolution = await asyncio.to_thread(vault.resolve, secrets, consumer=name)
    if resolution.problems:
        if settings.VAULT_ENV_FALLBACK:
            return resolution.values, False
        # Only the vault may supply credentials: the rest are sent as empty,
        # exactly as the Tool Service path would.
        return {**{s: "" for s in secrets}, **resolution.values}, True
    return resolution.values, True


async def execute(tool_name: str, arguments: dict, version: int | None = None) -> dict | None:
    """Run an approved tool here. ``None`` means "use the Tool Service"; otherwise
    the same reply shape as its /execute (``{"result": ...}`` or ``{"error": ...}``)."""
    if not enabled():
        return None
    name, pinned = parse_ref(tool_name)
    version = version if version is not None else pinned
    try:
        record = _pick(await _versions_of(name), version)
    except Exception as e:  # noqa: BLE001
        logger.debug("Local tool lookup for '%s' failed: %s", name, e)
        return None
    if not record or record.get("status") != "approved" or not record.get("source_code"):
        return None
    source = str(record["source_code"])
    if "_needs_file_write" in source:
        return None
    entry = _entry(record)
    from app.services import bundled_tools

    if bundled_tools.is_ported(entry):
        # v3 code never runs in this process: the runner, with a run token.
        logger.info("Executing tool in the runner: %s v%s", name, entry["version_no"])
        return await asyncio.to_thread(bundled_tools.run_ported, name, entry, arguments, source)
    if entry["purpose"] == "activity" and not settings.LEGACY_ACTIVITIES_IN_PROCESS:
        # Phase 7: an activity never runs in this process. The Tool Service runs a
        # legacy one in the runner, without a network (or says it must be rebuilt).
        return None
    if entry["purpose"] != "activity" and await _tool_service_fallback_on():
        return None

    values: dict[str, str] | None = None
    if entry["secrets"]:
        values, complete = await _secret_values(name, entry["secrets"])
        if not complete:
            return None

    try:
        run = await asyncio.to_thread(_compile, record)
    except ImportError as e:
        logger.info("Tool '%s' v%s runs in the Tool Service: %s", name, entry["version_no"], e)
        return None

    logger.info("Executing tool in the backend: %s v%s", name, entry["version_no"])
    scrub = values if (values and settings.VAULT_REDACT_RESULTS) else None
    return await asyncio.to_thread(bundled_tools.run_entry, name, entry, arguments,
                                   lambda: run, secret_values=values, scrub_values=scrub)


def status() -> dict[str, Any]:
    """What is cached — for diagnostics and tests."""
    with _lock:
        return {"enabled": enabled(), "tools": sorted(_versions), "compiled": len(_runs),
                "remote_only": dict(_remote_only)}
