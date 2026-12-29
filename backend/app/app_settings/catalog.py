"""
The Mistral model lists — read live from Mistral's ``GET /v1/models``.

That endpoint is the authoritative list of what a key can call: ids, aliases,
capabilities, context length, default temperature and deprecation (with the
replacement Mistral names). Keys see different lists — a workspace may be on
another Mistral account or environment — so there is one list per workspace,
read with that workspace's own key and base URL, and the platform's, read with
``MISTRAL_API_KEY``. A workspace that uses the platform's key at the platform's
URL shares the platform's list. All are cached in ``model_catalog.json`` so the
app works offline and between refreshes.

Code working for a workspace gets that workspace's list from :func:`load` and
:func:`index` without asking for it, like ``settings.X``.

After every refresh :func:`review` checks each configured model — backend and
Tool Service, the platform's and what every workspace uses — against the list
it will be called with. With AUTO_UPGRADE_DEPRECATED_MODELS on, a deprecated
model is switched to its replacement; with AUTO_MATCH_MODELS on, a model the
list does not have is replaced by the closest one it has (``model_match``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

import httpx

from app.app_settings.core import _replace
from app.config import settings

logger = logging.getLogger(__name__)

_PATH = Path(__file__).resolve().parents[2] / "model_catalog.json"
_lock = asyncio.Lock()

#: Capability a setting asks for → the catalog flag that satisfies it.
_CAPABILITY_FLAG = {
    "chat": "completion_chat",
    "function_calling": "function_calling",
    "moderation": "moderation",
    "ocr": "ocr",
    "vision": "vision",
    "reasoning": "reasoning",
    "transcription": "audio_transcription",
    "audio": "audio",
}

#: "The caller's workspace" — None is the platform.
_CALLER: Any = object()


def _path() -> Path:
    return Path(os.environ.get("MODEL_CATALOG_PATH") or _PATH)


def _normalise(card: dict) -> dict:
    caps = card.get("capabilities") or {}
    return {
        "id": card.get("id"),
        "name": card.get("name") or None,
        "description": card.get("description") or None,
        "type": card.get("type") or "base",
        "owned_by": card.get("owned_by"),
        "created": card.get("created"),
        "max_context_length": card.get("max_context_length"),
        "aliases": list(card.get("aliases") or []),
        "deprecation": card.get("deprecation"),
        "deprecation_replacement_model": card.get("deprecation_replacement_model"),
        "default_model_temperature": card.get("default_model_temperature"),
        "capabilities": {k: bool(v) for k, v in caps.items() if isinstance(v, bool)},
    }


def _empty() -> dict:
    return {"fetched_at": None, "source": None, "models": [], "error": None}


_cache: dict[str, Any] = {"stamp": None, "data": None}


def _file() -> dict:
    """Everything cached: the platform's list, and ``workspaces``. Do not change it in place."""
    path = _path()
    try:
        stat = path.stat()
        stamp = (str(path), stat.st_mtime_ns, stat.st_size)
        if _cache["stamp"] == stamp:
            return _cache["data"]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return _empty()
    _cache.update(stamp=stamp, data=data)
    return data


def _caller() -> Optional[str]:
    from app.auth.context import current_workspace_id

    return current_workspace_id()


def _entry(workspace_id: Optional[str]) -> Optional[dict]:
    entries = _file().get("workspaces")
    entry = entries.get(workspace_id) if workspace_id and isinstance(entries, dict) else None
    return entry if isinstance(entry, dict) else None


def has_own(workspace_id: Optional[str]) -> bool:
    """The workspace's list was read with its own key; otherwise it uses the platform's."""
    entry = _entry(workspace_id)
    return entry is not None and not entry.get("shared")


def load(workspace_id: Optional[str] = _CALLER) -> dict:
    """A workspace's cached list — by default the caller's; None: the platform's.

    A workspace whose own list was never asked for gets the platform's. One
    whose refresh failed gets what was last read, or no models: then nothing is
    known about its key, and nothing is claimed.
    """
    ws = _caller() if workspace_id is _CALLER else workspace_id
    if has_own(ws):
        return {**_empty(), **_entry(ws)}
    return {k: v for k, v in _file().items() if k != "workspaces"}


def _save(data: dict) -> None:
    """Replace the platform's list; workspaces keep theirs unless ``data`` has some."""
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"workspaces": _file().get("workspaces") or {}, **data}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _replace(tmp, path)


def forget(workspace_id: str) -> None:
    """Drop a deleted workspace's list."""
    data = _file()
    if workspace_id in (data.get("workspaces") or {}):
        _save({**data, "workspaces": {k: v for k, v in data["workspaces"].items()
                                      if k != workspace_id}})


