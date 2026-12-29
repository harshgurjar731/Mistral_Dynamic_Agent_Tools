"""
The in-process gateway client: one call, start to finish (design §4.4, §4.7.4).

Order of checks, each failure an error envelope with an audit record:

1. the operation exists, is active, and matches a pinned version;
2. its connection exists and is not disabled; an adapter serves it;
3. policy: the grant, read-only access, the mode, calls per step, hours, size;
4. the arguments match the operation's input schema;
5. rate limit and circuit breaker;
6. the credential resolves;
7. for a write in a workflow run, the idempotency ledger (a completed key
   returns its stored outcome without calling the system);
8. mode routing and the adapter, holding a concurrency slot, under the deadline;
   one credential refresh and retry after ``auth_error``;
9. the output matches the operation's output contract and the size limit;
10. secrets scrubbed from the envelope, the ledger completed, the audit written.

:func:`invoke_sync` is for code running in a worker thread (the saved-query
runner); :func:`invoke` is for coroutines and runs the same call in a thread.
``invoke`` never raises for an expected failure; a gateway defect becomes an
``internal_error`` envelope and is logged with its traceback.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
import uuid
from typing import Any, Optional

from app.auth.context import acting_for
from app.gateway import adapters, audit, connections, credentials, idempotency, limits, modes, operations, policy
from app.gateway.context import CallContext, Mode
from app.gateway.envelope import AdapterResult, GatewayUsageError, error, from_result, success

logger = logging.getLogger(__name__)

#: Callers allowed to supply their own idempotency key (design §4.7.1).
_KEY_ACTORS = ("planner", "verification")


def _scrub(envelope: dict, secrets: dict) -> dict:
    if not secrets:
        return envelope
    from app.vault.redact import scrub

    return scrub(envelope, secrets)


def _contract_message(op, problems: list[str]) -> str:
    if op.legacy_query_name:
        return (f"Query activity '{op.legacy_query_name}' returned data that does not match its output "
                f"record: " + "; ".join(problems) + ". Fix its SQL on the Databases page so the selected "
                "columns carry the record's field names.")
    return f"{op.ref} returned data that does not match its output schema: " + "; ".join(problems)


def invoke_sync(ref: str, args: Optional[dict], ctx: CallContext, *,
                idempotency_key: Optional[str] = None, op_version: Optional[int] = None,
                item_key: Optional[str] = None, grant: Optional[policy.Grant] = None) -> dict:
    """Run one call and return its envelope. Must not be called on a running
    event loop's thread: it blocks on the system."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise GatewayUsageError("gateway.invoke_sync() blocks; from a coroutine, await gateway.invoke().")
    return _invoke(ref, args, ctx, idempotency_key=idempotency_key, op_version=op_version,
                   item_key=item_key, grant=grant)


async def invoke(ref: str, args: Optional[dict], ctx: CallContext, *,
                 idempotency_key: Optional[str] = None, op_version: Optional[int] = None,
                 item_key: Optional[str] = None, grant: Optional[policy.Grant] = None) -> dict:
    return await asyncio.to_thread(_invoke, ref, args, ctx, idempotency_key=idempotency_key,
                                   op_version=op_version, item_key=item_key, grant=grant)


def _invoke(ref: str, args: Optional[dict], ctx: CallContext, *, idempotency_key: Optional[str],
            op_version: Optional[int], item_key: Optional[str], grant: Optional[policy.Grant]) -> dict:
    ctx = ctx.with_deadline()
    call_id = uuid.uuid4().hex
    started = time.monotonic()
    state: dict[str, Any] = {"secrets": {}, "key": None, "op_ref": str(ref or ""), "op_version": None,
                             "effect": None}
    if args is None:
        args = {}
    a_digest = idempotency.digest(args) if isinstance(args, dict) else ""

    def finish(envelope: dict, *, decision: str = "allowed", deny: str = "") -> dict:
        envelope = _scrub(envelope, state["secrets"])
        audit.record(ctx=ctx, call_id=call_id, op_ref=state["op_ref"], op_version=state["op_version"],
                     effect=state["effect"], envelope=envelope, args=args, args_digest=a_digest,
                     ms=int((time.monotonic() - started) * 1000), decision=decision, deny_reason=deny,
                     idempotency_key=state["key"], secrets=state["secrets"])
        return envelope

    try:
        envelope = _run(ref, args, ctx, state, finish, a_digest=a_digest, idempotency_key=idempotency_key,
                        op_version=op_version, item_key=item_key, grant=grant)
        _journal(ref, args, ctx, state, envelope, item_key=item_key, op_version=op_version)
        return envelope
    except Exception as e:  # noqa: BLE001 — a gateway defect, never the caller's problem to parse
        logger.exception("Gateway defect while calling %s", ref)
        envelope = error("internal_error", f"The gateway failed while calling {ref}: {type(e).__name__}.")
        if state.get("key"):
            # The write's fate is unknown: keep the key for recovery by probe.
            envelope["detail"] = {"applied": "unknown"}
            try:
                idempotency.complete(state["key"], envelope)
            except Exception:  # noqa: BLE001
                logger.warning("Ledger entry %s left in progress", state["key"])
        return finish(envelope)


