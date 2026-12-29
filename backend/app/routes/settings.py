"""
Settings — every configurable value of the backend and the Tool Service in one
place, plus the Mistral model lists they are checked against: the platform's,
and one per workspace read with that workspace's key.

A change applies to the whole platform, or — for workspace-level settings
(``app.app_settings.levels``) — to the workspaces named in ``workspace_ids``.
"""

from __future__ import annotations

import logging
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.app_settings import catalog, model_match, tool_service, versions
from app.app_settings.store import get_store
from app.config import settings
from app.model_providers import store as model_providers

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings", tags=["Settings"])

Target = Literal["backend", "tool_service"]


class UpdateRequest(BaseModel):
    backend: dict[str, Any] = {}
    tool_service: dict[str, Any] = {}
    #: Save as these workspaces' own values. None: the platform's values, which
    #: every workspace without its own uses.
    workspace_ids: Optional[list[str]] = None
    #: With no ``workspace_ids``: also drop the values workspaces set for the
    #: same settings, so the change reaches every workspace.
    replace_workspace_values: bool = False


class VersionRequest(BaseModel):
    name: str


class ResetRequest(BaseModel):
    #: None: both services.
    target: Optional[Target] = None
    section: Optional[str] = None
    keys: Optional[list[str]] = None
    #: Drop these workspaces' own values instead of the platform's.
    workspace_ids: Optional[list[str]] = None


def _known_workspaces(ids: list[str]) -> list[str]:
    """``ids`` without repeats, or a 400 that says what is wrong with them."""
    from app.auth import store as auth_store

    if not ids:
        raise HTTPException(status_code=400, detail="Choose at least one workspace")
    known = {w["id"] for w in auth_store.list_workspaces()}
    unknown = [i for i in ids if i not in known]
    if unknown:
        raise HTTPException(status_code=400, detail=f"No such workspace: {', '.join(unknown)}")
    return list(dict.fromkeys(ids))


async def _is_admin(request: Optional[Request]) -> bool:
    """An admin, also one who is signed in to the app as a user in this browser."""
    from app.auth import middleware
    from app.auth.context import current_principal

    principal = current_principal()
    if principal is None or principal.is_admin or request is None:
        return principal is not None and principal.is_admin
    return await middleware._resolve_admin(middleware.cookies(request.scope), principal,
                                           user_known=True) is not None


def _visible_workspaces(admin: bool) -> list[dict]:
    """The workspaces the caller may see values of: all for an admin, else their own."""
    from app.auth import store as auth_store
    from app.auth.context import current_principal

    if admin:
        return [{"id": w["id"], "name": w["name"], "disabled": bool(w.get("disabled"))}
                for w in auth_store.list_workspaces()]
    principal = current_principal()
    if principal is None or not principal.workspace_id:
        return []
    return [{"id": principal.workspace_id, "name": principal.workspace_name or "", "disabled": False}]


def _only_visible(sections: list[dict], workspaces: list[dict]) -> list[dict]:
    visible = {w["id"] for w in workspaces}
    for section in sections:
        for item in section.get("settings", []):
            item["workspace_values"] = {ws: v for ws, v in (item.get("workspace_values") or {}).items()
                                        if ws in visible}
    return sections


def _with_status(sections: list[dict], lists: dict[Optional[str], dict]) -> list[dict]:
    """Say of every model setting whether its model can be called where it is used:
    ``model_status`` for the platform, ``workspace_model_status`` for the workspaces
    that have a list of their own or use another provider's model."""
    from app.agents_runtime.providers import is_external

    for section in sections:
        for item in section.get("settings", []):
            if item.get("type") not in ("model", "model_list"):
                continue
            own = item.get("workspace_values") or {}

            def check(ws, *values) -> dict:
                names = {m for v in values for m in (v if isinstance(v, list) else [v])}
                # A workspace on the platform's list is asked only about other providers' models.
                return {m: catalog.model_status(m, item.get("capability"), lists[ws], ws)
                        for m in names if m and m != "none" and (
                            ws is None or catalog.has_own(ws) or is_external(m))}

            item["model_status"] = check(None, item["value"], *own.values())
            checked = {ws: check(ws, own.get(ws, item["value"])) for ws in lists if ws is not None}
            item["workspace_model_status"] = {ws: found for ws, found in checked.items()
                                              if found or catalog.has_own(ws)}
    return sections


