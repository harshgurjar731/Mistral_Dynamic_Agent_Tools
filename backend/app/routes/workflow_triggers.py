"""
Phase 7 routes: a workflow's schedule, its webhooks, and whether it is offered
in Mistral's chat assistant. See app/services/workflow_triggers.py.

    GET    /workflows/{name}/triggers                 everything below, in one read
    PUT    /workflows/{name}/schedule                 set (and apply, when published)
    DELETE /workflows/{name}/schedule
    POST   /workflows/{name}/schedule/run             fire it once now (on Mistral)
    POST   /workflows/{name}/webhooks                 new webhook → its token, once
    POST   /workflows/{name}/webhooks/{id}/rotate     new token, old one stops working
    PATCH  /workflows/{name}/webhooks/{id}            enable / disable
    DELETE /workflows/{name}/webhooks/{id}
    PUT    /workflows/{name}/chat-assistant           offer it in Le Chat / Vibe Work
    POST   /hooks/workflows/{token}                   the webhook itself (public; the
                                                      token is the credential)
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.dependencies import get_mistral_client
from app.services import workflow_triggers as triggers

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Workflow triggers"])


class ScheduleRequest(BaseModel):
    cron: str = Field(..., description="Five-field cron, e.g. '0 9 * * 1' (Mondays 09:00)")
    time_zone: str = "UTC"
    input: dict = Field(default_factory=dict)
    enabled: bool = True


class WebhookRequest(BaseModel):
    note: str = ""


class EnabledRequest(BaseModel):
    enabled: bool


def _workflow(name: str):
    from app.services.workflow_engine.engine import get_workflow

    workflow = get_workflow(name)
    if workflow is None:
        raise HTTPException(status_code=404, detail=f"Workflow '{name}' not found")
    return workflow


def _published(workflow) -> bool:
    return bool(workflow.is_deployed and workflow.id)


def _hook_url(request: Request, token: str) -> str:
    return str(request.base_url).rstrip("/") + f"/api/hooks/workflows/{token}"


@router.get("/workflows/{workflow_name}/triggers")
async def get_triggers(workflow_name: str):
    workflow = _workflow(workflow_name)
    rows = await asyncio.to_thread(triggers.list_triggers, workflow_name)
    schedule = next((r for r in rows if r["kind"] == "schedule"), None)
    suggestion = None
    if schedule is None and workflow.description:
        suggestion = triggers.suggest_schedule(workflow.description)
    return {
        "workflow_name": workflow_name,
        "published": _published(workflow),
        "available_in_chat": workflow.available_in_chat,
        "schedule": schedule,
        "schedule_suggestion": suggestion,
        "webhooks": [r for r in rows if r["kind"] == "webhook"],
    }


@router.put("/workflows/{workflow_name}/schedule")
async def put_schedule(workflow_name: str, body: ScheduleRequest):
    workflow = _workflow(workflow_name)
    try:
        row = await asyncio.to_thread(triggers.set_schedule, workflow_name, cron=body.cron,
                                      time_zone=body.time_zone, input=body.input,
                                      enabled=body.enabled)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if _published(workflow):
        row = await asyncio.to_thread(triggers.apply_schedule, get_mistral_client(), workflow_name)
    return {"schedule": row, "published": _published(workflow),
            "note": None if _published(workflow) else
            "Saved. It starts running on Mistral when the workflow is published."}


@router.delete("/workflows/{workflow_name}/schedule")
async def delete_schedule(workflow_name: str):
    _workflow(workflow_name)
    removed = await asyncio.to_thread(triggers.remove_schedule, get_mistral_client(), workflow_name)
    if not removed:
        raise HTTPException(status_code=404, detail="This workflow has no schedule")
    return {"removed": True}


@router.post("/workflows/{workflow_name}/schedule/run")
async def run_schedule_now(workflow_name: str):
    _workflow(workflow_name)
    schedule = await asyncio.to_thread(triggers.get_schedule, workflow_name)
    if not schedule or not schedule.get("remote_schedule_id"):
        raise HTTPException(status_code=409,
                            detail="The schedule is not on Mistral yet: publish the workflow first")
    client = get_mistral_client()
    try:
        await asyncio.to_thread(client.workflows.schedules.trigger_schedule,
                                schedule_id=schedule["remote_schedule_id"])
    except Exception as e:  # noqa: BLE001 — reported
        raise HTTPException(status_code=502, detail=f"Mistral did not start the schedule: {e}")
    return {"triggered": True}


@router.post("/workflows/{workflow_name}/webhooks")
async def create_webhook(workflow_name: str, body: WebhookRequest, request: Request):
    _workflow(workflow_name)
    row, token = await asyncio.to_thread(triggers.create_webhook, workflow_name, body.note)
    return {"webhook": row, "token": token, "url": _hook_url(request, token),
            "note": "Copy the URL now: the token is not shown again."}


async def _own_webhook(workflow_name: str, trigger_id: str) -> None:
    """404 unless ``trigger_id`` is a webhook of ``workflow_name`` — checked before
    any change, so a wrong URL never touches another workflow's hook."""
    rows = await asyncio.to_thread(triggers.list_triggers, workflow_name)
    if not any(r["id"] == trigger_id and r["kind"] == "webhook" for r in rows):
        raise HTTPException(status_code=404, detail="Webhook not found")


