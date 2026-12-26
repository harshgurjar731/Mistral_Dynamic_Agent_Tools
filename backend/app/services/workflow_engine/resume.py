"""
Resuming a failed run from the step it stopped at.

A resumed run is a **new** run, linked to the failed one. It starts at the step
that failed, with the variables that step was given and the outputs of every
step that passed, so nothing that passed runs again. It goes on with the first
run's write ledger (``app.gateway.idempotency``), so a write the failed step had
already applied is not applied twice.

Where the state comes from:

* a **local** run records its variables and step results after every step
  (``run_history``);
* a run on **Mistral** has them in its history: the input of the last activity
  scheduled is exactly what the workflow knew at that point.

Why not Mistral's own reset: a run registers its id with Mistral in its first
workflow task, and a reset past that task replays the registration instead of
making it, so the first activity after the reset is refused ("Execution token
not found", Workflows SDK 4.2, checked 2026-12-26). Starting a new run also lets
a parallel group reuse the branches that passed.

A step that passed must still be the step it was: ``step_index`` fingerprints
every step when a run starts (local) or a workflow is published (Mistral), and a
resume is refused when one of them, or the order they run in, has changed. The
step that failed may be changed freely — fixing it is the point.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.exc import IntegrityError

from app.database import Base, SessionLocal
from app.gateway.context import RESUMED_RUN_KEY
from app.services.workflow_engine.models import StepResult, WorkflowRun

logger = logging.getLogger(__name__)

#: Runs that ended without finishing. A completed run has nothing left to do.
RESUMABLE_STATUSES = frozenset({"FAILED", "TERMINATED", "CANCELLED", "TIMED_OUT"})

#: Written into every compiled module that can start from a later step.
MODULE_MARKER = "RESUMABLE = True"

_PREVIEW = 4000


class ResumeUnavailable(ValueError):
    """This run cannot be resumed; the message says why, for the person asking."""


class RunResume(Base):
    """One failed run and the run that carries on from it. The primary key makes
    a second resume of the same run (a double click) impossible."""

    __tablename__ = "run_resumes"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)

    from_execution_id = Column(String, primary_key=True)
    #: The new run; None while it is being started.
    execution_id = Column(String, nullable=True, index=True)
    root_execution_id = Column(String, nullable=False)
    workflow_name = Column(String, nullable=False)
    step_id = Column(String, nullable=False)
    #: JSON ``[{"step_id", "output_preview"}]``: the steps not run again.
    reused = Column(Text, nullable=False)
    resumed_at = Column(DateTime, nullable=False)


class PublishedSteps(Base):
    """The ``step_index`` of a workflow each time it was published, so a run on
    Mistral can be matched with the steps it ran."""

    __tablename__ = "published_steps"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(Integer, primary_key=True, autoincrement=True)
    workflow_name = Column(String, nullable=False, index=True)
    published_at = Column(DateTime, nullable=False)
    steps = Column(Text, nullable=False)


@dataclass
class ResumePlan:
    """Where a run carries on, and with what."""

    workflow_name: str
    source: str                                  # "local" | "mistral"
    from_execution_id: str
    root_execution_id: str
    #: The step to run first.
    step_id: str
    #: What that step is given: the run's inputs and every earlier output.
    variables: dict
    #: Steps that passed, in the order they ran.
    completed: list[str]
    #: Outputs of the branches that passed in the parallel group ``step_id`` is in.
    #: Not in ``variables``: the other branches never see each other's output.
    group_done: dict[str, Any] = field(default_factory=dict)
    #: The promoted version the failed run executed (local runs).
    version: Optional[int] = None
    #: ``step_index`` of the definition the failed run executed; empty when unknown.
    then: dict = field(default_factory=dict)
    deployment: Optional[str] = None

    def output_of(self, step_id: str) -> Any:
        if step_id in self.group_done:
            return self.group_done[step_id]
        return self.variables.get(f"step_{step_id}_output")

    def run_variables(self, now: Optional[datetime] = None) -> dict:
        """The variables the new run starts with, marked as a continuation."""
        at = (now or datetime.now(timezone.utc)).isoformat()
        return {**self.variables, RESUMED_RUN_KEY: {"run": self.root_execution_id, "at": at}}

    def reused(self) -> list[dict]:
        return [{"step_id": s, "output_preview": _preview(self.output_of(s))} for s in self.completed]


def _preview(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text[:_PREVIEW]


# ── What the steps were ───────────────────────────────────────────────────────

def step_index(definition) -> dict[str, dict]:
    """``{step_id: {"hash", "type", "group", "next"}}`` of a definition, before a run adds to it."""
    out = {}
    for step in definition.steps:
        body = {"type": step.type.value if hasattr(step.type, "value") else str(step.type),
                "config": step.config, "next": step.next_steps, "group": step.parallel_group}
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
        out[step.id] = {"hash": digest, "type": body["type"], "group": step.parallel_group or None,
                        "next": list(step.next_steps or [])}
    return out


def check_unchanged(plan: ResumePlan, now: dict) -> list[str]:
    """Refuse when a step that passed is no longer what it was. Returns warnings."""
    if plan.step_id not in now:
        raise ResumeUnavailable(f"The workflow no longer has the step '{plan.step_id}' this run stopped at. "
                                "Start a new run.")
    gone = [s for s in plan.completed if s not in now]
    if gone:
        raise ResumeUnavailable(f"The workflow no longer has {_names(gone)}, which this run had finished. "
                                "Start a new run.")
    if not plan.then:
        return ["This run started before the app kept a record of the workflow's steps, so it cannot tell whether "
                "a step that passed has been changed since. If you changed one, start a new run instead."]
    changed = [s for s in plan.completed if now[s]["hash"] != (plan.then.get(s) or {}).get("hash")]
    if changed:
        raise ResumeUnavailable(f"{_names(changed)} changed after this run finished "
                                f"{'it' if len(changed) == 1 else 'them'}, so the saved output may be wrong. "
                                "Start a new run.")
    if plan.group_done and now[plan.step_id]["group"] != (plan.then.get(plan.step_id) or {}).get("group"):
        raise ResumeUnavailable(f"The step '{plan.step_id}' no longer runs beside the steps it ran with. "
                                "Start a new run.")
    return []


def _names(steps: list[str]) -> str:
    return ("The step " if len(steps) == 1 else "The steps ") + ", ".join(f"'{s}'" for s in steps)


def _after(step_id: str, output: Any, index: dict) -> Optional[str]:
    """The step that follows a finished one."""
    info = index.get(step_id) or {}
    if info.get("type") == "condition":
        return output.get("next_step") if isinstance(output, dict) else None
    return (info.get("next") or [None])[0]


_PUBLISH_AGAIN = ("This workflow was published before runs could be resumed. Publish it again, then resume "
                  "this run.")
_NOTHING_RAN = "This run stopped before its first step, so there is nothing to carry on from. Start a new run."


# ── A local run ───────────────────────────────────────────────────────────────

def plan_local(run: WorkflowRun, index: dict) -> ResumePlan:
    """Where a recorded local run stopped. ``index`` is the current definition's,
    used when the run did not record its own."""
    result = run.result if isinstance(run.result, dict) else {}
    if not run.step_results or result.get("unbound_steps"):
        raise ResumeUnavailable(_NOTHING_RAN)
    then = run.step_index or {}
    steps = then or index
    done = [r for r in run.step_results if r.status == "completed"]
    outputs = {r.step_id: r.output if r.output is not None else run.variables.get(f"step_{r.step_id}_output")
               for r in done}
    unfinished = [r.step_id for r in run.step_results if r.status != "completed"]
    step_id = unfinished[0] if unfinished else result.get("stopped_at")
    if not step_id and done:
        # Stopped between two steps: go on with the one after the last.
        step_id = _after(done[-1].step_id, outputs[done[-1].step_id], steps)
    if not step_id:
        raise ResumeUnavailable("Every step of this run had finished, so there is nothing left to run.")

    group = (steps.get(step_id) or {}).get("group")
    group_done = {s: o for s, o in outputs.items()
                  if group and unfinished and (steps.get(s) or {}).get("group") == group}
    return ResumePlan(
        workflow_name=run.workflow_name, source="local", from_execution_id=run.execution_id,
        root_execution_id=run.root_execution_id or run.execution_id, step_id=step_id,
        variables={k: v for k, v in run.variables.items() if k != RESUMED_RUN_KEY},
        completed=[r.step_id for r in done], group_done=group_done, version=run.version, then=then)


# ── A run on Mistral ──────────────────────────────────────────────────────────

def plan_from_history(events: list, *, execution_id: str, workflow_name: str, index: dict,
                      then: Optional[dict] = None, deployment: Optional[str] = None) -> ResumePlan:
    """Where a run on Mistral stopped, read from its decoded history."""
    from app.services.workflow_engine.executions import (_history_attributes, _payloads_value,
                                                         step_id_for_activity)

    steps = then or index
    by_activity = {re.sub(r"\W", "_", s): s for s in steps}
    start: dict = {}
    ran: dict[str, dict] = {}                    # scheduled event id → activity, in order
    for event in events or []:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("eventType") or "").upper().removeprefix("EVENT_TYPE_")
        attrs = _history_attributes(event)
        if kind == "WORKFLOW_EXECUTION_STARTED":
            value = _payloads_value(attrs.get("input"))
            start = value if isinstance(value, dict) else {}
        elif kind == "ACTIVITY_TASK_SCHEDULED":
            name = step_id_for_activity(str((attrs.get("activityType") or {}).get("name") or ""), workflow_name)
            if name:
                ran[str(event.get("eventId"))] = {"step": by_activity.get(name, name), "done": False,
                                                  "input": _payloads_value(attrs.get("input")), "output": None}
        elif kind == "ACTIVITY_TASK_COMPLETED":
            activity = ran.get(str(attrs.get("scheduledEventId")))
            if activity is not None:
                activity.update(done=True, output=_payloads_value(attrs.get("result")))

    earlier = start.get("resume") if isinstance(start.get("resume"), dict) else {}
    common = {"workflow_name": workflow_name, "source": "mistral", "from_execution_id": execution_id,
              "then": then or {}, "deployment": deployment}

    def root(variables: dict) -> str:
        mark = variables.get(RESUMED_RUN_KEY)
        return (mark.get("run") if isinstance(mark, dict) else None) or execution_id

    def clean(variables: dict) -> dict:
        return {k: v for k, v in variables.items() if k != RESUMED_RUN_KEY}

    if not ran:
        if not earlier.get("step_id"):
            raise ResumeUnavailable(_NOTHING_RAN)
        # A resumed run that never reached its first step: carry on from the same place.
        given = earlier.get("variables") or {}
        return ResumePlan(step_id=earlier["step_id"], variables=clean(given), root_execution_id=root(given),
                          completed=list(earlier.get("completed") or []),
                          group_done=dict(earlier.get("group_done") or {}), **common)

    activities = list(ran.values())
    last = activities[-1]
    if not isinstance(last["input"], dict):
        raise ResumeUnavailable("Mistral's history of this run does not hold the values its steps were given. "
                                "Start a new run.")
    group = (steps.get(last["step"]) or {}).get("group")
    wave = [a for a in activities if group and (steps.get(a["step"]) or {}).get("group") == group] or [last]
    variables = last["input"]
    passed = [*(earlier.get("completed") or []), *(a["step"] for a in activities if a["done"] and a not in wave)]
    # Branches an earlier run of the chain finished, when this run stopped in the same group.
    group_done = {s: o for s, o in (earlier.get("group_done") or {}).items()
                  if group and (steps.get(s) or {}).get("group") == group}
    group_done.update({a["step"]: a["output"] for a in wave if a["done"] and group})
    unfinished = [a["step"] for a in wave if not a["done"]]

    if unfinished:
        step_id = unfinished[0]
    elif (steps.get(last["step"]) or {}).get("type") == "human_review":
        # Its activity only opens the review; the run stopped while waiting for the decision.
        step_id = last["step"]
    else:
        # Everything scheduled had finished: take the outputs in and go on with the next step.
        outputs = group_done or {last["step"]: last["output"]}
        variables = dict(variables)
        for name, output in outputs.items():
            variables[f"step_{name}_output"] = output
            if isinstance(output, dict):
                variables.update(output)
        passed += list(outputs)
        step_id = _after(last["step"], last["output"], steps)
        group_done = {}
        if not step_id:
            raise ResumeUnavailable("Every step of this run had finished, so there is nothing left to run.")
    return ResumePlan(step_id=step_id, variables=clean(variables), root_execution_id=root(variables),
                      completed=list(dict.fromkeys([*passed, *group_done])), group_done=group_done, **common)


# ── What was published ────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def record_published(definition) -> None:
    """Remember the steps just published. Best effort: a publish never fails over it."""
    try:
        steps = json.dumps(step_index(definition), sort_keys=True)
        with SessionLocal() as db:
            last = (db.query(PublishedSteps).filter(PublishedSteps.workflow_name == definition.name)
                    .order_by(PublishedSteps.id.desc()).first())
            if last is None or last.steps != steps:
                db.add(PublishedSteps(workflow_name=definition.name, published_at=_now(), steps=steps))
                db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not record the published steps of '%s': %s", definition.name, e)


def published_index(workflow_name: str, at: Optional[datetime] = None) -> dict:
    """The steps live on Mistral at ``at`` (a UTC time), or now; {} when not recorded."""
    with SessionLocal() as db:
        q = db.query(PublishedSteps).filter(PublishedSteps.workflow_name == workflow_name)
        if at is not None:
            q = q.filter(PublishedSteps.published_at <= at)
        row = q.order_by(PublishedSteps.id.desc()).first()
        return json.loads(row.steps) if row else {}


def _module_can_resume(workflow_name: str) -> bool:
    """False when the module this backend published predates resuming. A module
    published elsewhere is not visible here; Mistral refuses the resume input for it."""
    from app.config import settings

    path = os.path.join(os.path.abspath(os.path.join(os.getcwd(), settings.MISTRAL_WORKFLOWS_DIR)),
                        f"workflow_{workflow_name}.py")
    try:
        with open(path, encoding="utf-8") as f:
            return MODULE_MARKER in f.read()
    except OSError:
        return True


# ── Links between runs ────────────────────────────────────────────────────────

def links(execution_id: str) -> dict:
    """``{"resumed_from", "resumed_as", "reused"}`` of a run. Best effort: {} on failure."""
    try:
        with SessionLocal() as db:
            came = db.query(RunResume).filter(RunResume.execution_id == execution_id).first()
            went = db.query(RunResume).filter(RunResume.from_execution_id == execution_id).first()
            return {"resumed_from": came.from_execution_id if came else None,
                    "resumed_as": went.execution_id if went else None,
                    "reused": json.loads(came.reused) if came else []}
    except Exception as e:  # noqa: BLE001 — a missing link must not hide the run
        logger.debug("Resume links of %s unavailable: %s", execution_id, e)
        return {}


def _claim(plan: ResumePlan) -> None:
    with SessionLocal() as db:
        db.add(RunResume(from_execution_id=plan.from_execution_id, root_execution_id=plan.root_execution_id,
                         workflow_name=plan.workflow_name, step_id=plan.step_id,
                         reused=json.dumps(plan.reused()), resumed_at=_now()))
        try:
            db.commit()
        except IntegrityError as e:
            db.rollback()
            raise ResumeUnavailable("This run has already been resumed.") from e


def _settle(from_execution_id: str, execution_id: Optional[str]) -> None:
    """Record the run that was started, or drop the claim when none was."""
    with SessionLocal() as db:
        row = db.get(RunResume, from_execution_id)
        if row is None:
            return
        if execution_id:
            row.execution_id = execution_id
        else:
            db.delete(row)
        db.commit()


# ── Plan, preview, start ──────────────────────────────────────────────────────

def _utc(text: Optional[str]) -> Optional[datetime]:
    try:
        at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at


async def _prepare(execution_id: str) -> tuple[ResumePlan, list[str]]:
    """The checked plan for a run, and what to tell the person first."""
    from app.services.workflow_engine import engine, executions

    detail = await executions.fetch_execution(execution_id, with_steps=False)
    if detail is None:
        raise LookupError(f"Execution {execution_id} not found")
    if detail.status not in RESUMABLE_STATUSES:
        raise ResumeUnavailable("Only a run that failed or was stopped can be resumed.")
    if detail.resumed_as:
        raise ResumeUnavailable("This run has already been resumed.")
    definition = await asyncio.to_thread(engine.get_workflow, detail.workflow_name)

    if detail.source == "local":
        run = engine.get_execution(execution_id)
        if run.version is not None:
            from app.verification import promotion

            pinned = await asyncio.to_thread(promotion.pinned, run.workflow_name)
            if pinned is None:
                raise ResumeUnavailable("The workflow no longer has a live version. Start a new run.")
            if pinned["blocked"]:
                raise ResumeUnavailable(pinned["blocked"])
            definition = pinned["definition"]
        if definition is None:
            raise ResumeUnavailable("The workflow this run belongs to no longer exists.")
        now = step_index(definition)
        plan = plan_local(run, now)
        return plan, check_unchanged(plan, now)

    now = await asyncio.to_thread(published_index, detail.workflow_name)
    if not now:
        if definition is None:
            raise ResumeUnavailable("The workflow this run belongs to is not known to this app.")
        now = step_index(definition)
    if not await asyncio.to_thread(_module_can_resume, detail.workflow_name):
        raise ResumeUnavailable(_PUBLISH_AGAIN)
    started = _utc(detail.start_time)
    then = await asyncio.to_thread(published_index, detail.workflow_name, started) if started else {}
    # Not executions.fetch_history: it turns text that looks like JSON into objects,
    # and the steps must be given exactly what they had.
    history = await executions._raw_get(f"/v1/workflows/executions/{execution_id}/history",
                                        {"decode_payloads": "true"}, timeout=60.0)
    events = history.get("events") if isinstance(history, dict) else history
    plan = plan_from_history(events or [], execution_id=execution_id, workflow_name=detail.workflow_name,
                             index=now, then=then, deployment=detail.deployment_name)
    return plan, check_unchanged(plan, now)


async def preview(execution_id: str) -> dict:
    """Whether a run can be resumed, from which step, and what would be reused."""
    try:
        plan, warnings = await _prepare(execution_id)
    except ResumeUnavailable as e:
        return {"available": False, "reason": str(e), "step_id": None, "reused_steps": [], "warnings": []}
    return {"available": True, "reason": None, "step_id": plan.step_id, "reused_steps": plan.completed,
            "warnings": warnings}


async def start(execution_id: str) -> dict:
    """Resume a run. Returns the new run's id, workflow and where it runs."""
    plan, _ = await _prepare(execution_id)
    from app.routes.workflows import _require_prerequisites
    from app.services.workflow_engine import engine

    definition = await asyncio.to_thread(engine.get_workflow, plan.workflow_name)
    if definition is not None:
        await _require_prerequisites(definition)
    await asyncio.to_thread(_claim, plan)
    try:
        new_id = _start_local(plan) if plan.source == "local" else await _start_on_mistral(plan)
    except BaseException:
        await asyncio.to_thread(_settle, execution_id, None)
        raise
    await asyncio.to_thread(_settle, execution_id, new_id)
    logger.info("Run %s resumed as %s from step '%s' (%d step(s) reused)",
                execution_id, new_id, plan.step_id, len(plan.completed))
    return {"execution_id": new_id, "resumed_from": execution_id, "workflow_name": plan.workflow_name,
            "step_id": plan.step_id, "reused_steps": plan.completed, "source": plan.source}


