"""
Settings versions — named, complete configurations of both services.

A version holds the value of every editable setting at the time it was saved
(not secrets, and not values that came from ``.env``: those belong to the
deployment). Selecting one makes it the whole configuration; a setting it does
not name goes to ``.env``, else the built-in default.

Built-in versions are code; the user's own are in ``settings_versions.json``
next to ``runtime_settings.json``, on the data volume, so they survive a rebuild.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from app.app_settings.store import get_store

TARGETS = ("backend", "tool_service")
NAME_MAX = 60

BUILTIN: list[dict] = [
    {
        "id": "default",
        "name": "Default",
        "description": "Medium model for most jobs; large for planning, code review and "
                       "getting unstuck.",
        "values": {"backend": {}, "tool_service": {}},
    },
    {
        "id": "large-models",
        "name": "Large models",
        "description": "The large model for nearly every job, with medium as backup. Slower.",
        "values": {"backend": {
            "MISTRAL_ORCHESTRATOR_MODEL": "mistral-large-4",
            "AGENT_FALLBACK_MODEL": "mistral-medium-2604",
            "AGENT_MODEL_LARGE": "mistral-large-4",
            "AGENT_MODEL_MEDIUM": "mistral-medium-3.5",
            "CHAT_DEFAULT_MODEL": "mistral-large-4",
            "RAG_EXTRACTION_MODEL": "mistral-large-4",
            "ROUTE_NEED_NORMALISE_MODEL": "mistral-large-4",
            "ROUTE_NEED_NORMALISE_FALLBACK": "mistral-medium-2604",
            "ROUTE_POLICY_GATE_MODEL": "mistral-large-4",
            "ROUTE_POLICY_GATE_FALLBACK": "mistral-medium-2604",
            "ROUTE_WORKFLOW_REVISION_MODEL": "mistral-large-4",
            "ROUTE_WORKFLOW_REVISION_TIMEOUT_MS": 1800000,
            "ROUTE_WORKFLOW_REVISION_FALLBACK": "mistral-medium-2604",
            "ROUTE_DATABASE_QUERY_MODEL": "mistral-large-4",
            "ROUTE_DATABASE_QUERY_TIMEOUT_MS": 1800000,
            "ROUTE_DATABASE_QUERY_FALLBACK": "mistral-medium-2604",
            "ROUTE_ARGUMENT_WIRING_TIMEOUT_MS": 1800000,
            "ROUTE_EXPRESSION_STEP_MODEL": "mistral-large-4",
            "ROUTE_EXPRESSION_STEP_TIMEOUT_MS": 1800000,
            "ROUTE_EXPRESSION_STEP_FALLBACK": "mistral-medium-2604",
            "PROCESS_DOC_MAX_KB": 10240,
            "KNOWLEDGE_DISTILL_MODEL": "mistral-large-4",
        }, "tool_service": {
            "ROUTE_CODEGEN_MODEL": "mistral-large-4",
            "ROUTE_CODEGEN_TIMEOUT_MS": 1800000,
            "ROUTE_CODEGEN_FALLBACK": "mistral-medium-3.5",
            "ROUTE_REPAIR_MODEL": "mistral-large-4",
            "ROUTE_REPAIR_TIMEOUT_MS": 1800000,
            "ROUTE_REPAIR_FALLBACK": "mistral-medium-3.5",
            "ROUTE_CODEGEN_FRESH_MODEL": "mistral-large-4",
            "ROUTE_CODEGEN_FRESH_TIMEOUT_MS": 1800000,
            "ROUTE_CODEGEN_FRESH_FALLBACK": "mistral-medium-3.5",
            "ROUTE_TESTPLAN_MODEL": "mistral-large-4",
            "ROUTE_TESTPLAN_TIMEOUT_MS": 1800000,
            "ROUTE_TESTPLAN_FALLBACK": "mistral-medium-3.5",
            "ROUTE_ARBITER_MODEL": "mistral-large-4",
            "ROUTE_ARBITER_TIMEOUT_MS": 1800000,
            "ROUTE_ARBITER_FALLBACK": "mistral-medium-3.5",
            "ROUTE_REVIEW_FALLBACK": "mistral-medium-3.5",
            "ROUTE_RUNTIME_FALLBACK_MODEL": "mistral-large-4",
            "ROUTE_RUNTIME_FALLBACK_TIMEOUT_MS": 1800000,
            "ROUTE_RUNTIME_FALLBACK_FALLBACK": "mistral-medium-3.5",
            "TOOL_MODEL_HEDGE_SECONDS": 600,
            "SYNTHESIS_WORKERS": 5,
            "SANDBOX_TIMEOUT_SECONDS": 600,
            "SANDBOX_MEMORY_MB": 5120,
            "ROUTE_REVIEW_TIMEOUT_MS": 180000,
        }},
    },
]

_lock = threading.RLock()


def _path() -> Path:
    return get_store().path.with_name("settings_versions.json")


def _load() -> list[dict]:
    try:
        text = _path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    # A damaged file raises: returning [] would let the next save erase it.
    return json.loads(text)["versions"]


def _write(versions: list[dict]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": 1, "versions": versions}, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def get(version_id: str) -> Optional[dict]:
    return next((v for v in [*BUILTIN, *_load()] if v["id"] == version_id), None)


def is_builtin(version_id: str) -> bool:
    return any(v["id"] == version_id for v in BUILTIN)


def _items(sections: list[dict]) -> list[dict]:
    return [i for s in sections for i in s.get("settings", [])
            if i.get("editable") and i.get("type") != "secret"]


def snapshot(sections: list[dict]) -> dict[str, dict[str, Any]]:
    """The current value of every setting a version keeps."""
    out: dict[str, dict[str, Any]] = {t: {} for t in TARGETS}
    for item in _items(sections):
        if item["source"] != "env":
            out[item["target"]][item["key"]] = item["value"]
    return out


def in_use(version: dict, sections: list[dict]) -> bool:
    """Every setting has the value this version gives it."""
    return all(item["value"] == version["values"].get(item["target"], {}).get(
                   item["key"], item.get("base_default"))
               for item in _items(sections))


def describe(sections: list[dict]) -> list[dict]:
    """Every version, without its values; ``in_use`` marks what is running now."""
    return [{"id": v["id"], "name": v["name"], "description": v.get("description", ""),
             "builtin": is_builtin(v["id"]), "saved_at": v.get("saved_at"),
             "in_use": in_use(v, sections)}
            for v in [*BUILTIN, *_load()]]


def create(name: str, sections: list[dict]) -> dict:
    name = " ".join(name.split())
    if not name or len(name) > NAME_MAX:
        raise ValueError(f"Give the version a name of 1 to {NAME_MAX} characters")
    with _lock:
        mine = _load()
        if any(v["name"].casefold() == name.casefold() for v in [*BUILTIN, *mine]):
            raise ValueError(f"A version named “{name}” already exists")
        version = {"id": uuid.uuid4().hex[:12], "name": name, "saved_at": time.time(),
                   "values": snapshot(sections)}
        _write([*mine, version])
        return version


def overwrite(version_id: str, sections: list[dict]) -> bool:
    """Replace a saved version's values with the current ones. False: no such version."""
    with _lock:
        mine = _load()
        for v in mine:
            if v["id"] == version_id:
                v.update(values=snapshot(sections), saved_at=time.time())
                _write(mine)
                return True
        return False


def delete(version_id: str) -> bool:
    with _lock:
        mine = _load()
        kept = [v for v in mine if v["id"] != version_id]
        if len(kept) == len(mine):
            return False
        _write(kept)
        return True
