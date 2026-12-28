"""
Settings — read and changed by the backend's Settings page.
"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.runtime_settings import get_store

router = APIRouter(prefix="/settings", tags=["Settings"])


class UpdateRequest(BaseModel):
    values: dict[str, Any]
    #: Also drop the values workspaces set for the same settings.
    everywhere: bool = False


class WorkspaceUpdateRequest(BaseModel):
    values: dict[str, Any]
    workspace_ids: list[str]


class WorkspaceResetRequest(BaseModel):
    #: None: every workspace.
    workspace_ids: Optional[list[str]] = None
    section: Optional[str] = None
    keys: Optional[list[str]] = None


class ResetRequest(BaseModel):
    section: Optional[str] = None
    keys: Optional[list[str]] = None


@router.get("")
def get_settings():
    return get_store().export()


@router.put("")
def update_settings(body: UpdateRequest):
    try:
        changed = get_store().update(body.values, everywhere=body.everywhere)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"changed": changed, **get_store().export()}


@router.put("/workspaces")
def update_workspaces(body: WorkspaceUpdateRequest):
    """Save the values for these workspaces only."""
    try:
        changed = get_store().update(body.values, workspaces=body.workspace_ids)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"changed": changed, **get_store().export()}


@router.post("/workspaces/reset")
def reset_workspaces(body: WorkspaceResetRequest):
    """Drop workspaces' own values, so they follow the platform's again."""
    reset = get_store().reset_workspaces(body.workspace_ids, keys=body.keys, section=body.section)
    return {"reset": reset, **get_store().export()}


@router.post("/reset")
def reset_settings(body: ResetRequest):
    reset = get_store().reset(keys=body.keys, section=body.section)
    return {"reset": reset, **get_store().export()}


@router.put("/version")
def apply_version(body: UpdateRequest):
    """Make ``values`` the whole configuration (the backend keeps the versions)."""
    changed, skipped = get_store().apply_version(body.values)
    return {"changed": changed, "skipped": skipped}


@router.post("/defaults")
def save_defaults():
    """Make the values changed on the Settings page the defaults."""
    saved = get_store().save_defaults()
    return {"saved": saved, **get_store().export()}


@router.delete("/defaults")
def clear_defaults():
    """Forget the saved defaults: .env, else built-in, applies again."""
    cleared = get_store().clear_defaults()
    return {"cleared": cleared, **get_store().export()}