def _catalog_meta(workspace_id: Optional[str] = None) -> dict:
    data = catalog.load(workspace_id)
    return {
        "workspace_id": workspace_id,
        # False: a workspace on the platform's key, which shares its list.
        "own": workspace_id is None or catalog.has_own(workspace_id),
        "fetched_at": data.get("fetched_at"),
        "source": data.get("source"),
        "model_count": len(data.get("models", [])),
        "error": data.get("error"),
        "error_at": data.get("error_at"),
        "refresh_hours": settings.MODEL_CATALOG_REFRESH_HOURS,
    }


async def _payload(admin: Optional[bool] = None) -> dict:
    """Every setting with the platform's value, and the values of the workspaces
    the caller may see beside it."""
    workspaces = await run_in_threadpool(
        _visible_workspaces, await _is_admin(None) if admin is None else admin)
    lists = await run_in_threadpool(
        lambda: {ws: catalog.index_for(ws) for ws in (None, *(w["id"] for w in workspaces))})
    sections = await run_in_threadpool(_with_status, _only_visible(get_store().export()["sections"], workspaces), lists)

    remote: dict = {"reachable": False, "error": None, "url": settings.TOOL_SERVICE_URL}
    try:
        ts = await tool_service.get_settings()
        sections += await run_in_threadpool(
            _with_status, _only_visible(ts.get("sections", []), workspaces), lists)
        remote["reachable"] = True
    except Exception as e:
        remote["error"] = str(e) or type(e).__name__

    pending = any(item.get("restart_pending") for s in sections for item in s["settings"])
    return {
        "sections": sections,
        "workspaces": workspaces,
        "tool_service": remote,
        "catalog": _catalog_meta(),
        "catalogs": [_catalog_meta(w["id"]) for w in workspaces],
        "restart_pending": pending,
    }


@router.get("")
async def get_settings(request: Request):
    return await _payload(await _is_admin(request))


@router.put("")
async def update_settings(body: UpdateRequest):
    changed: dict[str, list[str]] = {"backend": [], "tool_service": []}
    store = get_store()
    targets = (None if body.workspace_ids is None
               else await run_in_threadpool(_known_workspaces, body.workspace_ids))
    everywhere = {"everywhere": True} if body.replace_workspace_values else {}
    # What to put back if the Tool Service half fails, so one save never
    # leaves the two services half-applied.
    previous = store.capture(body.backend)
    try:
        if body.backend:
            changed["backend"] = store.update(body.backend, workspaces=targets, **everywhere)
        if body.tool_service:
            result = await (tool_service.update(body.tool_service, **everywhere) if targets is None
                            else tool_service.update_workspaces(body.tool_service, targets))
            changed["tool_service"] = result.get("changed", [])
    except Exception as e:
        if changed["backend"]:
            store.restore({k: previous[k] for k in changed["backend"]})
        if isinstance(e, ValueError):
            raise HTTPException(status_code=400, detail=str(e))
        raise HTTPException(status_code=502, detail=f"Tool Service: {e}")
    logger.info("Settings updated (%s): %s",
                "platform" if targets is None else f"workspaces {', '.join(targets)}", changed)
    return {"changed": changed, **(await _payload())}


@router.post("/reset")
async def reset_settings(body: ResetRequest):
    reset: dict[str, list[str]] = {"backend": [], "tool_service": []}
    targets = (None if body.workspace_ids is None
               else await run_in_threadpool(_known_workspaces, body.workspace_ids))
    which = {"keys": body.keys, "section": body.section}
    if body.target in (None, "backend"):
        reset["backend"] = (get_store().reset(**which) if targets is None
                            else get_store().reset_workspaces(targets, **which))
    if body.target in (None, "tool_service"):
        try:
            result = await (tool_service.reset(**which) if targets is None
                            else tool_service.reset_workspaces(targets, **which))
            reset["tool_service"] = result.get("reset", [])
        except Exception as e:
            if body.target == "tool_service":
                raise HTTPException(status_code=502, detail=f"Tool Service: {e}")
            logger.warning("Reset skipped the Tool Service: %s", e)
    logger.info("Settings reset to defaults: %s", reset)
    return {"reset": reset, **(await _payload())}


