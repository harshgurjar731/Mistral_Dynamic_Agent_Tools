"""
Fitting the model settings to a model list.

Each scope — the platform, and every workspace — calls Mistral with its own key,
and keys can call different models. For each model setting on both services this
finds what a scope would use and checks it against that scope's list. Where the
model is missing, retired, deprecated or unsuited, it picks the closest model
the list does have:

1. the replacement Mistral names for a deprecated model,
2. the same family (``mistral-medium-…``), the ``-latest`` name first,
3. the nearest size, general models before specialised ones.

A setting that works is never touched, and a fallback never becomes the model it
is the fallback of. The embedding model is only reported: changing it makes
everything already embedded unfindable until it is embedded again.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, Optional

from app.app_settings import catalog, tool_service
from app.app_settings.core import excluded_model

logger = logging.getLogger(__name__)

#: A fallback setting → the setting it backs up. Routes follow their names.
_PRIMARY = {"ORCHESTRATOR_FALLBACK_MODEL": "MISTRAL_ORCHESTRATOR_MODEL",
            "AGENT_FALLBACK_MODEL": "DEFAULT_AGENT_MODEL"}

_SIZES = ("large", "medium", "small", "mini")
#: Which size to try next when a list has none of the wanted one.
_NEAREST = {"large": ("large", "medium", "small", "mini"),
            "medium": ("medium", "large", "small", "mini"),
            "small": ("small", "medium", "mini", "large"),
            "mini": ("mini", "small", "medium", "large")}
_REPLACEMENT = "Mistral's replacement"
#: Chat-capable, but made for something else.
_SPECIALISED = re.compile(r"^(codestral|devstral|mistral-code|mistral-vibe|labs-|voxtral|mistral-ocr)")


def scopes() -> list[dict]:
    """The platform and every enabled workspace. Reads the database."""
    return [{"id": None, "name": "Platform"},
            *({"id": w["id"], "name": w["name"]} for w in catalog.workspaces())]


async def configured() -> list[dict]:
    """Every model setting of both services, as the settings store describes it."""
    from app.app_settings.store import get_store

    store = get_store()
    items = [store.describe(k) for k, d in store.defs.items() if d.type in ("model", "model_list")]
    try:
        remote = await tool_service.get_settings()
        items += [i for s in remote.get("sections", []) for i in s.get("settings", [])
                  if i.get("type") in ("model", "model_list")]
    except Exception as e:  # noqa: BLE001 — the backend's own are still worth checking
        logger.info("Tool Service models not checked: %s", e)
    for item in items:
        item.setdefault("target", "tool_service")
    return items


def _uses(item: dict, workspace_id: Optional[str]) -> tuple[bool, Any]:
    """(checked in this scope, the value used there)."""
    from app.agents_runtime.providers import is_external

    if workspace_id is None:
        return True, item.get("value")
    own = item.get("workspace_values") or {}
    if workspace_id in own:
        return True, own[workspace_id]
    # Inherited: the platform's check covers it, unless the workspace has its own list
    # or the model is another provider's, which each workspace has or not.
    value = item.get("value")
    return item.get("scope") == "workspace" and (
        catalog.has_own(workspace_id) or any(is_external(n) for n in _names(value))), value


def _names(value: Any) -> list[str]:
    return [v for v in (value if isinstance(value, list) else [value]) if v and v != "none"]


def _row(item: dict, scope: dict) -> dict:
    row = {"target": item["target"], "key": item["key"],
           "label": f"{item['group']}: {item['label']}" if item.get("group")
           else item.get("label") or item["key"]}
    if scope["id"]:
        row.update(workspace_id=scope["id"], workspace_name=scope["name"])
    return row


def issues(items: list[dict], for_scopes: Iterable[dict]) -> list[dict]:
    """Every model that is not available, current and suited where it is used."""
    out = []
    for scope in for_scopes:
        idx = catalog.index_for(scope["id"])
        for item in items:
            checked, value = _uses(item, scope["id"])
            for name in _names(value) if checked else ():
                status = catalog.model_status(name, item.get("capability"), idx, scope["id"])
                if status["status"] not in ("ok", "unchecked"):
                    out.append({**_row(item, scope), "model": name, **status})
    return out


# ── Choosing ────────────────────────────────────────────────────────────────

def _size(name: str) -> Optional[str]:
    if name.startswith("ministral"):
        return "mini"
    return next((s for s in _SIZES[:3] if s in name), None)


def _family(name: str) -> str:
    """``mistral-medium-2604`` and ``mistral-medium-latest`` → ``mistral-medium``."""
    return re.sub(r"(-(latest|v?\d+([.-]\d+)*))+$", "", name)


def _same(a: Optional[str], b: Optional[str], idx: dict[str, dict]) -> bool:
    """Two names of one model."""
    if not a or not b or a == b:
        return bool(a) and a == b
    card = idx.get(a)
    return bool(card) and (b == card["id"] or b in (card.get("aliases") or []))


def _allowed(card: dict, item: dict) -> bool:
    refused = item.get("exclude_models") or ()
    # Only a person moves a setting to another provider: it costs elsewhere.
    return (not card.get("deprecation") and not card.get("provider") and catalog.supports(card, item.get("capability"))
            and not any(excluded_model(n, refused) for n in (card["id"], *(card.get("aliases") or []))))


def choose(item: dict, current: str, idx: dict[str, dict],
           avoid: Optional[str] = None) -> tuple[Optional[str], str]:
    """(the closest model on the list, why it was picked); (None, why not)."""
    replacement = (idx.get(current) or {}).get("deprecation_replacement_model")
    if replacement in idx and _allowed(idx[replacement], item) and not _same(replacement, avoid, idx):
        return replacement, _REPLACEMENT
    family = _family(current)
    size = _size(current) or _size(item["key"].lower()) or "medium"

    def rank(name: str) -> tuple:
        own_size = _size(name)
        return (_family(name) != family,
                bool(_SPECIALISED.match(name)),
                _NEAREST[size].index(own_size) if own_size else len(_SIZES),
                not name.endswith("-latest"),
                not (idx[name].get("capabilities") or {}).get("reasoning"),
                len(name), name)

    names = [m for m, card in idx.items() if _allowed(card, item) and not _same(m, avoid, idx)]
    if not names:
        return None, ("No second model on this list can do this" if avoid
                      else "No model on this list can do this")
    best = min(names, key=rank)
    if _family(best) == family:
        return best, "Same model family"
    return best, "Closest model on the list"


def _primary_of(key: str) -> Optional[str]:
    if key in _PRIMARY:
        return _PRIMARY[key]
    return f"{key.removesuffix('_FALLBACK')}_MODEL" if key.endswith("_FALLBACK") else None


def plan(items: list[dict], for_scopes: Iterable[dict], statuses: set[str],
         replacement_only: Iterable[str] = ()) -> tuple[list[dict], list[dict]]:
    """What to change so that no model setting has one of ``statuses``:
    (changes, settings with a problem and no model to change to). A model with a
    status in ``replacement_only`` changes only to the one Mistral names for it.

    The platform comes first, and its changes count when workspaces are checked:
    one that follows the platform may need nothing of its own.
    """
    changes: list[dict] = []
    unmatched: list[dict] = []
    platform: dict[tuple[str, str], Any] = {}
    # A model before its fallback, so the fallback can stay different from it.
    items = sorted(items, key=lambda i: _primary_of(i["key"]) is not None)
    for scope in sorted(for_scopes, key=lambda s: s["id"] is not None):
        ws = scope["id"]
        idx = catalog.index_for(ws)
        if not any(catalog.supports(c, "chat") for c in idx.values() if not c.get("provider")):
            continue  # never read, or an answer too odd to act on
        chosen: dict[tuple[str, str], Any] = {}
        for item in items:
            at = (item["target"], item["key"])
            own = item.get("workspace_values") or {}
            checked, value = _uses(item, ws)
            if at in platform and ws not in own:
                value = platform[at]
            chosen[at] = value
            if not checked:
                continue
            bad = {n: catalog.model_status(n, item.get("capability"), idx, ws) for n in _names(value)}
            named = {n: st for n, st in bad.items() if st["status"] in replacement_only}
            closed = next((st for st in bad.values() if st["status"] == "unavailable"), None)
            if closed and statuses:
                unmatched.append({**_row(item, scope), "from": value, "message": closed["message"].rstrip("."),
                                  "reason": "Give it access to that provider, or choose another model"})
            bad = {n: st for n, st in bad.items() if st["status"] in statuses}
            avoid = chosen.get((item["target"], _primary_of(item["key"]) or ""))
            collides = (not bad and isinstance(value, str) and _same(value, avoid, idx)
                        and any(c["target"] == item["target"] and c.get("workspace_id") == ws
                                and c["key"] == _primary_of(item["key"]) for c in changes))
            row = _row(item, scope)
            if not bad and named and isinstance(value, str):
                new, reason = choose(item, value, idx, avoid)
                if reason != _REPLACEMENT:
                    continue
                bad = named
            if not bad and not collides:
                continue
            if item.get("capability") == "embedding" or not item.get("editable", True):
                unmatched.append({**row, "from": value, "message": next(iter(bad.values()))["message"],
                                  "reason": "Choose it yourself: a new embedding model needs "
                                            "everything to be embedded again"})
                continue
            if isinstance(value, list):
                new, reason = _fit_list(item, value, bad, idx)
            else:
                new, reason = choose(item, value, idx, avoid)
                if new is None and item.get("allow_none"):
                    new, reason = "none", "No second model on this list"
            message = (next(iter(bad.values()))["message"] if bad
                       else f"'{value}' is now the main model here too")
            if new is None:
                unmatched.append({**row, "from": value, "message": message, "reason": reason})
                continue
            chosen[at] = new
            if ws is None:
                platform[at] = new
            changes.append({**row, "from": value, "model": new, "message": message, "reason": reason})
    return changes, unmatched


def _fit_list(item: dict, value: list[str], bad: dict[str, dict],
              idx: dict[str, dict]) -> tuple[Optional[list[str]], str]:
    """The list without what is missing; its stand-ins only where nothing like them is left."""
    kept = [n for n in value if n not in bad]
    for name in bad:
        new, _ = choose(item, name, idx)
        if new and not any(_same(new, k, idx) for k in kept):
            kept.append(new)
    return (kept, "Models that cannot be used are taken off") if kept else (
        None, "No model on this list can do this")


async def apply(changes: list[dict]) -> list[dict]:
    """Save ``changes``, the platform's first. Returns the ones that could not be
    saved, each with its ``error`` (the Tool Service may be down)."""
    from app.app_settings.store import get_store

    groups: dict[tuple[Optional[str], str], list[dict]] = {}
    for change in changes:
        groups.setdefault((change.get("workspace_id"), change["target"]), []).append(change)
    failed: list[dict] = []
    for (ws, target), rows in sorted(groups.items(), key=lambda g: g[0][0] or ""):
        values = {r["key"]: r["model"] for r in rows}
        try:
            if target == "backend":
                get_store().update(values, workspaces=[ws] if ws else None)
            elif ws:
                await tool_service.update_workspaces(values, [ws])
            else:
                await tool_service.update(values)
        except Exception as e:  # noqa: BLE001 — the other scopes' changes still stand
            logger.warning("Models not saved for %s on %s: %s", ws or "the platform", target, e)
            for row in rows:
                row["error"] = str(e) or type(e).__name__
            failed += rows
    return failed