def reused_results(plan: ResumePlan) -> list[StepResult]:
    return [StepResult(step_id=s, status="completed", output=plan.output_of(s), reused=True, duration_ms=0.0,
                       output_preview=_preview(plan.output_of(s))) for s in plan.completed]


def _start_local(plan: ResumePlan) -> str:
    from app.core.runtime import spawn
    from app.services.workflow_engine import engine
    from app.services.workflow_engine.models import WorkflowStatus

    new_id = str(uuid.uuid4())
    # Visible from the first poll, before the task below has run.
    engine._execution_store[new_id] = WorkflowRun(
        execution_id=new_id, workflow_name=plan.workflow_name, status=WorkflowStatus.RUNNING,
        start_time=datetime.now(timezone.utc), variables=plan.run_variables(), version=plan.version,
        step_results=reused_results(plan), resumed_from=plan.from_execution_id,
        root_execution_id=plan.root_execution_id)

    async def go() -> None:
        try:
            await engine.execute_workflow(plan.workflow_name, plan.run_variables(), execution_id=new_id,
                                          use_draft=plan.version is None, resume=plan)
        except Exception as e:  # noqa: BLE001 — recorded on the run by the engine
            logger.error("Resumed run %s failed: %s", new_id, e)
            run = engine._execution_store.get(new_id)
            if run is not None and run.status == WorkflowStatus.RUNNING:
                run.status, run.end_time = WorkflowStatus.FAILED, datetime.now(timezone.utc)
                run.result = {"error": str(e)}

    spawn(go(), name=f"workflow:{plan.workflow_name}:{new_id}")
    return new_id


async def _start_on_mistral(plan: ResumePlan) -> str:
    from app.routes.workflows import mistral_execute, worker_deployment

    variables = plan.run_variables()
    try:
        data = await mistral_execute(
            plan.workflow_name, variables, plan.deployment or worker_deployment(),
            resume={"step_id": plan.step_id, "completed": plan.completed, "group_done": plan.group_done,
                    "variables": variables})
    except RuntimeError as e:
        # Mistral checks the input against the published module's schema, where only
        # a module that can resume allows null variables.
        if "WF_1002" in str(e) and "variables" in str(e):
            raise ResumeUnavailable(_PUBLISH_AGAIN) from e
        raise
    new_id = data.get("execution_id") or data.get("id")
    if not new_id:
        raise RuntimeError("Mistral accepted the run but returned no execution id.")
    return str(new_id)
