"""
Phase 7 — starting a workflow without anyone pressing Run.

Two kinds of trigger, one table (``workflow_triggers``, workspace-scoped):

schedule
    A cron schedule ("every Monday at 9"). Stored here; applied on Mistral
    through the Workflows schedules API (``client.workflows.schedules``) when
    the workflow is published there, under a schedule id derived from the
    trigger, so applying again replaces it. A workflow that runs only locally
    keeps its schedule stored but not running — Mistral's scheduler is what
    fires it. The planner can suggest one from the request
    (:func:`suggest_schedule`); a suggestion starts switched off.

webhook
    An outside system (Jira, Notion, a CI job, anything that can POST) starts
    the workflow: ``POST /api/hooks/workflows/{token}`` with a JSON body, which
    becomes the run's input. The token is shown once when the hook is created
    and only its SHA-256 is stored; rotating it invalidates the old one. Runs
    go through the same execute path as the Run button, in the workspace that
    owns the hook. (Mistral's own ``/v1/triggers`` / ``/v1/webhooks`` have no
    client in mistralai 2.10, so the endpoint is this backend's.)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import Boolean, Column, DateTime, String, Text
from sqlalchemy.sql import func

from app.database import Base, SessionLocal

logger = logging.getLogger(__name__)

KINDS = ("schedule", "webhook")


class WorkflowTrigger(Base):
    __tablename__ = "workflow_triggers"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(String, primary_key=True)                      # trg_<hex>
    workflow_name = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)                      # schedule | webhook
    enabled = Column(Boolean, nullable=False, default=True)
    #: schedule: {"cron", "time_zone", "input", "suggested_from"}; webhook: {"note"}
    config_json = Column(Text, nullable=False, default="{}")
    #: webhook only: sha256 of the token (the token itself is never stored).
    token_hash = Column(String, nullable=True, unique=True, index=True)
    #: schedule only: the schedule id on Mistral once applied.
    remote_schedule_id = Column(String, nullable=True)
    remote_error = Column(Text, nullable=True)
    last_fired_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


_tables_ready = False


def _session():
    global _tables_ready
    if SessionLocal is None:
        raise RuntimeError("The database is not configured")
    db = SessionLocal()
    if not _tables_ready:
        Base.metadata.create_all(db.get_bind(), tables=[WorkflowTrigger.__table__])
        _tables_ready = True
    return db


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _as_dict(row: WorkflowTrigger) -> dict:
    config = json.loads(row.config_json or "{}")
    out = {"id": row.id, "workflow_name": row.workflow_name, "kind": row.kind,
           "enabled": bool(row.enabled), **config,
           "last_fired_at": row.last_fired_at.isoformat() if row.last_fired_at else None,
           "created_at": row.created_at.isoformat() if row.created_at else None}
    if row.kind == "schedule":
        out["remote_schedule_id"] = row.remote_schedule_id
        out["remote_error"] = row.remote_error
        out["applied"] = bool(row.remote_schedule_id)
    else:
        out["path"] = "/api/hooks/workflows/<token>"
    return out


# ── Cron ────────────────────────────────────────────────────────────────────

_CRON_FIELD = re.compile(r"^(\*|\d+(-\d+)?)(/\d+)?(,(\*|\d+(-\d+)?)(/\d+)?)*$")
_DAY_NAMES = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def valid_cron(expr: str) -> bool:
    """Five fields, each ``*``, numbers, ranges, steps or lists (day names allowed)."""
    parts = (expr or "").split()
    if len(parts) != 5:
        return False
    for i, part in enumerate(parts):
        if i == 4:
            part = re.sub(r"(?i)\b(sun|mon|tue|wed|thu|fri|sat)\b", lambda m: str(_DAY_NAMES[m.group(1).lower()]), part)
        if not _CRON_FIELD.match(part):
            return False
    return True


_DAYS = {"monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4, "friday": 5,
         "saturday": 6, "sunday": 0}


def _hour(text: str) -> tuple[int, int]:
    m = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", text)
    if not m or not (m.group(3) or m.group(2) or "at " in text[max(0, m.start() - 3):m.start() + 3]):
        return 9, 0
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3) == "pm" and hour < 12:
        hour += 12
    if m.group(3) == "am" and hour == 12:
        hour = 0
    return (hour if 0 <= hour < 24 else 9), (minute if 0 <= minute < 60 else 0)


def suggest_schedule(text: str) -> Optional[dict]:
    """A cron schedule read from plain words ("every Monday at 9am", "daily",
    "every hour", "on the 1st of every month"), or None. Deterministic: no
    model call, so a plan never invents a schedule the request did not ask for."""
    t = (text or "").lower()
    if not re.search(r"\b(every|each|daily|weekly|monthly|hourly|nightly|weekday|weekdays)\b", t):
        return None
    hour, minute = _hour(t)
    cron = None
    if re.search(r"\bevery\s+(\d+)\s+minutes?\b", t):
        n = int(re.search(r"\bevery\s+(\d+)\s+minutes?\b", t).group(1))
        cron = f"*/{max(1, min(n, 59))} * * * *"
    elif re.search(r"\b(hourly|every hour|each hour)\b", t):
        cron = "0 * * * *"
    elif re.search(r"\b(weekdays?|every working day|each working day)\b", t):
        cron = f"{minute} {hour} * * 1-5"
    elif any(f"every {d}" in t or f"each {d}" in t or f"on {d}s" in t for d in _DAYS):
        days = sorted({n for d, n in _DAYS.items() if f"every {d}" in t or f"each {d}" in t
                       or f"on {d}s" in t})
        cron = f"{minute} {hour} * * {','.join(str(d) for d in days)}"
    elif re.search(r"\b(weekly|every week|each week)\b", t):
        cron = f"{minute} {hour} * * 1"
    elif re.search(r"\b(monthly|every month|each month)\b", t):
        m = re.search(r"\b(\d{1,2})(st|nd|rd|th)\b", t)
        day = int(m.group(1)) if m and 1 <= int(m.group(1)) <= 28 else 1
        cron = f"{minute} {hour} {day} * *"
    elif re.search(r"\b(daily|every day|each day|nightly|every night|every morning|each morning)\b", t):
        if "night" in t and not re.search(r"\d", t):
            hour, minute = 2, 0
        cron = f"{minute} {hour} * * *"
    if not cron or not valid_cron(cron):
        return None
    return {"cron": cron, "time_zone": "UTC"}


# ── Store ───────────────────────────────────────────────────────────────────


def list_triggers(workflow_name: Optional[str] = None) -> list[dict]:
    db = _session()
    try:
        q = db.query(WorkflowTrigger)
        if workflow_name:
            q = q.filter(WorkflowTrigger.workflow_name == workflow_name)
        return [_as_dict(r) for r in q.order_by(WorkflowTrigger.created_at).all()]
    finally:
        db.close()


def get_schedule(workflow_name: str) -> Optional[dict]:
    rows = [t for t in list_triggers(workflow_name) if t["kind"] == "schedule"]
    return rows[0] if rows else None


def set_schedule(workflow_name: str, *, cron: str, time_zone: str = "UTC",
                 input: Optional[dict] = None, enabled: bool = True,
                 suggested_from: str = "") -> dict:
    """Create or replace the workflow's schedule (one per workflow)."""
    if not valid_cron(cron):
        raise ValueError(f"'{cron}' is not a five-field cron expression")
    config = {"cron": cron.strip(), "time_zone": (time_zone or "UTC").strip(),
              "input": input or {}}
    if suggested_from:
        config["suggested_from"] = suggested_from[:300]
    db = _session()
    try:
        row = (db.query(WorkflowTrigger)
               .filter(WorkflowTrigger.workflow_name == workflow_name,
                       WorkflowTrigger.kind == "schedule").first())
        if row is None:
            row = WorkflowTrigger(id=f"trg_{uuid.uuid4().hex[:16]}", workflow_name=workflow_name,
                                  kind="schedule")
            db.add(row)
        row.config_json = json.dumps(config)
        row.enabled = bool(enabled)
        db.commit()
        return _as_dict(row)
    finally:
        db.close()


