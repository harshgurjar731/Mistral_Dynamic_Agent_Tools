"""
The idempotency ledger (design §4.11).

A write made by a workflow run has a key that does not change between
attempts of the same step:

    key = sha256(workspace | workflow | version | run_id | step_id | op_ref | item_key)

:func:`begin` claims the key before the write and says what to do:

* ``execute`` — no earlier attempt: run the write;
* ``replay``  — an earlier attempt succeeded: return its stored outcome;
* ``failed``  — an earlier attempt failed for good with the same arguments:
  return that error;
* ``busy``    — another attempt is running now (``conflict``, retryable);
* ``recover`` — an earlier attempt was interrupted (still ``in_progress``
  past the operation timeout, or its commit's fate is unknown): the caller
  runs the operation's probe and either records success or runs the write.

Two refinements of the design, both about arguments:

* the ledger keeps a digest of the arguments. A *failed* attempt followed by
  one with different arguments (the step runner's corrected retry) is not a
  replay: the old row is replaced and the write runs;
* a *succeeded* key called again with different arguments is a ``conflict``,
  not a silent replay of a different write.

A run resumed from a failed one goes on with the first run's ledger (its key
uses the first run's id): a write that run applied is replayed, not repeated. A
permanent failure recorded before the resume is not replayed — whatever caused
it may have been put right, which is why the run was resumed.

Writes outside a workflow run (console, chat agents) have no stable identity
and use no ledger.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.database import SessionLocal
from app.gateway.models import GatewayIdempotency

logger = logging.getLogger(__name__)

EXPIRY_DAYS = 30
#: How long an in-progress attempt is presumed alive, past the call's own timeout.
GRACE_SECONDS = 30
#: ``outcome`` of a row whose commit's fate is unknown.
AMBIGUOUS = "ambiguous"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def derive_key(ctx, op_ref: str, item_key: Optional[str] = None) -> Optional[str]:
    """The key for a write in a workflow run, or None outside one."""
    if not ctx.run_id:
        return None
    parts = [ctx.workspace_id or "", ctx.workflow or "", "" if ctx.version is None else str(ctx.version),
             getattr(ctx, "ledger_run_id", None) or ctx.run_id, ctx.step_id or "", op_ref, "" if item_key is None else str(item_key)]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


@dataclass
class Claim:
    action: str                       # execute | replay | failed | busy | recover
    outcome: Optional[dict] = None


def _session():
    if SessionLocal is None:
        raise RuntimeError("The platform database is not reachable.")
    return SessionLocal()


def begin(key: str, *, workspace_id: Optional[str], op_ref: str, args_digest: str,
          timeout_ms: int, now: Optional[datetime] = None, resumed_at: Optional[str] = None) -> Claim:
    now = now or _now()
    db = _session()
    try:
        from sqlalchemy.exc import IntegrityError

        db.add(GatewayIdempotency(key=key, workspace_id=workspace_id, op_ref=op_ref, status="in_progress",
                                  args_digest=args_digest, created_at=now,
                                  expires_at=now + timedelta(days=EXPIRY_DAYS)))
        try:
            db.commit()
            return Claim("execute")
        except IntegrityError:
            db.rollback()
        row = (db.query(GatewayIdempotency).filter(GatewayIdempotency.key == key)
               .execution_options(skip_workspace_scope=True).first())
        if row is None:          # removed between the insert and the read: try once more
            return begin(key, workspace_id=workspace_id, op_ref=op_ref, args_digest=args_digest,
                         timeout_ms=timeout_ms, now=now, resumed_at=resumed_at)
        stored = _loads(row.outcome)
        same_args = not row.args_digest or row.args_digest == args_digest
        if row.status == "succeeded":
            if not same_args:
                return Claim("failed", {
                    "status": "error", "error_type": "conflict", "retryable": False,
                    "message": f"This step already applied {op_ref} in this run with different values; "
                               "the gateway will not apply a second, different write under the same step.",
                    "detail": {"idempotency_key": key}})
            return Claim("replay", stored)
        if row.status == "failed_permanent":
            if same_args and not _before(row.completed_at, resumed_at):
                return Claim("failed", stored)
            _reset(db, row, args_digest, now)
            return Claim("execute")
        # in_progress
        if row.outcome == AMBIGUOUS:
            return Claim("recover")
        alive_until = row.created_at + timedelta(milliseconds=max(0, timeout_ms)) + timedelta(seconds=GRACE_SECONDS)
        if now < alive_until:
            return Claim("busy", {
                "status": "error", "error_type": "conflict", "retryable": True,
                "message": f"Another attempt of this step is still writing through {op_ref}.",
                "detail": {"idempotency_key": key}})
        return Claim("recover")
    finally:
        db.close()


def _before(completed_at: Optional[datetime], resumed_at: Optional[str]) -> bool:
    """Whether an outcome was recorded before the run was resumed."""
    if not resumed_at or completed_at is None:
        return False
    try:
        at = datetime.fromisoformat(resumed_at)
    except ValueError:
        return False
    return completed_at < (at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at)


def _reset(db, row: GatewayIdempotency, args_digest: str, now: datetime) -> None:
    row.status = "in_progress"
    row.args_digest = args_digest
    row.outcome = None
    row.effects = None
    row.created_at = now
    row.completed_at = None
    db.commit()


def restart(key: str, *, args_digest: str) -> None:
    """Claim a recovered key again before re-running its write."""
    db = _session()
    try:
        row = (db.query(GatewayIdempotency).filter(GatewayIdempotency.key == key)
               .execution_options(skip_workspace_scope=True).first())
        if row is not None:
            _reset(db, row, args_digest, _now())
    finally:
        db.close()


def _loads(raw: Optional[str]) -> Optional[dict]:
    if not raw or raw == AMBIGUOUS:
        return None
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else None
    except (TypeError, ValueError):
        return None


def complete(key: str, envelope: dict) -> None:
    """Record the attempt's outcome. Success and permanent failure are kept; a
    retryable failure removes the row so the next attempt starts clean; an
    unknown commit keeps the row for recovery by probe."""
    db = _session()
    try:
        row = (db.query(GatewayIdempotency).filter(GatewayIdempotency.key == key)
               .execution_options(skip_workspace_scope=True).first())
        if row is None:
            return
        detail = envelope.get("detail") if isinstance(envelope.get("detail"), dict) else {}
        if envelope.get("status") == "success":
            row.status = "succeeded"
            row.outcome = json.dumps(envelope, default=str)
            row.effects = json.dumps(envelope.get("effects") or [], default=str)
            row.completed_at = _now()
        elif detail.get("applied") == "unknown":
            row.outcome = AMBIGUOUS
        elif envelope.get("retryable"):
            db.delete(row)
        else:
            row.status = "failed_permanent"
            row.outcome = json.dumps(envelope, default=str)
            row.completed_at = _now()
        db.commit()
    finally:
        db.close()


def forget(key: str) -> bool:
    """Remove one ledger entry (an operator clearing an interrupted write by hand)."""
    db = _session()
    try:
        n = db.query(GatewayIdempotency).filter(GatewayIdempotency.key == key).delete()
        db.commit()
        return bool(n)
    finally:
        db.close()


def get(key: str) -> Optional[dict]:
    db = _session()
    try:
        row = db.query(GatewayIdempotency).filter(GatewayIdempotency.key == key).first()
        if row is None:
            return None
        return {"key": row.key, "op_ref": row.op_ref, "status": row.status,
                "ambiguous": row.outcome == AMBIGUOUS, "outcome": _loads(row.outcome),
                "created_at": row.created_at.isoformat() + "Z" if row.created_at else None,
                "completed_at": row.completed_at.isoformat() + "Z" if row.completed_at else None}
    finally:
        db.close()


def purge_expired(now: Optional[datetime] = None) -> int:
    db = _session()
    try:
        n = (db.query(GatewayIdempotency)
             .filter(GatewayIdempotency.expires_at < (now or _now())).delete())
        db.commit()
        return int(n or 0)
    finally:
        db.close()
