"""
User control over a workflow plan — what it created, asking, and rolling back.

Planning creates real things as it goes: activities on the tool service, agents
and libraries on Mistral, and finally the saved workflow. Every one is recorded
in ``ctx.metadata["created"]`` so that, when the user chooses to, all of it can
be removed again.

Where planning cannot finish something on its own — an activity or agent that
still fails after every automatic attempt — or when the workflow is built and
ready to be tested, it stops and asks (:func:`ask_user`). Asking needs a
background run (``POST /runs/workflow-plan``) to deliver the question and its
answer; the plain streaming endpoint has nobody to ask and takes the default.
"""

from __future__ import annotations

import asyncio

from app.services import mistral_async
import json
import logging
import os
from typing import Optional

from app.core.context import PipelineContext

logger = logging.getLogger(__name__)

CREATED_KEY = "created"
#: Set when the user rolled the plan back; the runner reports it.
ROLLED_BACK_KEY = "plan_rolled_back"

#: Choices offered when something could not be built.
BUILD_FAILED_OPTIONS = ["retry", "rollback", "manual"]
#: For an activity there is one more: hand the step to an agent instead.
ACTIVITY_FAILED_OPTIONS = ["retry", "agent", "rollback", "manual"]
#: Choices that may carry a typed message (what to change before retrying).
MESSAGE_OPTIONS = ["retry"]
#: Longest message kept from an answer.
MAX_MESSAGE_CHARS = 2000


def record_created(ctx: PipelineContext, kind: str, ref: str, name: str, **extra) -> None:
    """Note something this plan created, for a later rollback.

    Also written to the run's event log at once (``plan_item_created``), so if
    the process dies mid-plan the next start-up still knows what this plan
    left on Mistral and the Tool Service (app.runs.recovery).
    """
    item = {"kind": kind, "id": ref, "name": name, **extra}
    ctx.metadata.setdefault(CREATED_KEY, []).append(item)
    ctx.emit("plan_item_created", json.dumps(item, default=str))


def created(ctx: PipelineContext) -> list[dict]:
    return list(ctx.metadata.get(CREATED_KEY) or [])


def can_ask(ctx: PipelineContext) -> bool:
    return callable(getattr(ctx.event_queue, "ask", None))


async def ask_user(ctx: PipelineContext, kind: str, question: dict, *,
                   options: list[str], default: str) -> str:
    """The user's choice, or ``default`` when there is no one to ask."""
    choice, _ = await ask_user_with_message(ctx, kind, question, options=options, default=default)
    return choice


async def ask_user_with_message(ctx: PipelineContext, kind: str, question: dict, *,
                                options: list[str], default: str,
                                message_options: Optional[list[str]] = None,
                                timeout: Optional[float] = None,
                                on_timeout: Optional[str] = None) -> tuple[str, str]:
    """``(choice, message)``; the message is empty unless the user typed one.

    ``timeout`` (seconds) replaces the Settings page's decision timeout, and
    ``on_timeout`` is the choice taken when it passes (else ``default``).
    """
    if not can_ask(ctx):
        logger.info("No interactive run — taking '%s' for %s", default, kind)
        return default, ""
    extra = {k: v for k, v in (("timeout", timeout), ("on_timeout", on_timeout)) if v is not None}
    answer = await ctx.event_queue.ask(
        kind, {**question, "created": created(ctx), "message_options": message_options or []},
        options=options, default=default, **extra)
    choice = str(answer.get("choice") or default)
    message = str(answer.get("message") or "").strip()[:MAX_MESSAGE_CHARS]
    return choice, (message if choice in (message_options or []) else "")