@router.post("/defaults")
async def save_defaults():
    """Make every value changed on the Settings page the default, on both
    services. The Tool Service goes first: when it cannot be reached nothing is
    saved, rather than half of it."""
    try:
        remote = await tool_service.save_defaults()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Nothing was saved. Tool Service: {e}")
    saved = {"backend": get_store().save_defaults(), "tool_service": remote.get("saved", [])}
    logger.info("Settings saved as defaults: %s", saved)
    return {"saved": saved, **(await _payload())}


@router.delete("/defaults")
async def clear_defaults():
    """Forget the saved defaults on both services: .env, else built-in, applies."""
    try:
        remote = await tool_service.clear_defaults()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Nothing was removed. Tool Service: {e}")
    cleared = {"backend": get_store().clear_defaults(), "tool_service": remote.get("cleared", [])}
    logger.info("Saved defaults removed: %s", cleared)
    return {"cleared": cleared, **(await _payload())}


async def _all_sections() -> list[dict]:
    """Both services' settings. A version covers both, so both must answer."""
    try:
        remote = await tool_service.get_settings()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Versions need the Tool Service: {e}")
    return get_store().export()["sections"] + remote.get("sections", [])


def _own_version(version_id: str) -> None:
    if versions.is_builtin(version_id):
        raise HTTPException(status_code=400, detail="Built-in versions cannot be changed")


@router.get("/versions")
async def list_versions():
    return {"versions": versions.describe(await _all_sections())}


@router.post("/versions")
async def create_version(body: VersionRequest):
    """Save the current settings of both services under a name."""
    sections = await _all_sections()
    try:
        created = versions.create(body.name, sections)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"id": created["id"], "versions": versions.describe(sections)}


@router.put("/versions/{version_id}")
async def overwrite_version(version_id: str):
    """Replace a saved version's values with the current settings."""
    _own_version(version_id)
    sections = await _all_sections()
    if not versions.overwrite(version_id, sections):
        raise HTTPException(status_code=404, detail="No such version")
    return {"versions": versions.describe(sections)}


@router.delete("/versions/{version_id}")
async def delete_version(version_id: str):
    """Forget a saved version. The settings in effect do not change."""
    _own_version(version_id)
    if not versions.delete(version_id):
        raise HTTPException(status_code=404, detail="No such version")
    return {"deleted": version_id}


@router.post("/versions/{version_id}/apply")
async def apply_version(version_id: str):
    """Make a version the whole configuration. The Tool Service goes first: when
    it cannot be reached nothing changes on either side."""
    version = versions.get(version_id)
    if version is None:
        raise HTTPException(status_code=404, detail="No such version")
    try:
        remote = await tool_service.apply_version(version["values"].get("tool_service", {}))
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Nothing was changed. Tool Service: {e}")
    changed, skipped = get_store().apply_version(version["values"].get("backend", {}))
    result = {"changed": {"backend": changed, "tool_service": remote.get("changed", [])},
              "skipped": skipped + remote.get("skipped", [])}
    logger.info("Settings version '%s' applied: %s", version["name"], result)
    return {**result, **(await _payload())}


class ModelsRequest(BaseModel):
    #: None: the platform's list and every workspace's.
    workspace_ids: Optional[list[str]] = None


class MatchRequest(ModelsRequest):
    #: False: only say what would change.
    apply: bool = False


@router.get("/models/catalog")
async def model_catalog(request: Request, workspace_id: Optional[str] = None):
    """The model list of a workspace; without one, the caller's own, else the platform's."""
    from app.auth.context import current_workspace_id

    ws = workspace_id or current_workspace_id()
    if workspace_id:
        visible = await run_in_threadpool(_visible_workspaces, await _is_admin(request))
        if workspace_id not in {w["id"] for w in visible}:
            raise HTTPException(status_code=404, detail="No such workspace")
    others = await run_in_threadpool(model_providers.cards, ws)
    return {**_catalog_meta(ws), "models": [*catalog.load(ws).get("models", []), *others]}