def _update(trigger_id: str, **fields) -> Optional[dict]:
    db = _session()
    try:
        row = db.get(WorkflowTrigger, trigger_id)
        if row is None:
            return None
        for key, value in fields.items():
            setattr(row, key, value)
        db.commit()
        return _as_dict(row)
    finally:
        db.close()


def delete_trigger(trigger_id: str) -> bool:
    db = _session()
    try:
        row = db.get(WorkflowTrigger, trigger_id)
        if row is None:
            return False
        db.delete(row)
        db.commit()
        return True
    finally:
        db.close()


def forget_workflow(workflow_name: str) -> int:
    db = _session()
    try:
        n = db.query(WorkflowTrigger).filter(WorkflowTrigger.workflow_name == workflow_name).delete()
        db.commit()
        return n
    finally:
        db.close()


def create_webhook(workflow_name: str, note: str = "") -> tuple[dict, str]:
    """A new webhook and its token — the only time the token is returned."""
    token = "wfh_" + secrets.token_urlsafe(32)
    db = _session()
    try:
        row = WorkflowTrigger(id=f"trg_{uuid.uuid4().hex[:16]}", workflow_name=workflow_name,
                              kind="webhook", enabled=True, token_hash=_hash(token),
                              config_json=json.dumps({"note": note[:200]} if note else {}))
        db.add(row)
        db.commit()
        return _as_dict(row), token
    finally:
        db.close()