def _journal(ref, args, ctx: CallContext, state: dict, envelope: dict, *, item_key, op_version) -> None:
    """In a verification run, note each write so the idempotency check can re-send it (§11.4)."""
    if state.get("effect") not in ("write", "external"):
        return
    from app.verification import context as verification

    check = verification.current()
    if check is None or check.resending:
        return
    check.journal.append({"ref": state.get("op_ref") or ref, "args": args, "ctx": ctx, "item_key": item_key,
                          "op_version": op_version, "step_id": ctx.step_id,
                          "connection": state.get("connection"), "mode": state.get("mode"),
                          "status": envelope.get("status"), "data": envelope.get("data"),
                          "idempotent_replay": bool(envelope.get("idempotent_replay"))})


def _run(ref, args, ctx: CallContext, state: dict, finish, *, a_digest: str, idempotency_key,
         op_version, item_key, grant) -> dict:
    if not isinstance(args, dict):
        return finish(error("validation_error", "The call's arguments must be an object."))

    # 1. The operation.
    op = operations.resolve(ref)
    if op is None:
        return finish(error("not_found", f"No operation '{ref}' — no saved query or registered "
                                         "operation has this name."))
    state.update(op_ref=op.ref, op_version=op.version, effect=op.effect)
    if op.status != "active":
        return finish(error("not_found", f"{op.ref} is {op.status}."))
    if op_version is not None and int(op_version) != int(op.version):
        # The step runs what it was built and tested against, when that was kept.
        pinned = operations.at_version(op, int(op_version))
        if pinned is None:
            return finish(error("conflict", f"{op.ref} is at version {op.version}; the step was built "
                                            f"against version {op_version}, which was not kept.",
                                retryable=False))
        op = pinned
        state.update(op_version=op.version)

    # 2. The connection and its adapter.
    with acting_for(op.workspace_id):
        conn = connections.get(op.connection) or connections.implicit(
            op.connection, access="read_write" if op.writes else "read_only")
    if conn.status == "disabled":
        return finish(error("configuration_error", f"Connection {conn.name} is disabled."))
    adapter = adapters.get(conn.adapter)
    if adapter is None:
        return finish(error("configuration_error", f"No adapter for {conn.adapter} connections."))
    if ctx.connection_modes:
        # A verification run: this connection's own mode (copy, replay or simulate).
        ctx = dataclasses.replace(ctx, mode=ctx.mode_for(conn.name))
    state["connection"] = conn.name
    state["mode"] = ctx.mode.value if isinstance(ctx.mode, Mode) else str(ctx.mode)

    # 3. Policy.
    grant = grant or policy.implicit_grant(ctx, [op.ref])
    request_bytes = len(idempotency.canonical(args))
    decision = policy.check(op, ctx, grant, conn, request_bytes=request_bytes)
    if not decision.allow:
        return finish(error(decision.error_type, decision.reason, detail={"ref": op.ref,
                                                                           "grant": grant.grant_id}),
                      decision="denied", deny=decision.reason)

    # 4. Arguments: reshaped to the input schema first, as the step runner does
    # (an earlier step's output arrives as JSON text; "5" for an integer), then checked.
    from app.services.workflow_engine.conform import argument_problems, conform_arguments

    args, _ = conform_arguments(args, op.input_schema)
    a_digest = idempotency.digest(args)
    problems = argument_problems(args, op.input_schema)
    if problems:
        return finish(error("validation_error", f"{op.ref}: the arguments do not match its input — "
                            + "; ".join(problems)))

    mode = ctx.mode if isinstance(ctx.mode, Mode) else Mode(str(ctx.mode))

    # 4b. Replay: from the recording, without a credential or the system.
    if mode == Mode.REPLAY:
        from app.gateway import recordings

        if not ctx.recording_set:
            return finish(error("configuration_error", "A replay call names no recording set.",
                                provenance="replay"))
        stored = recordings.find(ctx.recording_set, op, adapter, args)
        if stored is None:
            return finish(error("replay_miss", f"{op.ref}: no recording in '{ctx.recording_set}' for this "
                                               "request. Record it first, or add an approved recording.",
                                detail={"request": recordings.canonical(adapter, op, args)},
                                provenance="replay"))
        stored = {**stored, "provenance": "replay", "idempotent_replay": False}
        return finish(stored)

    # 5. Rate and breaker.
    wait_ms = limits.take_token(conn)
    if wait_ms:
        return finish(error("rate_limited", f"{conn.name} is rate limited; try again shortly.",
                            retry_after_ms=wait_ms))
    if limits.breaker_open(conn):
        return finish(error("upstream_error", f"{conn.name} failed repeatedly; calls are paused for a "
                                              "short while.", retryable=True))

    # 6. Credential: in copy mode the copy's, never the real system's (design §7.2).
    from app.gateway.adapters.base import Secret

    if str((conn.auth or {}).get("kind") or "") == "none":
        secret = Secret(conn.secret_name or "", "")
    elif mode == Mode.COPY:
        from app.systems import copies

        secret, why = copies.credential(ctx.copy_id, conn)
        if secret is None:
            return finish(error("copy_unavailable", why, detail={"copy_id": ctx.copy_id,
                                                                 "connection": conn.name}))
        conn = dataclasses.replace(conn, copy_id=ctx.copy_id)
    else:
        secret, why = credentials.resolve(conn, workspace_id=ctx.workspace_id, actor=ctx.actor)
        if secret is None:
            what = "Database" if conn.adapter == "sql" else "Connection"
            return finish(error("configuration_error", f"{what} {conn.name} is not connected: {why}",
                                detail={"secret_name": conn.secret_name, "connection": conn.name}))
    state["secrets"] = adapter.secret_values(secret)

    # 7. Idempotency ledger (writes in a live workflow run, and on a verification
    # run's copy, so re-running a scenario proves a write is never applied twice).
    key = None
    if op.writes and mode in (Mode.LIVE, Mode.COPY) and op.idempotency in ("ledger", "keyed"):
        key = idempotency_key if (idempotency_key and ctx.actor in _KEY_ACTORS) else \
            idempotency.derive_key(ctx, op.ref, item_key)
    if key:
        state["key"] = key
        timeout_ms = int(grant.limits.get("timeout_ms") or policy.DEFAULT_LIMITS["timeout_ms"])
        claim = idempotency.begin(key, workspace_id=ctx.workspace_id, op_ref=op.ref,
                                  args_digest=a_digest, timeout_ms=timeout_ms,
                                  resumed_at=ctx.resumed_at)
        if claim.action == "replay":
            stored = dict(claim.outcome or success(None, source=f"gateway:{op.ref}@{op.version}"))
            stored["idempotent_replay"] = True
            return finish(stored)
        if claim.action in ("failed", "busy"):
            return finish(dict(claim.outcome or error("conflict", f"{op.ref} cannot run now.")))
        if claim.action == "recover":
            happened = adapter.probe(conn, secret, op, args, ctx)
            if happened is True:
                envelope = success(_recovered_data(op), source=f"gateway:{op.ref}@{op.version}")
                envelope["recovered_by_probe"] = True
                idempotency.complete(key, envelope)
                return finish(envelope)
            if happened is None and op.idempotency != "keyed":
                return finish(error(
                    "conflict",
                    f"An earlier attempt of {op.ref} in this run was interrupted, and the gateway cannot "
                    "tell whether its change was saved (the operation has no probe). Check the data, then "
                    f"clear the ledger entry (DELETE /api/gateway/idempotency/{key}) to let it run again.",
                    detail={"idempotency_key": key}, retryable=False))
            idempotency.restart(key, args_digest=a_digest)

    # 8. Run.
    result, provenance = _call(adapter, conn, secret, op, args, ctx, key)
    if result.error_type == "auth_error" and mode != Mode.COPY:
        credentials.drop(conn, workspace_id=ctx.workspace_id)
        fresh, _ = credentials.resolve(conn, workspace_id=ctx.workspace_id, actor=ctx.actor)
        if fresh is not None and fresh.reveal() != secret.reveal():
            state["secrets"].update(adapter.secret_values(fresh))
            result, provenance = _call(adapter, conn, fresh, op, args, ctx, key)
    limits.record_outcome(conn, None if result.ok else result.error_type)

    # 9. Output.
    if result.ok:
        problems = adapter.check_output(op, result.data)
        if problems:
            result = AdapterResult.error("output_contract_error", _contract_message(op, problems))
    if result.ok:
        max_bytes = int(grant.limits.get("max_bytes") or policy.DEFAULT_LIMITS["max_bytes"])
        size = len(idempotency.canonical(result.data))
        if size > max_bytes and not op.writes:
            result = AdapterResult.error("limit_exceeded", f"{op.ref} returned {size} bytes; the step may "
                                                           f"receive at most {max_bytes}.")
        result.cost.bytes = size

    if result.ok:
        result.data = apply_masks(result.data, _masks_for(conn, grant, op, args), ctx)
    envelope = from_result(result, source=f"gateway:{op.ref}@{op.version}", provenance=provenance)
    envelope = _scrub(envelope, state["secrets"])
    if key:
        idempotency.complete(key, envelope)
    if mode == Mode.RECORD and ctx.recording_set and provenance == "live" and \
            envelope.get("error_type") not in ("timeout", "network_error", "rate_limited", "internal_error"):
        from app.gateway import recordings

        recordings.save(ctx.recording_set, op, adapter, args, envelope)
    return finish(envelope)


