"""
Connection Gateway — the one component that performs I/O against the user's
systems (docs/GROUNDED_WORKFLOW_PLATFORM_DESIGN.md §4).

Phase 1 covers SQL databases. With ``GATEWAY_ENABLED`` on, every saved query
activity (``dbq_*``) a workflow step runs, and every ``query_database`` call an
agent makes, goes through here: the operation is looked up, the call is
checked against policy, the credential is resolved from the vault, writes in a
workflow run pass the idempotency ledger, a dry run simulates writes, and
every call leaves an audit record.

    context      CallContext, Mode — who calls, for which run and step, in which mode
    envelope     result and error envelopes, AdapterResult, error types
    models       gateway_connections, gateway_operations, gateway_calls, gateway_idempotency
    connections  connections, mirrored from the Databases page
    operations   operations: saved queries, built-ins, registered statements
    policy       grants and policy checks
    credentials  vault resolution with a short cache
    idempotency  the ledger, keys, recovery
    modes        live / simulate routing
    limits       concurrency, rate limits, circuit breakers
    audit        call records
    client       the call pipeline: invoke(), invoke_sync()
    adapters     sql (sql_guard: guards on the parse tree), http (egress: where a call may go;
                 openapi: discovery), web, mcp, files, mail
    recordings   record / replay
    observe      connector calls made through the Mistral SDK, checked and audited

Public API: :func:`enabled`, :func:`invoke`, :func:`invoke_sync`,
:func:`test_connection`, :func:`describe`, :func:`discover`, :func:`list_operations`.
"""

from __future__ import annotations

from typing import Optional

from app.gateway.context import CallContext, Mode, current
from app.gateway.envelope import GatewayInternalError, GatewayUsageError


def enabled() -> bool:
    """Whether data steps and agents' database tools go through the gateway."""
    from app.config import settings
    from app.verification import context as verification

    # A verification run always goes through the gateway: only it knows copies and recordings.
    return bool(getattr(settings, "GATEWAY_ENABLED", False)) or verification.active()


async def invoke(ref: str, args: Optional[dict], ctx: CallContext, **kwargs) -> dict:
    from app.gateway import client

    return await client.invoke(ref, args, ctx, **kwargs)


def invoke_sync(ref: str, args: Optional[dict], ctx: CallContext, **kwargs) -> dict:
    from app.gateway import client

    return client.invoke_sync(ref, args, ctx, **kwargs)


def test_connection(name: str, *, actor: str = "user") -> dict:
    """Test a connection with the credential the gateway would use."""
    from app.gateway import adapters, connections, credentials

    conn = connections.get(name)
    if conn is None:
        raise LookupError(f"No connection '{name}'.")
    adapter = adapters.get(conn.adapter)
    if adapter is None:
        return {"ok": False, "message": f"No adapter for {conn.adapter} connections."}
    secret, why = credentials.resolve(conn, workspace_id=conn.workspace_id, actor=actor)
    if secret is None:
        return {"ok": False, "message": why}
    result = adapter.test(conn, secret)
    return {"ok": result.ok, "message": result.message, "latency_ms": result.latency_ms, **result.detail}


def discover(name: str, *, actor: str = "user") -> dict:
    """Read what an API or connector offers and store it as operations
    (``<NAME>.<operation>``). Operations that disappeared become ``missing``."""
    from app.gateway import adapters, connections, credentials, operations
    from app.gateway.adapters.base import Secret

    conn = connections.get(name)
    if conn is None:
        raise LookupError(f"No connection '{name}'.")
    if conn.adapter == "sql":
        raise ValueError(f"{conn.name} is a database: its tables are read by the system catalog "
                         "(POST /api/systems/{name}/discover).")
    adapter = adapters.get(conn.adapter)
    if adapter is None:
        raise ValueError(f"No adapter for {conn.adapter} connections.")
    if str((conn.auth or {}).get("kind") or "none") == "none":
        secret = Secret(conn.secret_name or "", "")
    else:
        secret, why = credentials.resolve(conn, workspace_id=conn.workspace_id, actor=actor)
        if secret is None:
            raise ValueError(why)
    found = adapter.discover(conn, secret)
    items = found.get("operations") or []
    counts = operations.register_discovered(conn.name, items)
    return {"connection": conn.name, "title": found.get("title", ""), **counts,
            "operations": [f"{conn.name}.{i['name']}" for i in items]}


def describe(name: str, *, tables: Optional[list] = None) -> dict:
    """The connection's tables and columns, through its ``describe`` built-in."""
    ctx = current(actor="planner")
    return invoke_sync(f"{name}.describe", {"tables": tables} if tables else {}, ctx)


def list_operations(connection: Optional[str] = None, **filters) -> list[dict]:
    from app.gateway import adapters, connections, operations

    out = [op.to_dict() for op in operations.list_operations(connection, **filters)]
    names = [connection] if connection else [c.name for c in connections.list_connections()]
    for name in names:
        conn = connections.get(name)
        adapter = adapters.get(conn.adapter) if conn else None
        if adapter is not None:
            out += [op.to_dict() for op in adapter.builtin_operations(conn)]
    return out


__all__ = ["CallContext", "Mode", "GatewayInternalError", "GatewayUsageError", "current", "enabled",
           "invoke", "invoke_sync", "test_connection", "describe", "discover", "list_operations"]