async def ask_build_failed(ctx: PipelineContext, entity: str, failures: list[dict],
                           *, attempts: int, recommend: Optional[str] = None) -> tuple[str, str]:
    """Ask what to do about ``failures`` (rows with ``name`` and ``error``).

    Returns ``(choice, message)``:

    retry    — try building the failed entities again; ``message`` is what the
               user wants changed first (may be empty)
    agent    — (activities) let an agent do the step instead of code
    rollback — remove everything this plan created and stop
    manual   — finish the workflow without them; build or write them later

    ``recommend`` is the caller's recommended choice — what is taken when nobody
    answers in time. The activity layer works it out from *why* each build
    failed (:func:`recommended_for_activities`); without it: build again while
    automatic attempts remain (``WORKFLOW_BUILD_AUTO_ATTEMPTS``), then "manual".
    """
    from app.config import settings

    noun = {"activity": "activity(ies)", "agent": "agent(s)"}.get(entity, entity)
    options = ACTIVITY_FAILED_OPTIONS if entity == "activity" else BUILD_FAILED_OPTIONS
    if recommend in options:
        default = recommend
    elif attempts < max(1, int(settings.WORKFLOW_BUILD_AUTO_ATTEMPTS)):
        default = "retry"
    else:
        default = "manual"
    return await ask_user_with_message(ctx, "build_failed", {
        "entity": entity,
        "title": f"{len(failures)} {noun} could not be built after {attempts} attempt(s)",
        "failures": failures,
        "attempts": attempts,
    }, options=options, default=default, message_options=MESSAGE_OPTIONS)


# ── Rollback ────────────────────────────────────────────────────────────────


async def roll_back_plan(ctx: PipelineContext, reason: str) -> list[dict]:
    """Remove everything recorded as created, newest first, and stop planning.

    Each removal is attempted independently; the report says which failed, so
    nothing is silently left behind.

    Asked inside a group of lanes running together, the removal waits until
    every lane has stopped (``app.core.concurrent``): the other lanes may still
    be creating items, which would otherwise be left behind.
    """
    from app.core.concurrent import defer_rollback

    if defer_rollback(ctx, reason):
        return []
    report = []
    for item in reversed(created(ctx)):
        try:
            outcome = await _remove(ctx, item)
            report.append({**item, "removed": True, "detail": outcome})
        except Exception as e:  # noqa: BLE001 — report it and keep removing the rest
            logger.warning("Rollback of %s '%s' failed: %s", item["kind"], item["name"], e)
            report.append({**item, "removed": False, "detail": f"{type(e).__name__}: {e}"})
    ctx.metadata[CREATED_KEY] = [r for r in report if not r["removed"]]
    ctx.metadata[ROLLED_BACK_KEY] = True
    ctx.emit("plan_rolled_back", json.dumps({"reason": reason, "items": report}, default=str))
    left = [r for r in report if not r["removed"]]
    message = (f"Rolled back at your request ({reason}). "
               + (f"{len(left)} item(s) could not be removed — see the rollback report."
                  if left else "Everything this plan created was removed."))
    # Not ctx.set_error: that announces a failure. Setting the error still
    # stops every later layer; the runner reports the run as rolled back.
    ctx.error = message
    return report


async def _remove(ctx: PipelineContext, item: dict) -> str:
    kind, ref = item["kind"], item["id"]
    if kind == "activity":
        from app.services.tool_resolver import tool_resolver

        result = await tool_resolver.delete_tool(int(ref))
        if result.get("status") != "deleted":
            raise RuntimeError(result.get("message") or result.get("error") or str(result))
        return str(result.get("message") or "deleted")
    if kind == "agent":
        await mistral_async.call(ctx.client.beta.agents.delete, agent_id=ref)
        return "deleted"
    if kind == "library":
        from app.services import library_service

        await library_service.delete_library(ref)
        return "deleted"
    if kind == "workflow":
        from app.config import settings
        from app.services.workflow_engine.engine import delete_workflow, save_workflow
        from app.services.workflow_engine.models import WorkflowDefinition

        if item.get("previous"):
            # The plan overwrote an existing workflow: put that one back.
            await asyncio.to_thread(save_workflow, WorkflowDefinition(**item["previous"]))
            return "restored the previous definition"
        await asyncio.to_thread(delete_workflow, ref)
        from app.workflow_revisions import store as revision_store

        await asyncio.to_thread(revision_store.forget_workflow, ref)
        compiled = os.path.join(settings.MISTRAL_WORKFLOWS_DIR, f"workflow_{ref}.py")
        if os.path.exists(compiled):
            os.remove(compiled)
        return "deleted"
    raise ValueError(f"unknown kind '{kind}'")