def rotate_webhook(trigger_id: str) -> Optional[tuple[dict, str]]:
    token = "wfh_" + secrets.token_urlsafe(32)
    row = _update(trigger_id, token_hash=_hash(token))
    return (row, token) if row else None


def resolve_webhook(token: str) -> Optional[dict]:
    """The enabled webhook for ``token`` in any workspace, with its workspace id."""
    from app.auth.context import unscoped

    if not token or not token.startswith("wfh_"):
        return None
    with unscoped():
        db = _session()
        try:
            row = (db.query(WorkflowTrigger)
                   .filter(WorkflowTrigger.token_hash == _hash(token),
                           WorkflowTrigger.kind == "webhook").first())
            if row is None or not row.enabled:
                return None
            row.last_fired_at = datetime.now(timezone.utc)
            db.commit()
            return {**_as_dict(row), "workspace_id": row.workspace_id}
        finally:
            db.close()


# ── Mistral schedules ───────────────────────────────────────────────────────


def _remote_schedule_id(trigger_id: str) -> str:
    return f"wfsched-{trigger_id}"


def apply_schedule(client: Any, workflow_name: str) -> Optional[dict]:
    """Put the stored schedule on Mistral (replace), or take it off when it is
    disabled. Returns the trigger, or None when the workflow has no schedule.
    Errors are recorded on the trigger (``remote_error``), not raised."""
    schedule = get_schedule(workflow_name)
    if schedule is None:
        return None
    api = client.workflows.schedules
    remote_id = schedule.get("remote_schedule_id")
    try:
        if remote_id:
            try:
                api.unschedule_workflow(schedule_id=remote_id)
            except Exception as e:  # noqa: BLE001 — already gone is fine
                logger.debug("unschedule %s: %s", remote_id, e)
        if not schedule["enabled"]:
            return _update(schedule["id"], remote_schedule_id=None, remote_error=None)
        from app.auth.workers import current_deployment_name

        response = api.schedule_workflow(
            workflow_identifier=workflow_name,
            schedule_id=_remote_schedule_id(schedule["id"]),
            # The caller's workspace queue, as the Run button uses.
            deployment_name=current_deployment_name() or None,
            schedule={"input": schedule.get("input") or {},
                      "cron_expressions": [schedule["cron"]],
                      "time_zone_name": schedule.get("time_zone") or "UTC"},
        )
        applied = getattr(response, "schedule_id", None) or _remote_schedule_id(schedule["id"])
        logger.info("Schedule %s applied to '%s' on Mistral (%s)", schedule["cron"], workflow_name, applied)
        return _update(schedule["id"], remote_schedule_id=applied, remote_error=None)
    except Exception as e:  # noqa: BLE001 — recorded for the UI
        logger.warning("Could not apply the schedule of '%s': %s", workflow_name, e)
        return _update(schedule["id"], remote_error=str(e)[:500])


def remove_schedule(client: Any, workflow_name: str) -> bool:
    schedule = get_schedule(workflow_name)
    if schedule is None:
        return False
    if schedule.get("remote_schedule_id") and client is not None:
        try:
            client.workflows.schedules.unschedule_workflow(schedule_id=schedule["remote_schedule_id"])
        except Exception as e:  # noqa: BLE001 — local removal still happens
            logger.warning("Could not remove schedule %s on Mistral: %s",
                           schedule["remote_schedule_id"], e)
    return delete_trigger(schedule["id"])