@router.post("/workflows/{workflow_name}/webhooks/{trigger_id}/rotate")
async def rotate_webhook(workflow_name: str, trigger_id: str, request: Request):
    await _own_webhook(workflow_name, trigger_id)
    out = await asyncio.to_thread(triggers.rotate_webhook, trigger_id)
    if out is None:
        raise HTTPException(status_code=404, detail="Webhook not found")
    row, token = out
    return {"webhook": row, "token": token, "url": _hook_url(request, token)}


@router.patch("/workflows/{workflow_name}/webhooks/{trigger_id}")
async def enable_webhook(workflow_name: str, trigger_id: str, body: EnabledRequest):
    await _own_webhook(workflow_name, trigger_id)
    row = await asyncio.to_thread(triggers._update, trigger_id, enabled=body.enabled)
    if row is None:
        raise HTTPException(status_code=404, detail="Webhook not found")
    return {"webhook": row}


@router.delete("/workflows/{workflow_name}/webhooks/{trigger_id}")
async def delete_webhook(workflow_name: str, trigger_id: str):
    await _own_webhook(workflow_name, trigger_id)
    await asyncio.to_thread(triggers.delete_trigger, trigger_id)
    return {"removed": True}


class ChatAssistantRequest(BaseModel):
    enabled: bool


@router.put("/workflows/{workflow_name}/chat-assistant")
async def set_chat_assistant(workflow_name: str, body: ChatAssistantRequest):
    """Offer the published workflow in Mistral's chat assistant (Le Chat / Vibe Work)."""
    from app.services import remote_workflows
    from app.services.workflow_engine.engine import save_workflow

    workflow = _workflow(workflow_name)
    workflow.available_in_chat = body.enabled
    await asyncio.to_thread(save_workflow, workflow)
    synced: Optional[bool] = None
    if _published(workflow):
        synced = await asyncio.to_thread(remote_workflows.sync_metadata, workflow.id, workflow.name,
                                         workflow.description, None, 15.0, body.enabled)
    return {"available_in_chat": body.enabled, "published": _published(workflow),
            "synced": synced,
            "note": None if _published(workflow) else "Saved. It applies when the workflow is published."}


@router.post("/hooks/workflows/{token}")
async def fire_webhook(token: str, request: Request):
    """Start a workflow from an outside event. The JSON body is the run's input."""
    from app.auth.context import use_workspace

    hook = await asyncio.to_thread(triggers.resolve_webhook, token)
    if hook is None:
        raise HTTPException(status_code=404, detail="Unknown or disabled webhook")
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    run_input = payload if isinstance(payload, dict) else {"payload": payload}

    from app.routes.workflows import execute_workflow_endpoint
    from app.services.workflow_engine.models import ExecuteWorkflowRequest

    with use_workspace(hook.get("workspace_id")):
        response = await execute_workflow_endpoint(hook["workflow_name"],
                                                   ExecuteWorkflowRequest(input=run_input))
    logger.info("Webhook %s started '%s' (%s)", hook["id"], hook["workflow_name"],
                response.execution_id)
    return {"execution_id": response.execution_id, "workflow_name": response.workflow_name,
            "status": response.status, "source": response.source}