def saved_workflow(items: list[dict]) -> bool:
    """Did the plan get as far as saving its workflow? Then what it made is in use."""
    return any(i.get("kind") == "workflow" for i in items)


def _in_use(items: list[dict]) -> set[str]:
    """Ids of ``items`` that some saved workflow refers to (by id or by name).

    Ers on the side of keeping: anything mentioned anywhere is left alone.
    """
    from app.auth.context import unscoped
    from app.services.workflow_engine import engine as wf

    with unscoped(), wf._Session() as db:
        texts = [row[0] or "" for row in db.query(wf._WorkflowRecord.definition_json).all()]
    blob = "\n".join(texts)
    keep = set()
    for item in items:
        for probe in (str(item.get("id") or ""), str(item.get("name") or "")):
            if probe and len(probe) >= 3 and f'"{probe}"' in blob:
                keep.add(str(item.get("id")))
    return keep


async def reclaim_unused(ctx: PipelineContext, reason: str) -> list[dict]:
    """Remove what an unfinished plan created and no saved workflow uses.

    For a plan that ended without saving its workflow — cancelled, failed, or
    killed by a restart — so its agents, activities and libraries are not left
    behind with nothing using them.
    """
    items = created(ctx)
    if not items or saved_workflow(items):
        return []
    keep = await asyncio.to_thread(_in_use, items)
    unused = [i for i in items if str(i.get("id")) not in keep]
    if not unused:
        return []
    ctx.metadata[CREATED_KEY] = unused
    report = await roll_back_plan(ctx, reason)
    logger.info("Reclaimed %d item(s) of an unfinished plan (%s)",
                sum(1 for r in report if r.get("removed")), reason)
    return report


def recommended_for_activities(failing: list, attempts: int, final_statuses: tuple = ("blocked",),
                               must_be_code: tuple = ()) -> str:
    """What to do about activities that could not be built, when nobody decides.

    ``failing``: their ``CodeResolution``s. The recommendation never leaves a
    step with nothing to run when that can be avoided, and never works around a
    refusal:

    * refused by the safety screen (``blocked``) — never retried, never given to
      an agent instead: "manual" (the workflow is then saved as a draft);
    * otherwise built again while automatic attempts remain;
    * then: a specification that passed every check but whose build failed is
      kept ("manual" — the step is bound to it and it is built on first use,
      which the dry run exercises); one that could not be specified at all goes
      to an agent, which can do the step without code — unless it is work an
      agent must not or cannot do (``must_be_code``, one flag per resolution).

    "Finish without them" used to be the default for everything: a plan nobody
    was watching completed with a step that had nothing to run.
    """
    from app.config import settings

    flags = list(must_be_code) + [False] * len(failing)
    open_ = [r for r in failing if getattr(r, "status", "") not in final_statuses]
    for_agent = [r for r, code in zip(failing, flags) if not code and r in open_]
    if not open_:
        return "manual"
    if attempts < max(1, int(settings.WORKFLOW_BUILD_AUTO_ATTEMPTS)):
        return "retry"
    if any(not getattr(r, "retry_requirement", None) for r in for_agent):
        return "agent"
    return "manual"


def failure_rows(rows: list[dict]) -> list[dict]:
    """The compact shape a ``build_failed`` question lists."""
    return [{"id": r.get("id"), "name": r.get("name"), "step": r.get("step"),
             "error": str(r.get("error") or "")[:600],
             "rolled_back": bool(r.get("rolled_back"))} for r in rows]

