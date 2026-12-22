"""
Observe mode (design §4.8, §19 phase 4 step 5): calls the gateway cannot make
itself, checked before and audited after.

A connector step in a workflow compiled for Mistral calls the connector
through the Workflows SDK, which carries the triggering user's credentials;
the gateway cannot sit in that path. Instead, :func:`connector_call` wraps
the SDK call:

1. **before**: the connector's gateway connection (``<CONNECTOR NAME>``,
   adapter ``mcp``), if one exists, must not be disabled; the tool's
   operation, if registered, must not be disabled, and a tool that changes
   data needs a read-write connection. A refusal fails the step with the
   gateway's message, and is audited as denied.
2. **after**: one audit record with mode ``observe``, the redacted arguments
   and result, and the outcome.

The local engine's connector steps use the same wrapper, so a local run and a
compiled run leave the same audit trail. Observing never changes the call's
result, and a failure to write the audit record never fails the step.
"""

from __future__ import annotations

import dataclasses
import logging
import time
import uuid
from typing import Any, Awaitable, Callable, Optional

from app.gateway.context import CallContext, Mode

logger = logging.getLogger(__name__)


def connector_ref(config: dict) -> str:
    from app.gateway.connections import normalise_name

    name = normalise_name(str(config.get("connector_name") or config.get("connector_id") or "connector"))
    return f"{name}.{config.get('tool_name') or 'call'}"


def _ctx(actor: Optional[str] = None) -> CallContext:
    from app.gateway.context import current

    return dataclasses.replace(current(actor=actor), mode=Mode.OBSERVE)


def before(ref: str, args: dict, ctx: CallContext) -> Optional[dict]:
    """An error envelope when the call may not be made, else None."""
    from app.gateway import connections, operations
    from app.gateway.envelope import error

    connection = ref.split(".", 1)[0]
    try:
        conn = connections.get(connection)
        op = operations.resolve(ref)
    except Exception as e:  # noqa: BLE001 — observing must not stop a call it cannot check
        logger.info("Observe check of %s skipped: %s", ref, type(e).__name__)
        return None
    if conn is not None and conn.status == "disabled":
        return error("configuration_error", f"Connection {conn.name} is disabled.")
    if op is not None and op.status == "disabled":
        return error("not_permitted", f"{op.ref} is disabled.")
    if op is not None and op.writes and conn is not None and conn.access != "read_write":
        return error("not_permitted", f"Connection {conn.name} is read-only; {op.ref} would change data.")
    return None


def after(ref: str, args: dict, ctx: CallContext, envelope: dict, ms: int, *, decision: str = "allowed",
          deny: str = "") -> None:
    from app.gateway import audit, idempotency, operations

    try:
        op = operations.resolve(ref)
        audit.record(ctx=ctx, call_id=uuid.uuid4().hex, op_ref=ref, op_version=op.version if op else None,
                     effect=op.effect if op else "external", envelope=envelope, args=args,
                     args_digest=idempotency.digest(args) if isinstance(args, dict) else "", ms=ms,
                     decision=decision, deny_reason=deny)
    except Exception as e:  # noqa: BLE001 — the audit never fails the step
        logger.warning("Observe audit of %s not written: %s", ref, type(e).__name__)


def enabled() -> bool:
    from app.gateway import enabled as gateway_enabled

    return gateway_enabled()


async def connector_call(step, arguments: dict, call: Callable[[], Awaitable[Any]]) -> Any:
    """Run ``call()`` — one connector tool call — observed. Returns its raw result."""
    if not enabled():
        return await call()
    from app.gateway.envelope import error, success
    from app.services.connector_service import flatten_tool_result

    config = getattr(step, "config", None) or {}
    ref = connector_ref(config)
    ctx = _ctx()
    refused = before(ref, arguments, ctx)
    if refused is not None:
        after(ref, arguments, ctx, refused, 0, decision="denied", deny=refused["message"])
        raise PermissionError(refused["message"])
    started = time.monotonic()
    try:
        raw = await call()
    except Exception as e:
        after(ref, arguments, ctx, error("upstream_error", f"{type(e).__name__}: {str(e)[:300]}",
                                         provenance="live"), int((time.monotonic() - started) * 1000))
        raise
    try:
        data = flatten_tool_result(raw)
    except Exception:  # noqa: BLE001
        data = raw
    after(ref, arguments, ctx, success(data, source=f"observe:{ref}"), int((time.monotonic() - started) * 1000))
    return raw
