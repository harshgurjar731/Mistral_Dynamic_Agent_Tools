"""
Native tools for agents: ``query_database`` and ``describe_database``.

An agent built for a database connection is given both and told the
connection's name and tables (``build_prereqs.guidance``). Every statement goes
through ``engines.run``: one statement, read-only unless the connection is
read-write, never a schema change, never a write during a dry run, at most
``HARD_MAX_ROWS`` rows back.
"""

from __future__ import annotations

import json
import re

QUERY_TOOL = "query_database"
DESCRIBE_TOOL = "describe_database"
TOOL_KEYS = (QUERY_TOOL, DESCRIBE_TOOL)

TOOL_SPECS = {
    QUERY_TOOL: {
        "type": "function",
        "function": {
            "name": QUERY_TOOL,
            "description": (
                "Run ONE SQL statement against one of the user's connected databases and get the "
                "rows back. Use named parameters (:customer_id) for every value that comes from "
                "the conversation instead of writing it into the SQL. Read-only connections accept "
                "only SELECT. Call describe_database first if you do not know the tables."),
            "parameters": {
                "type": "object",
                "properties": {
                    "connection": {"type": "string",
                                   "description": "The connection's name, e.g. CLAIMS_DB."},
                    "sql": {"type": "string", "description": "One SQL statement."},
                    "params": {"type": "object",
                               "description": "Values for the statement's :named parameters."},
                    "max_rows": {"type": "integer", "description": "At most this many rows (default 200)."},
                },
                "required": ["connection", "sql"],
            },
        },
    },
    DESCRIBE_TOOL: {
        "type": "function",
        "function": {
            "name": DESCRIBE_TOOL,
            "description": ("List the tables and columns of one of the user's connected databases, "
                            "and whether it is read-only."),
            "parameters": {
                "type": "object",
                "properties": {
                    "connection": {"type": "string", "description": "The connection's name."},
                    "tables": {"type": "array", "items": {"type": "string"},
                               "description": "Optional: only these tables."},
                },
                "required": ["connection"],
            },
        },
    },
}

_TABLE_REF = re.compile(r"\b(?:from|join|into|update)\s+([\"`\[]?[\w.]+[\"`\]]?)", re.I)


def _outside_allowed(sql: str, allowed: list[str]) -> list[str]:
    if not allowed:
        return []
    ok = {a.lower() for a in allowed}
    refs = [m.strip('"`[]').split(".")[-1] for m in _TABLE_REF.findall(sql or "")]
    return sorted({r for r in refs if r.lower() not in ok})


async def query_database(arguments: dict) -> str:
    """With the gateway on, the statement goes through the connection's
    built-in operation — ``query`` for a read, ``execute`` for a change — so
    it is guarded, audited and simulated in a dry run. Off, it runs directly."""
    import asyncio

    from app import gateway

    if not gateway.enabled():
        return await asyncio.to_thread(_query_direct, arguments)
    from app.db_connections import store
    from app.gateway.adapters import sql_guard

    name = store.normalise_name(arguments.get("connection") or "")
    if not name or (store.find(name) is None and not _known_from_environment(name)):
        known = ", ".join(c["name"] for c in store.catalogue()) or "none"
        return json.dumps({"status": "error", "error_type": "configuration_error",
                           "message": f"No connected database named '{name}'. Connected: {known}."})
    sql = str(arguments.get("sql") or "")
    engine = ((store.find(name) or {}).get("engine")) or "postgresql"
    try:
        kind = sql_guard.kind_of(sql_guard.inspect(sql, engine))
    except sql_guard.GuardError:
        kind = "read"   # the gateway refuses it with the reason
    args = {"sql": sql}
    if isinstance(arguments.get("params"), dict):
        args["params"] = arguments["params"]
    if kind == "read" and arguments.get("max_rows") is not None:
        args["max_rows"] = arguments.get("max_rows")
    envelope = await gateway.invoke(f"{name}.{'query' if kind == 'read' else 'execute'}", args,
                                    gateway.current())
    return json.dumps(envelope, default=str)


def _known_from_environment(name: str) -> bool:
    import os

    from app.db_connections import store

    return bool(os.environ.get(store.secret_name_for(name)))


def _query_direct(arguments: dict) -> str:
    from app.db_connections import engines, store
    from app.services.workflow_engine import dry_run

    name = store.normalise_name(arguments.get("connection") or "")
    sql = str(arguments.get("sql") or "")
    conn = store.find(name)
    url = store.url_for(name, consumer=f"agent_tool:{QUERY_TOOL}:{name}") if name else None
    if not url:
        known = ", ".join(c["name"] for c in store.catalogue()) or "none"
        return json.dumps({"status": "error", "error_type": "configuration_error",
                           "message": f"No connected database named '{name}'. Connected: {known}."})
    outside = _outside_allowed(sql, (conn or {}).get("allowed_tables") or [])
    if outside:
        return json.dumps({"status": "error", "error_type": "not_allowed",
                           "message": f"{name} may only be used for its allowed tables; "
                                      f"not: {', '.join(outside)}."})
    params = arguments.get("params") if isinstance(arguments.get("params"), dict) else {}
    try:
        result = engines.run(url, sql, params,
                             allow_write=(conn or {}).get("access", "read_only") == "read_write",
                             max_rows=int(arguments.get("max_rows") or 200), dry_run=dry_run.active())
    except engines.EngineError as e:
        return json.dumps({"status": "error", "error_type": "database_error", "message": str(e)})
    except (TypeError, ValueError) as e:
        return json.dumps({"status": "error", "error_type": "validation_error", "message": str(e)})
    return json.dumps({"status": "success", "data": result, "source": f"database:{name}"}, default=str)


def describe_database(arguments: dict) -> str:
    from app.db_connections import store

    name = store.normalise_name(arguments.get("connection") or "")
    conn = store.find(name)
    if conn is None:
        known = ", ".join(c["name"] for c in store.catalogue()) or "none"
        return json.dumps({"status": "error", "error_type": "not_found",
                           "message": f"No connected database named '{name}'. Connected: {known}."})
    tables = arguments.get("tables") if isinstance(arguments.get("tables"), list) else None
    return json.dumps({"status": "success", "data": {
        "connection": conn["name"], "engine": conn["engine_label"], "database": conn["database"],
        "access": conn["access"], "allowed_tables": conn["allowed_tables"],
        "schema": store.schema_text(name, tables=tables, limit=12000)}})


EXECUTORS = {QUERY_TOOL: query_database, DESCRIBE_TOOL: describe_database}