def _call(adapter, conn, secret, op, args, ctx, key) -> tuple[AdapterResult, str]:
    try:
        with limits.slot(conn, ctx.remaining_ms() / 1000):
            return modes.route(adapter, conn, secret, op, args, ctx, key)
    except limits.SlotTimeout:
        return AdapterResult.error("timeout", f"{conn.name} is busy: no free connection before the deadline.",
                                   retryable=True), "live"


def _recovered_data(op) -> dict:
    """The data of a write found applied by its probe: the original rows are not known."""
    from app.db_connections import queries

    body = {"rows_affected": None, "recovered_by_probe": True}
    path = (op.definition or {}).get("output_path") or ""
    return queries._place(path, body) if path else body


# ── Masks (design §4.9.3) ───────────────────────────────────────────────────

_MASKED_CALLERS = ("code", "agent")


def _tables_of(op, args: Optional[dict]) -> set:
    sql = str((op.definition or {}).get("sql") or (args or {}).get("sql") or "")
    if not sql:
        return set()
    try:
        from app.db_connections import queries

        return {t.lower().split(".")[-1] for t in queries.referenced_tables(sql)}
    except Exception:  # noqa: BLE001 — unknown tables: masks naming an entity do not apply
        return set()


def _masks_for(conn, grant, op, args) -> list[dict]:
    """The connection's and the grant's masks that apply to this operation."""
    masks = [m for m in [*((conn.policy or {}).get("masks") or []), *(getattr(grant, "masks", None) or [])]
             if isinstance(m, dict) and m.get("fields")]
    if not masks:
        return []
    tables = None
    out = []
    for m in masks:
        entity = str(m.get("entity") or "*").lower()
        if entity != "*":
            if tables is None:
                tables = _tables_of(op, args)
            if entity not in tables and not op.ref.lower().endswith("." + entity):
                continue
        out.append(m)
    return out