def index(catalog: Optional[dict] = None) -> dict[str, dict]:
    """Every id *and* alias → its card."""
    catalog = catalog or load()
    out: dict[str, dict] = {}
    for card in catalog.get("models", []):
        if card.get("id"):
            out.setdefault(card["id"], card)
        for alias in card.get("aliases") or []:
            out.setdefault(alias, card)
    return out


def index_for(workspace_id: Optional[str] = _CALLER) -> dict[str, dict]:
    """:func:`index` of a workspace's list, with the models of its other providers."""
    from app.model_providers import store as model_providers

    ws = _caller() if workspace_id is _CALLER else workspace_id
    out = index(load(ws))
    out.update((card["id"], card) for card in model_providers.cards(ws))
    return out


def is_read(idx: dict[str, dict]) -> bool:
    """The index has Mistral's list, not only models of other providers."""
    return any(not card.get("provider") for card in idx.values())


def _parse_date(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def model_status(model: str, capability: Optional[str] = None,
                 idx: Optional[dict] = None, workspace_id: Optional[str] = _CALLER) -> dict:
    """ok | unknown | deprecated | retired | incapable | unavailable — plus a message.

    ``unavailable``: another provider's model that ``workspace_id`` cannot use.
    """
    from app.agents_runtime.providers import is_external
    from app.model_providers import store as model_providers

    ws = _caller() if workspace_id is _CALLER else workspace_id
    idx = idx if idx is not None else index_for(ws)
    if is_external(model):
        if model not in idx:
            why = model_providers.why_not(model, ws)
            return ({"status": "unavailable", "message": why} if why else
                    {"status": "unchecked", "message": "Called with a key from the vault"})
        if not supports(idx[model], capability):
            return {"status": "incapable",
                    "message": f"'{model}' does not support {(capability or '').replace('_', ' ')}"}
        return {"status": "ok", "message": ""}
    if not is_read(idx):
        return {"status": "unchecked", "message": "The model list has not been read yet"}
    card = idx.get(model)
    if card is None:
        return {"status": "unknown",
                "message": f"'{model}' is not on this key's model list"}
    replacement = card.get("deprecation_replacement_model")
    when = _parse_date(card.get("deprecation"))
    if when is not None:
        retired = when <= datetime.now(timezone.utc)
        return {
            "status": "retired" if retired else "deprecated",
            "deprecation": card.get("deprecation"),
            "replacement": replacement,
            "message": (f"'{model}' {'was retired' if retired else 'is deprecated, retiring'} "
                        f"on {when.date().isoformat()}"
                        + (f" — Mistral recommends '{replacement}'" if replacement else "")),
        }
    if not supports(card, capability):
        return {"status": "incapable",
                "message": f"'{model}' does not support {(capability or '').replace('_', ' ')}"}
    return {"status": "ok", "message": ""}


def supports(card: dict, capability: Optional[str]) -> bool:
    if capability == "embedding":  # Mistral marks embedding models by name only
        return any("embed" in str(n) for n in (card.get("id"), *(card.get("aliases") or [])))
    flag = _CAPABILITY_FLAG.get(capability or "")
    return not flag or bool((card.get("capabilities") or {}).get(flag))


async def fetch(key: str, base_url: str) -> dict:
    """Read /v1/models with ``key``. Raises on failure."""
    url = f"{base_url.rstrip('/')}/v1/models"
    async with httpx.AsyncClient(timeout=30.0) as http:
        resp = await http.get(url, headers={"Authorization": f"Bearer {key}"})
    if resp.status_code != 200:
        raise RuntimeError(f"Mistral returned {resp.status_code}: {resp.text[:300]}")
    cards = resp.json().get("data") or []
    models = sorted((_normalise(c) for c in cards if c.get("id")), key=lambda c: c["id"])
    return {"fetched_at": time.time(), "source": url, "models": models, "error": None}


def workspaces() -> list[dict]:
    """Every enabled workspace, or none where there are no accounts (scripts, tests)."""
    from app.auth import store as auth_store

    try:
        return [w for w in auth_store.list_workspaces() if not w.get("disabled")]
    except Exception as e:  # noqa: BLE001 — the platform's own list must still refresh
        logger.warning("Workspaces could not be listed for the model lists: %s", e)
        return []


def _targets(workspace_ids: Optional[Iterable[str]]) -> list[dict]:
    """Whose lists to read and with what: the platform's (id None) and workspaces'."""
    from app.auth import store as auth_store
    from app.auth.mistral_keys import platform_base_url

    key = settings.MISTRAL_API_KEY
    platform = {"id": None, "name": "Platform", "base": platform_base_url(),
                "key": None if key == "your_mistral_api_key_here" else key or None}
    wanted = None if workspace_ids is None else set(workspace_ids)
    out = []
    for w in workspaces():
        if wanted is None or w["id"] in wanted:
            out.append({"id": w["id"], "name": w["name"], "key": auth_store.workspace_key(w["id"]),
                        "base": auth_store.workspace_base_url(w["id"])})
    for t in out:
        t["shared"] = bool(t["key"]) and (t["key"], t["base"]) == (platform["key"], platform["base"])
    if wanted is None or any(t["shared"] for t in out):
        out.insert(0, platform)
    return out


async def refresh(workspace_ids: Optional[Iterable[str]] = None) -> dict:
    """Read the platform's list and every workspace's — or only those of
    ``workspace_ids`` — save them, then review the models they are used for.

    One key that fails does not stop the others: its row in ``lists`` says why,
    and what was read before stays. Raises only when every list failed.
    """
    async with _lock:
        targets = await asyncio.to_thread(_targets, workspace_ids)
        wanted = {(t["key"], t["base"]) for t in targets if t["key"]}
        answers = dict(zip(wanted, await asyncio.gather(
            *(fetch(*pair) for pair in wanted), return_exceptions=True)))

        before = _file()
        data = {**before, "workspaces": dict(before.get("workspaces") or {})}
        lists, read = [], set()
        for t in targets:
            ws = t["id"]
            old = load(ws) if ws is None or has_own(ws) else _empty()
            answer = answers.get((t["key"], t["base"])) if t["key"] else RuntimeError(
                "MISTRAL_API_KEY is not set" if ws is None else "This workspace has no working Mistral key")
            if isinstance(answer, BaseException):
                error = str(answer) or type(answer).__name__
                new = {**old, "error": error, "error_at": time.time()}
                logger.warning("Model list of %s not read: %s", t["name"], error)
            else:
                new, error = answer, None
                read.add(ws)
            if ws is None:
                data.update(new)
            else:
                data["workspaces"][ws] = {"shared": True} if t.get("shared") else new
            ids, was = {m["id"] for m in new["models"]}, {m["id"] for m in old["models"]}
            known = bool(was) and not error
            lists.append({"workspace_id": ws, "name": t["name"], "shared": bool(t.get("shared")),
                          "model_count": len(ids), "error": error,
                          "added": sorted(ids - was) if known else [],
                          "removed": sorted(was - ids) if known else []})
        _save(data)
        if lists and not read:
            raise RuntimeError(lists[0]["error"])
        report = await review(apply=settings.AUTO_UPGRADE_DEPRECATED_MODELS,
                              match=settings.AUTO_MATCH_MODELS, only=read)
        report["lists"] = lists
        logger.info("Model lists read: %d of %d, %d issue(s), %d model setting(s) changed",
                    len(read), len(lists), len(report["issues"]), len(report["upgraded"]))
        return report


async def review(apply: bool = False, match: bool = False,
                 only: Optional[set[Optional[str]]] = None) -> dict:
    """Check every configured model against the list it is called with.

    ``apply``: switch deprecated models to their replacement. ``match``: replace
    models a list does not have. ``only``: change nothing outside these scopes
    (workspace ids; None is the platform) — the ones whose list was just read.
    """
    from app.app_settings import model_match

    items = await model_match.configured()
    scopes = await asyncio.to_thread(model_match.scopes)
    upgraded: list[dict] = []
    if apply or match:
        # A deprecated model still answers, so only Mistral's own replacement will do.
        changes, _ = model_match.plan(
            items, [s for s in scopes if only is None or s["id"] in only],
            {"unknown", "retired"} if match else set(),
            replacement_only={"deprecated", "retired"} if apply else set())
        failed = await model_match.apply(changes)
        upgraded = [c for c in changes if c not in failed]
        if upgraded:
            items = await model_match.configured()
    return {"issues": model_match.issues(items, scopes), "upgraded": upgraded}


def is_stale(data: Optional[dict] = None) -> bool:
    hours = float(settings.MODEL_CATALOG_REFRESH_HOURS or 0)
    if hours <= 0:
        return False
    fetched = (load() if data is None else data).get("fetched_at")
    return not fetched or (time.time() - float(fetched)) > hours * 3600


def _any_stale() -> bool:
    """The platform's list, or any workspace's, is old or was never read."""
    if float(settings.MODEL_CATALOG_REFRESH_HOURS or 0) <= 0:
        return False
    return is_stale(load(None)) or any(
        _entry(w["id"]) is None or (has_own(w["id"]) and is_stale(load(w["id"])))
        for w in workspaces())


async def refresh_loop() -> None:
    """Background task: refresh whenever a cached list goes stale."""
    while True:
        try:
            if await asyncio.to_thread(_any_stale):
                await refresh()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Model list refresh failed: %s", e)
        # Re-check hourly, so a changed interval applies without a restart.
        await asyncio.sleep(3600)


async def refresh_workspace(workspace_id: str) -> None:
    """After a workspace is created, or its key or base URL changes. Never raises."""
    try:
        await refresh([workspace_id])
    except Exception as e:  # noqa: BLE001 — the background refresh tries again
        logger.warning("Model list of workspace %s not read: %s", workspace_id, e)