@router.post("/models/refresh")
async def refresh_models(body: Optional[ModelsRequest] = None):
    """Read the model lists again, each with its workspace's own key, and review
    every configured model against them."""
    ids = body.workspace_ids if body else None
    if ids is not None:
        ids = await run_in_threadpool(_known_workspaces, ids)
    try:
        report = await catalog.refresh(ids)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Could not read models from Mistral: {e}")
    return {"report": report}


@router.post("/models/match")
async def match_models(body: MatchRequest):
    """For every model setting whose model is missing from, or unsuited on, the list
    it is called with: the closest model that list has. ``apply`` saves them."""
    ids = body.workspace_ids
    if ids is not None:
        ids = await run_in_threadpool(_known_workspaces, ids)
    scopes = [s for s in await run_in_threadpool(model_match.scopes)
              if ids is None or s["id"] in ids]
    changes, unmatched = model_match.plan(
        await model_match.configured(), scopes, {"unknown", "retired", "deprecated", "incapable"})
    failed: list[dict] = []
    if body.apply:
        failed = await model_match.apply(changes)
        logger.info("Model settings matched to the model lists: %d changed, %d failed",
                    len(changes) - len(failed), len(failed))
    return {"changes": changes, "unmatched": unmatched, "failed": failed, "applied": body.apply}


@router.get("/public")
async def public_config(request: Request, platform: bool = False):
    """What the UI reads — model pickers, defaults, the model list and the
    frontend's own settings. Small, and safe to poll.

    Open to everyone (the sign-in page needs it). A signed-in user gets the
    values of the workspace they are in; ``platform`` asks for the platform's.
    """
    from app.auth import config as auth_config, middleware
    from app.auth.context import use_principal

    user = None
    if not platform:
        user = await middleware.resolve(
            "user", middleware.cookies(request.scope).get(auth_config.USER_COOKIE))
    with use_principal(user):
        return _public_config()


def _public_config() -> dict:
    from app.app_settings.registry import UI_KEYS
    from app.auth.context import current_workspace_id

    def label(model: str) -> str:
        from app.agents_runtime import providers

        provider, bare = providers.split_model(model)
        if provider != "mistral":
            row = model_providers.connection(provider)
            card = next((m for m in row["models"] if m["id"] == bare), {}) if row else {}
            return f"{row['name'] if row else provider.title()}: {card.get('name') or bare}"
        latest = model.endswith("-latest")
        pretty = model.removesuffix("-latest").replace("-", " ").title()
        return f"{pretty} (latest)" if latest else pretty

    store = get_store()
    # Other providers' entries only when this workspace can use them.
    from app.agents_runtime import providers

    choices = providers.usable_choices(settings.agent_model_choices)
    # Every model the account can call, so any dropdown can offer any model.
    models = [
        {
            "id": m["id"],
            "name": m.get("name"),
            "provider": m.get("provider"),
            "provider_name": m.get("provider_name"),
            "aliases": m.get("aliases") or [],
            "max_context_length": m.get("max_context_length"),
            "deprecation": m.get("deprecation"),
            "capabilities": {k: v for k, v in (m.get("capabilities") or {}).items() if v},
        }
        for m in [*catalog.load().get("models", []), *model_providers.cards()]
    ]
    return {
        "models": {
            "default_agent_model": settings.DEFAULT_AGENT_MODEL,
            "chat_default_model": settings.CHAT_DEFAULT_MODEL,
            "orchestrator_model": settings.MISTRAL_ORCHESTRATOR_MODEL,
            "tiers": {
                "large": settings.AGENT_MODEL_LARGE,
                "medium": settings.AGENT_MODEL_MEDIUM,
                "small": settings.AGENT_MODEL_SMALL,
            },
            "choices": [{"value": m, "label": label(m)} for m in choices],
            "providers": providers.describe(),
            "catalog": models,
        },
        "ui": {key: store.effective(key) for key in UI_KEYS},
        # Backend features the interface offers only when they are on.
        "features": {"http_connectors": bool(getattr(settings, "HTTP_CONNECTORS_ENABLED", False))},
        "catalog": _catalog_meta(current_workspace_id()),
    }
