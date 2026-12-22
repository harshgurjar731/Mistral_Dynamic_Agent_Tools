"""
Grants and policy (design §4.9).

A **grant** says what one caller may do: the operations, the modes, and the
per-step limits. In phase 1 there is no workflow IR yet, so grants are built
per call (:func:`implicit_grant`): a workflow step that names a saved query
is granted exactly that query; an agent's ``query_database`` is granted its
connection's ``query`` and ``execute`` built-ins. From phase 3 they come from
the IR and are stored with the workflow version.

:func:`check` applies the rules in the design's order and returns the first
refusal. Workflow rules (``app/rules``) are already applied to every tool call
by ``tool_registry._route_tool`` before it reaches the gateway, so they are
not evaluated twice here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from app.gateway.context import SUPPORTED_MODES, CallContext, Mode

DEFAULT_LIMITS = {"max_calls": 100, "max_rows": 5000, "max_bytes": 5_000_000, "timeout_ms": 30_000}
DEFAULT_MAX_REQUEST_BYTES = 2_000_000
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass
class Grant:
    grant_id: str
    operations: list
    limits: dict = field(default_factory=lambda: dict(DEFAULT_LIMITS))
    masks: list = field(default_factory=list)
    modes: list = field(default_factory=lambda: [m.value for m in SUPPORTED_MODES])
    workflow: Optional[str] = None
    step_id: Optional[str] = None


@dataclass
class Decision:
    allow: bool
    error_type: str = ""
    reason: str = ""
    retry_after_ms: Optional[int] = None


ALLOW = Decision(True)


def implicit_grant(ctx: CallContext, refs: list[str]) -> Grant:
    return Grant(grant_id=f"implicit:{uuid.uuid4().hex[:12]}", operations=list(refs),
                 workflow=ctx.workflow, step_id=ctx.step_id)


def _within_hours(spec: dict, now: datetime) -> bool:
    """``{"timezone": "Europe/Paris", "days": ["mon", …], "windows": ["08:00-18:00"]}``."""
    tz_name = str(spec.get("timezone") or "UTC")
    try:
        from zoneinfo import ZoneInfo

        local = now.astimezone(ZoneInfo(tz_name))
    except Exception:  # noqa: BLE001 — an unknown zone: UTC
        local = now.astimezone(timezone.utc)
    days = [str(d).lower()[:3] for d in spec.get("days") or _DAYS]
    if _DAYS[local.weekday()] not in days:
        return False
    windows = spec.get("windows") or ["00:00-24:00"]
    minute = local.hour * 60 + local.minute
    for window in windows:
        try:
            start, end = str(window).split("-", 1)
            h1, m1 = (int(x) for x in start.strip().split(":"))
            h2, m2 = (int(x) for x in end.strip().split(":"))
        except ValueError:
            continue
        if h1 * 60 + m1 <= minute < h2 * 60 + m2:
            return True
    return False


def check(op, ctx: CallContext, grant: Grant, conn, *, request_bytes: int = 0,
          now: Optional[datetime] = None) -> Decision:
    from app.gateway import limits

    # 1. The grant lists the operation.
    if op.ref not in grant.operations:
        where = f"Step '{ctx.step_id}'" if ctx.step_id else f"The caller ({ctx.actor})"
        return Decision(False, "not_permitted", f"{where} may not call {op.ref}.")
    # 2. Writes need a read-write connection — except on a copy, which is the
    # platform's and never the user's system (the compiler still reports a
    # plan that writes to a read-only connection, E1).
    if op.writes and conn.access != "read_write" and ctx.mode != Mode.COPY:
        return Decision(False, "not_permitted",
                        f"Connection {conn.name} is read-only; {op.ref} would change data. Change its "
                        "access to read-write" + (" on the Databases page" if conn.adapter == "sql" else "")
                        + " to allow it.")
    # 2b. Record mode stores real calls: it never changes a production system.
    if op.writes and ctx.mode == Mode.RECORD and conn.environment == "production":
        return Decision(False, "not_permitted",
                        f"{op.ref} would change {conn.name}, a production system; record mode only writes "
                        "to staging or sandbox systems.")
    # 3. The mode is granted and this gateway can run it.
    mode = ctx.mode.value if isinstance(ctx.mode, Mode) else str(ctx.mode)
    if mode not in grant.modes or Mode(mode) not in SUPPORTED_MODES:
        return Decision(False, "not_permitted", f"{op.ref} may not run in {mode} mode here.")
    # 4. Calls per step attempt.
    max_calls = int(grant.limits.get("max_calls") or DEFAULT_LIMITS["max_calls"])
    if limits.count_call(ctx, op.ref) > max_calls:
        return Decision(False, "limit_exceeded",
                        f"Step '{ctx.step_id}' has made more than {max_calls} calls to its systems.")
    # 5. Connection policy: hours, request size.
    policy = conn.policy or {}
    hours = policy.get("allowed_hours")
    if isinstance(hours, dict) and op.effect != "none" and \
            not _within_hours(hours, now or datetime.now(timezone.utc)):
        return Decision(False, "not_permitted",
                        f"{conn.name} may only be called {', '.join(hours.get('windows') or [])} "
                        f"({hours.get('timezone') or 'UTC'}).")
    max_request = int(policy.get("max_request_bytes") or DEFAULT_MAX_REQUEST_BYTES)
    if request_bytes > max_request:
        return Decision(False, "limit_exceeded",
                        f"The call's arguments are {request_bytes} bytes; {conn.name} takes at most {max_request}.")
    return ALLOW
