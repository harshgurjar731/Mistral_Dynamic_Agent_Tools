"""
Models from other providers: connect one, choose its models, and choose the
workspaces that get them (``app.model_providers``).

Changes are for platform admins (``app.auth.permissions``). Anyone signed in can
read what their own workspace can use; keys are never returned, and only an
admin sees where a connection points.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.model_providers import adapter, approval, kinds, store
from app.model_providers.kinds import ProviderError
from app.routes.settings import _is_admin, _known_workspaces, _visible_workspaces

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings/providers", tags=["Settings"])


class ModelBody(BaseModel):
    id: str = Field(..., max_length=200)
    name: Optional[str] = None
    description: Optional[str] = None
    max_context_length: Optional[int] = None
    max_output: Optional[int] = None
    capabilities: dict[str, bool] = {}
    source: str = "manual"


class Access(BaseModel):
    """What a provider is reached with. ``provider_id``: a saved connection, whose
    stored key is used when ``key`` is empty and the address is the same."""

    provider_id: Optional[str] = None
    kind: str = ""
    base_url: str = Field("", max_length=500)
    key: str = Field("", max_length=1000)


class TestBody(Access):
    model: str = Field(..., max_length=200)


class CreateBody(BaseModel):
    kind: str
    name: str
    base_url: str = Field("", max_length=500)
    key: str = Field("", max_length=1000)
    models: list[ModelBody]
    all_workspaces: bool = False
    workspace_ids: list[str] = []
    #: Also add the models to the "Approved models" rule.
    approve_for_agents: bool = False


class UpdateBody(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = Field(None, max_length=500)
    key: Optional[str] = Field(None, max_length=1000)
    models: Optional[list[ModelBody]] = None
    all_workspaces: Optional[bool] = None
    workspace_ids: Optional[list[str]] = None
    enabled: Optional[bool] = None
    approve_for_agents: bool = False


def _bad(e: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


def _audit(action: str, row: dict, detail: Optional[dict] = None) -> None:
    from app.auth import store as auth_store
    from app.auth.context import current_principal

    auth_store.audit(f"settings.{action}", actor=current_principal(), target_type="model_provider",
                     target_id=row["id"], detail={"name": row["name"], "provider": row["kind"], **(detail or {})})


def _view(row: dict, admin: bool) -> dict:
    out = {k: row[k] for k in ("id", "slug", "kind", "name", "models", "enabled", "checked_at")}
    out["kind_name"] = kinds.BY_ID.get(row["kind"], {}).get("name") or row["kind"]
    if admin:
        out.update({k: row[k] for k in ("base_url", "key_hint", "all_workspaces", "workspace_ids", "error")})
        out["has_key"] = bool(row["key_ciphertext"])
        out["unapproved"] = approval.unapproved(row)
    return out


def _approve(row: dict) -> None:
    added = approval.approve(row)
    if added:
        _audit("model_provider_approve", row, {"models": added})


def _access(body: Access) -> tuple[str, str, str]:
    """(kind, base URL, key) of a draft or a saved connection."""
    row = store.get(body.provider_id) if body.provider_id else None
    if body.provider_id and row is None:
        raise HTTPException(status_code=404, detail="No such provider")
    kind = row["kind"] if row else body.kind
    if kind not in kinds.BY_ID:
        raise ProviderError("Choose a provider.")
    url = kinds.normalise_base_url(kind, body.base_url or (row["base_url"] if row else ""))
    if kinds.BY_ID[kind]["key"] == "none":
        return kind, url, ""
    key = body.key.strip()
    if row and not key and row["key_ciphertext"]:
        if url != row["base_url"]:
            raise ProviderError("Enter the API key again to use another base URL.")
        key = store.key_of(row)
    if not key and kinds.BY_ID[kind]["key"] == "required":
        raise ProviderError("Enter the API key.")
    if not key.isascii() or any(c.isspace() for c in key):
        raise ProviderError("That does not look like an API key.")
    return kind, url, key


@router.get("")
async def list_providers(request: Request):
    """The connections, for an admin; else the ones the caller's workspace can use."""
    admin = await _is_admin(request)
    rows = await run_in_threadpool(store.rows if admin else store.connected)
    workspaces = await run_in_threadpool(_visible_workspaces, admin)
    providers = await run_in_threadpool(lambda: [_view(r, admin) for r in rows])
    rule = await run_in_threadpool(approval.rule_name) if admin else None
    return {"kinds": kinds.KINDS, "providers": providers, "workspaces": workspaces, "approval_rule": rule}


@router.get("/google-identity")
async def google_identity():
    """The service account of the VM this runs on, which Google Cloud models are called as."""
    return await run_in_threadpool(kinds.google_identity)


@router.post("/models")
async def discover_models(body: Access):
    """The chat models a key can call, with what the provider says about each."""
    try:
        kind, url, key = await run_in_threadpool(_access, body)
        models = await kinds.list_models(kind, url, key)
    except (ProviderError, store.ProviderUnavailable) as e:
        raise _bad(e)
    # Azure lists what could be deployed, not what is.
    return {"models": [] if kind == "azure" else models, "base_url": url}