def apply_masks(data: Any, masks: list[dict], ctx: CallContext) -> Any:
    """``data`` with the masked fields hashed, redacted or partly hidden, when the
    caller is a code or agent step. Other callers (a data step whose result feeds a
    write, the planner, a person on the console) see real values."""
    if not masks or not str(ctx.actor or "").startswith(_MASKED_CALLERS):
        return data
    from app.systems import masking

    salt = masking.workspace_salt(ctx.workspace_id)
    how: dict[str, str] = {}
    for m in masks:
        for f in m.get("fields") or []:
            how[str(f)] = str(m.get("mask") or "hash")

    def one(value: Any, kind: str) -> Any:
        if value is None:
            return None
        if kind == "redact":
            return "[redacted]"
        if kind == "partial":
            return masking._partial(value)
        return masking._hash(value, salt)

    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: (one(v, how[k]) if k in how and not isinstance(v, (dict, list)) else walk(v))
                    for k, v in value.items()}
        if isinstance(value, list):
            # SQL results also come as {"columns": [...], "rows": [[...]]}.
            return [walk(v) for v in value]
        return value

    out = walk(data)
    if isinstance(out, dict) and isinstance(out.get("columns"), list) and isinstance(out.get("rows"), list) \
            and out["rows"] and isinstance(out["rows"][0], list):
        idx = {i: how[c] for i, c in enumerate(out["columns"]) if c in how}
        out["rows"] = [[one(v, idx[i]) if i in idx else v for i, v in enumerate(r)] for r in out["rows"]]
    return out
