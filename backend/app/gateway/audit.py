"""
Audit records (design §4.13): one ``gateway_calls`` row per call, allowed or denied.

Previews of the arguments and the result are kept for
``GATEWAY_AUDIT_PREVIEW_DAYS``, at most 2 KB each, with every resolved secret
value replaced by ``[vault:NAME]``; rows are kept for ``GATEWAY_AUDIT_DAYS``.
Writing the record never fails the call: a record that cannot be written is
logged (without its previews) instead.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.database import SessionLocal
from app.gateway.models import GatewayCall

logger = logging.getLogger(__name__)

PREVIEW_BYTES = 2048


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def preview(value: Any, secrets: Optional[dict] = None) -> str:
    from app.vault.redact import scrub

    try:
        text = json.dumps(value, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    text = scrub(text, secrets or {})
    if len(text.encode("utf-8")) > PREVIEW_BYTES:
        text = text.encode("utf-8")[:PREVIEW_BYTES - 1].decode("utf-8", "ignore") + "…"
    return text


def record(*, ctx, call_id: str, op_ref: str, op_version: Optional[int], effect: Optional[str],
           envelope: dict, args: Any, args_digest: str, ms: int, decision: str = "allowed",
           deny_reason: str = "", idempotency_key: Optional[str] = None,
           secrets: Optional[dict] = None) -> None:
    if SessionLocal is None:
        return
    mode = getattr(ctx.mode, "value", ctx.mode)
    data = envelope.get("data")
    rows = None
    if isinstance(data, dict):
        rows = data.get("row_count") if isinstance(data.get("row_count"), int) else data.get("rows_affected")
    cost = envelope.get("cost") or {}
    try:
        size = len(json.dumps(data, default=str)) if data is not None else 0
    except (TypeError, ValueError):
        size = 0
    db = SessionLocal()
    try:
        db.add(GatewayCall(
            id=uuid.uuid4().hex, workspace_id=ctx.workspace_id, call_id=call_id, trace_id=ctx.trace_id,
            actor=ctx.actor, workflow=ctx.workflow, version=ctx.version, run_id=ctx.run_id,
            step_id=ctx.step_id, attempt=ctx.attempt, op_ref=op_ref, op_version=op_version,
            mode=str(mode), effect=effect, decision=decision, deny_reason=(deny_reason or None),
            status=str(envelope.get("status") or "error"), error_type=envelope.get("error_type"),
            message=preview(envelope.get("message"), secrets)[:1000] if envelope.get("message") else None,
            rows=rows if isinstance(rows, int) else cost.get("rows"), bytes=size,
            ms=int(ms), idempotency_key=idempotency_key,
            idempotent_replay=bool(envelope.get("idempotent_replay")), args_digest=args_digest,
            args_preview=preview(args, secrets),
            result_preview=preview(data if envelope.get("status") == "success" else envelope.get("detail"), secrets),
            provenance=envelope.get("provenance"), created_at=_now()))
        db.commit()
    except Exception as e:  # noqa: BLE001 — the call's outcome stands
        db.rollback()
        logger.warning("Gateway audit record for %s (call %s) not written: %s", op_ref, call_id,
                       type(e).__name__)
    finally:
        db.close()


def _to_dict(row: GatewayCall) -> dict:
    return {"id": row.id, "call_id": row.call_id, "trace_id": row.trace_id, "actor": row.actor,
            "workflow": row.workflow, "version": row.version, "run_id": row.run_id,
            "step_id": row.step_id, "attempt": row.attempt, "op_ref": row.op_ref,
            "op_version": row.op_version, "mode": row.mode, "effect": row.effect,
            "decision": row.decision, "deny_reason": row.deny_reason, "status": row.status,
            "error_type": row.error_type, "message": row.message, "rows": row.rows,
            "bytes": row.bytes, "ms": row.ms, "idempotency_key": row.idempotency_key,
            "idempotent_replay": bool(row.idempotent_replay), "args_digest": row.args_digest,
            "args_preview": row.args_preview, "result_preview": row.result_preview,
            "provenance": row.provenance,
            "created_at": row.created_at.isoformat() + "Z" if row.created_at else None}


def list_calls(*, run_id: Optional[str] = None, step_id: Optional[str] = None,
               op_ref: Optional[str] = None, limit: int = 200) -> list[dict]:
    if SessionLocal is None:
        return []
    db = SessionLocal()
    try:
        q = db.query(GatewayCall)
        if run_id:
            q = q.filter(GatewayCall.run_id == run_id)
        if step_id:
            q = q.filter(GatewayCall.step_id == step_id)
        if op_ref:
            q = q.filter(GatewayCall.op_ref == op_ref)
        rows = q.order_by(GatewayCall.created_at.desc()).limit(max(1, min(int(limit), 1000))).all()
        return [_to_dict(r) for r in reversed(rows)]
    finally:
        db.close()


def purge(now: Optional[datetime] = None) -> dict:
    """Drop rows past ``GATEWAY_AUDIT_DAYS`` and previews past ``GATEWAY_AUDIT_PREVIEW_DAYS``."""
    from app.config import settings

    if SessionLocal is None:
        return {"rows": 0, "previews": 0}
    now = now or _now()
    days = int(getattr(settings, "GATEWAY_AUDIT_DAYS", 90) or 0)
    preview_days = int(getattr(settings, "GATEWAY_AUDIT_PREVIEW_DAYS", 14) or 0)
    db = SessionLocal()
    try:
        rows = 0
        if days > 0:
            rows = db.query(GatewayCall).filter(GatewayCall.created_at < now - timedelta(days=days)).delete()
        previews = 0
        if preview_days > 0:
            previews = (db.query(GatewayCall)
                        .filter(GatewayCall.created_at < now - timedelta(days=preview_days),
                                GatewayCall.args_preview.isnot(None))
                        .update({GatewayCall.args_preview: None, GatewayCall.result_preview: None},
                                synchronize_session=False))
        db.commit()
        return {"rows": int(rows or 0), "previews": int(previews or 0)}
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.info("Gateway audit purge skipped: %s", e)
        return {"rows": 0, "previews": 0}
    finally:
        db.close()