@router.post("/test")
async def test_model(body: TestBody):
    """Send one short message to a model (the provider may charge for it)."""
    try:
        kind, url, key = await run_in_threadpool(_access, body)
    except (ProviderError, store.ProviderUnavailable) as e:
        raise _bad(e)
    target = adapter.Target(slug=kind, kind=kind, base_url=url, key=key, model=body.model.strip(),
                            label=kinds.BY_ID[kind]["name"])
    call = httpx.Request("POST", "https://local/v1/chat/completions", json={
        "model": target.name, "max_tokens": 2000,
        "messages": [{"role": "user", "content": "Reply with the single word: ready"}]})
    started = time.monotonic()
    timeout = {"timeout": {"connect": 10.0, "read": 60.0, "write": 10.0, "pool": 10.0}}
    call.extensions.update(timeout)
    try:
        async with httpx.AsyncHTTPTransport() as wire:
            response = await adapter.asend(call, target, wire.handle_async_request)
    except httpx.HTTPError as e:
        return {"ok": False, "message": f"No answer ({type(e).__name__}). Check the base URL."}
    data = json.loads(response.content)
    if response.status_code != 200:
        said = str(data.get("message") or f"HTTP {response.status_code}")
        return {"ok": False, "message": said.removeprefix(f"{target.label}: ")}
    return {"ok": True, "ms": round((time.monotonic() - started) * 1000), "message": ""}


@router.post("")
async def create_provider(body: CreateBody):
    from app.auth.context import current_actor

    ids = [] if body.all_workspaces or not body.workspace_ids else await run_in_threadpool(
        _known_workspaces, body.workspace_ids)
    try:
        row = await run_in_threadpool(lambda: store.create(
            kind=body.kind, name=body.name, base_url=body.base_url, key=body.key,
            models=[m.model_dump() for m in body.models], all_workspaces=body.all_workspaces,
            workspace_ids=ids, actor=current_actor()))
    except ProviderError as e:
        raise _bad(e)
    await run_in_threadpool(_audit, "model_provider_add", row, {
        "models": len(row["models"]), "workspaces": "all" if row["all_workspaces"] else row["workspace_ids"]})
    if body.approve_for_agents:
        await run_in_threadpool(_approve, row)
    return await run_in_threadpool(_view, row, True)


@router.put("/{provider_id}")
async def update_provider(provider_id: str, body: UpdateBody):
    changes = body.model_dump(exclude_none=True)
    approve = changes.pop("approve_for_agents")
    if changes.get("workspace_ids"):
        changes["workspace_ids"] = await run_in_threadpool(_known_workspaces, changes["workspace_ids"])
    try:
        row = await run_in_threadpool(lambda: store.update(provider_id, **changes))
    except KeyError:
        raise HTTPException(status_code=404, detail="No such provider")
    except ProviderError as e:
        raise _bad(e)
    await run_in_threadpool(_audit, "model_provider_change", row, {
        "changed": sorted(k for k in changes if k != "key" or changes[k].strip())})
    if approve:
        await run_in_threadpool(_approve, row)
    return await run_in_threadpool(_view, row, True)


@router.post("/{provider_id}/refresh")
async def refresh_provider(provider_id: str):
    """Read the provider's list again: details of the chosen models are updated, and
    the answer says which are gone and which could be added. None is added or removed."""
    row = await run_in_threadpool(store.get, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such provider")
    try:
        kind, url, key = await run_in_threadpool(_access, Access(provider_id=provider_id))
        found = {m["id"]: m for m in await kinds.list_models(kind, url, key)}
    except (ProviderError, store.ProviderUnavailable) as e:
        await run_in_threadpool(lambda: store.checked(provider_id, error=str(e)))
        raise _bad(e)
    # What a person entered by hand stays as they entered it.
    models = [found[m["id"]] if m["id"] in found and m["source"] != "manual" else m for m in row["models"]]
    gone = [] if kind == "azure" else [m["id"] for m in row["models"]
                                       if m["id"] not in found and m["source"] != "manual"]
    await run_in_threadpool(lambda: store.checked(provider_id, models=models, error=(
        f"No longer on the provider's list: {', '.join(gone)}" if gone else None)))
    chosen = {m["id"] for m in models}
    return {"missing": gone, "available": 0 if kind == "azure" else len(found.keys() - chosen)}


def _agents_on(slug: str) -> list[dict]:
    from app.agents_runtime.definitions import AgentDefinitionRecord
    from app.auth.context import unscoped

    with unscoped(), store._session() as db:
        return [{"name": a.name, "model": a.model, "workspace_id": a.workspace_id}
                for a in db.query(AgentDefinitionRecord).filter(AgentDefinitionRecord.provider == slug)]


@router.get("/{provider_id}/usage")
async def provider_usage(provider_id: str):
    """The settings and agents that use this provider's models."""
    from app.app_settings import model_match

    row = await run_in_threadpool(store.get, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such provider")
    names = {w["id"]: w["name"] for w in await run_in_threadpool(_visible_workspaces, True)}
    prefix = f"{row['slug']}:"
    used: list[dict[str, Any]] = []
    for item in await model_match.configured():
        label = f"{item['group']}: {item['label']}" if item.get("group") else item.get("label") or item["key"]
        for ws, value in ((None, item.get("value")), *(item.get("workspace_values") or {}).items()):
            used += [{"setting": label, "model": m.removeprefix(prefix), "workspace": names.get(ws)}
                     for m in model_match._names(value) if m.startswith(prefix)]
    agents = [{"agent": a["name"], "model": a["model"], "workspace": names.get(a["workspace_id"])}
              for a in await run_in_threadpool(_agents_on, row["slug"])]
    return {"settings": used, "agents": agents}


@router.delete("/{provider_id}")
async def delete_provider(provider_id: str):
    row = await run_in_threadpool(store.delete, provider_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such provider")
    await run_in_threadpool(approval.forget, row)
    await run_in_threadpool(_audit, "model_provider_remove", row)
    return {"deleted": provider_id}
