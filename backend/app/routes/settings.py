"""
Settings — every configurable value of the backend and the Tool Service in one
place, plus the Mistral model catalog they are checked against.
"""

from __future__ import annotations

import logging
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.app_settings import catalog, tool_service, versions
from app.app_settings.store import get_store
from app.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings", tags=["Settings"])

Target = Literal["backend", "tool_service"]


class UpdateRequest(BaseModel):
    backend: dict[str, Any] = {}
    tool_service: dict[str, Any] = {}


class VersionRequest(BaseModel):
    name: str


class ResetRequest(BaseModel):
    #: None: both services.
    target: Optional[Target] = None
    section: Optional[str] = None
    keys: Optional[list[str]] = None


def _with_status(sections: list[dict], idx: dict) -> list[dict]:
    for section in sections:
        for item in section.get("settings", []):
            if item.get("type") not in ("model", "model_list"):
                continue
            values = item["value"] if isinstance(item["value"], list) else [item["value"]]
            item["model_status"] = {
                v: catalog.model_status(v, item.get("capability"), idx)
                for v in values if v and v != "none"
            }
    return sections


def _catalog_meta() -> dict:
    data = catalog.load()
    return {
        "fetched_at": data.get("fetched_at"),
        "source": data.get("source"),
        "model_count": len(data.get("models", [])),
        "error": data.get("error"),
        "error_at": data.get("error_at"),
        "refresh_hours": settings.MODEL_CATALOG_REFRESH_HOURS,
    }


async def _payload() -> dict:
    idx = catalog.index()
    backend = get_store().export()
    sections = _with_status(backend["sections"], idx)

    remote: dict = {"reachable": False, "error": None, "url": settings.TOOL_SERVICE_URL}
    try:
        ts = await tool_service.get_settings()
        sections += _with_status(ts.get("sections", []), idx)
        remote["reachable"] = True
    except Exception as e:
        remote["error"] = str(e) or type(e).__name__

    pending = any(item.get("restart_pending") for s in sections for item in s["settings"])
    return {
        "sections": sections,
        "tool_service": remote,
        "catalog": _catalog_meta(),
        "restart_pending": pending,
    }


@router.get("")
async def get_settings():
    return await _payload()


@router.put("")
async def update_settings(body: UpdateRequest):
    changed: dict[str, list[str]] = {"backend": [], "tool_service": []}
    store = get_store()
    # What to put back if the Tool Service half fails, so one save never
    # leaves the two services half-applied.
    previous = {k: store.value(k) for k in body.backend if k in store.defs and store.is_overridden(k)}
    try:
        if body.backend:
            changed["backend"] = store.update(body.backend)
        if body.tool_service:
            result = await tool_service.update(body.tool_service)
            changed["tool_service"] = result.get("changed", [])
    except Exception as e:
        if changed["backend"]:
            store.reset(keys=[k for k in changed["backend"] if k not in previous])
            store.update({k: v for k, v in previous.items() if k in changed["backend"]})
        if isinstance(e, ValueError):
            raise HTTPException(status_code=400, detail=str(e))
        raise HTTPException(status_code=502, detail=f"Tool Service: {e}")
    logger.info("Settings updated: %s", changed)
    return {"changed": changed, **(await _payload())}


@router.post("/reset")
async def reset_settings(body: ResetRequest):
    reset: dict[str, list[str]] = {"backend": [], "tool_service": []}
    if body.target in (None, "backend"):
        reset["backend"] = get_store().reset(keys=body.keys, section=body.section)
    if body.target in (None, "tool_service"):
        try:
            result = await tool_service.reset(keys=body.keys, section=body.section)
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


@router.get("/models/catalog")
async def model_catalog():
    data = catalog.load()
    return {**_catalog_meta(), "models": data.get("models", [])}


@router.post("/models/refresh")
async def refresh_models():
    """Re-read the model list from Mistral now, and review configured models."""
    try:
        report = await catalog.refresh()
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Could not read models from Mistral: {e}")
    return {"report": report, "catalog": _catalog_meta()}


@router.post("/models/review")
async def review_models(apply: bool = False):
    """Check configured models against the cached catalog; ``apply`` upgrades deprecated ones."""
    return await catalog.review(apply=apply)


@router.get("/public")
async def public_config():
    """What the UI reads — model pickers, defaults, the model list and the
    frontend's own settings. Small, and safe to poll."""
    from app.app_settings.registry import UI_KEYS

    def label(model: str) -> str:
        from app.agents_runtime import providers

        provider, bare = providers.split_model(model)
        if provider != "mistral":
            return f"{provider.title()}: {bare}"
        latest = model.endswith("-latest")
        pretty = model.removesuffix("-latest").replace("-", " ").title()
        return f"{pretty} (latest)" if latest else pretty

    store = get_store()
    # OpenAI / Anthropic entries only when this workspace's vault holds the key.
    from app.agents_runtime import providers

    choices = providers.usable_choices(settings.agent_model_choices)
    # Every model the account can call, so any dropdown can offer any model.
    models = [
        {
            "id": m["id"],
            "aliases": m.get("aliases") or [],
            "max_context_length": m.get("max_context_length"),
            "deprecation": m.get("deprecation"),
            "capabilities": {k: v for k, v in (m.get("capabilities") or {}).items() if v},
        }
        for m in catalog.load().get("models", [])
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
        "ui": {key: store.value(key) for key in UI_KEYS},
        # Backend features the interface offers only when they are on.
        "features": {"http_connectors": bool(getattr(settings, "HTTP_CONNECTORS_ENABLED", False))},
        "catalog": _catalog_meta(),
    }
