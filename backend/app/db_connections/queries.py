"""
Database query activities — one saved, parameterised statement per workflow step.

A step that reads or writes the user's database is not generated code (that
code may not open a connection): it is a statement written against the real
schema at planning time (``layers.workflow.database_layer``), saved here and run
by the platform. To the rest of the workflow it is an ordinary activity: a tool
name (``dbq_…``), an input schema (the statement's ``:parameters``), an output
schema, and the standard ``{"status": "success", "data": …}`` envelope.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Any, Optional

from app.database import SessionLocal
from app.db_connections import engines
from app.db_connections.engines import EngineError
from app.db_connections.models import DatabaseQuery

logger = logging.getLogger(__name__)

PREFIX = "dbq_"
_JSON_TYPES = {"string", "integer", "number", "boolean", "array", "object"}


class QueryError(ValueError):
    """A query the store refuses; the message is for the user."""


def is_query_tool(name: str) -> bool:
    return str(name or "").split("@", 1)[0].startswith(PREFIX)


def _snake(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")[:48] or "query"


def _loads(raw: Optional[str]) -> dict:
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def _sql_type_to_json(sql_type: str) -> str:
    t = str(sql_type or "").lower()
    if any(k in t for k in ("int", "serial")):
        return "integer"
    if any(k in t for k in ("numeric", "decimal", "float", "double", "real", "money")):
        return "number"
    if "bool" in t or t == "bit":
        return "boolean"
    if "json" in t:
        return "object"
    return "string"


def output_schema_for(columns: list[dict], *, returns: str, mode: str) -> dict:
    """The success envelope's ``data`` for a statement returning ``columns``
    (``[{"name", "type"}]``, types as the database names them or JSON types)."""
    if mode == "write":
        return {"type": "object", "properties": {"rows_affected": {"type": "integer"}},
                "required": ["rows_affected"]}
    props = {}
    for c in columns or []:
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        kind = str(c.get("type") or "string").lower()
        kind = kind if kind in _JSON_TYPES else _sql_type_to_json(kind)
        props[name] = {"type": [kind, "null"]} if kind != "object" else {}
    record = {"type": "object", "properties": props}
    if returns == "one":
        return {"type": "object", "properties": {"found": {"type": "boolean"}, **props},
                "required": ["found"]}
    return {"type": "object", "properties": {
        "rows": {"type": "array", "items": record},
        "row_count": {"type": "integer"}, "truncated": {"type": "boolean"}},
        "required": ["rows", "row_count"]}


def _input_schema(sql: str, given: Optional[dict]) -> dict:
    """``given``'s properties for the statement's parameters, each one present."""
    params = engines.bound_parameters(sql)
    given = given if isinstance(given, dict) else {}
    props_in = given.get("properties") if isinstance(given.get("properties"), dict) else {}
    props = {}
    for p in params:
        spec = props_in.get(p) if isinstance(props_in.get(p), dict) else {}
        kind = spec.get("type") if spec.get("type") in _JSON_TYPES - {"object", "array"} else "string"
        props[p] = {"type": kind, "description": str(spec.get("description") or p.replace("_", " "))[:300]}
    required = [p for p in (given.get("required") or params) if p in props]
    return {"type": "object", "properties": props, "required": required or list(props)}


def to_dict(row: DatabaseQuery) -> dict:
    return {"id": row.id, "name": row.name, "description": row.description,
            "connection_name": row.connection_name, "sql": row.sql, "mode": row.mode,
            "input_schema": _loads(row.input_schema), "output_schema": _loads(row.output_schema),
            "returns": row.returns, "param_map": _loads(row.param_map),
            "output_path": row.output_path or "", "max_rows": row.max_rows,
            "workflow_name": row.workflow_name, "capability_id": row.capability_id,
            "version": row.version}


def _dig(data: Any, path: str) -> Any:
    for part in [p for p in str(path or "").split(".") if p]:
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def _place(path: str, value: Any) -> dict:
    """``{"a": {"b": value}}`` for ``a.b``."""
    parts = [p for p in str(path or "").split(".") if p]
    out: Any = value
    for part in reversed(parts):
        out = {part: out}
    return out if isinstance(out, dict) else {"result": out}


def check_param_map(sql: str, param_map: dict, input_schema: Optional[dict]) -> list[str]:
    """Problems with where each statement parameter's value comes from."""
    problems = []
    props = (input_schema or {}).get("properties") or {}
    for p in engines.bound_parameters(sql):
        path = str((param_map or {}).get(p) or p)
        root = path.split(".", 1)[0]
        if props and root not in props:
            problems.append(f":{p} reads '{path}', but the step's input has no '{root}' "
                            f"(it has: {', '.join(props) or 'nothing'}).")
    return problems


def save(*, name_hint: str, connection_name: str, sql: str, description: str = "",
         input_schema: Optional[dict] = None, output_schema: Optional[dict] = None,
         returns: str = "many", max_rows: int = engines.DEFAULT_MAX_ROWS,
         workflow_name: str = "", capability_id: str = "",
         param_map: Optional[dict] = None, output_path: str = "",
         contract_input: bool = False) -> dict:
    """Save (or reuse an identical) query activity. Raises :class:`QueryError`.

    ``contract_input``: ``input_schema`` is the step's data-contract input (its
    records), kept as it is, and ``param_map`` says where in it each statement
    parameter's value is. Otherwise the input schema is one scalar per parameter."""
    from app.db_connections import store

    conn = store.find(connection_name)
    if conn is None:
        raise QueryError(f"No database connection '{connection_name}'.")
    try:
        kind = engines.classify(sql)
    except EngineError as e:
        raise QueryError(str(e))
    if kind in ("multiple", "destructive"):
        raise QueryError("A query activity is one SELECT, INSERT, UPDATE or DELETE statement.")
    mode = "read" if kind == "read" else "write"
    if mode == "write" and conn["access"] != "read_write":
        raise QueryError(f"{conn['name']} is read-only; this step would change data.")
    returns = returns if returns in ("one", "many") else "many"
    param_map = {str(k): str(v) for k, v in (param_map or {}).items() if str(k).strip() and str(v).strip()}
    if contract_input and isinstance(input_schema, dict) and input_schema.get("properties"):
        problems = check_param_map(sql, param_map, input_schema)
        if problems:
            raise QueryError(" ".join(problems))
        schema_in = input_schema
    else:
        schema_in = _input_schema(sql, input_schema)
        param_map = {}
    schema_out = output_schema if isinstance(output_schema, dict) and output_schema else \
        output_schema_for([], returns=returns, mode=mode)
    base = PREFIX + _snake(name_hint)
    db = SessionLocal()
    try:
        existing = db.query(DatabaseQuery).filter(DatabaseQuery.name.like(f"{base}%")).all()
        for row in existing:
            if row.sql.strip() == sql.strip() and row.connection_name == conn["name"]:
                return to_dict(row)
        taken = {r.name for r in existing}
        name, n = base, 2
        while name in taken:
            name, n = f"{base}_{n}", n + 1
        row = DatabaseQuery(
            id=uuid.uuid4().hex, name=name, description=str(description or "")[:2000],
            connection_name=conn["name"], sql=sql.strip(), mode=mode,
            input_schema=json.dumps(schema_in), output_schema=json.dumps(schema_out),
            returns=returns, param_map=json.dumps(param_map),
            output_path=(output_path or "").strip()[:200] or None, max_rows=max(1, min(int(max_rows or engines.DEFAULT_MAX_ROWS),
                                                 engines.HARD_MAX_ROWS)),
            workflow_name=workflow_name or None, capability_id=capability_id or None)
        db.add(row)
        db.commit()
        db.refresh(row)
        return to_dict(row)
    finally:
        db.close()


def get(name: str) -> Optional[dict]:
    if SessionLocal is None:
        return None
    db = SessionLocal()
    try:
        row = db.query(DatabaseQuery).filter(DatabaseQuery.name == str(name or "").split("@", 1)[0]).first()
        return to_dict(row) if row else None
    finally:
        db.close()


def list_queries(connection_name: Optional[str] = None) -> list[dict]:
    db = SessionLocal()
    try:
        q = db.query(DatabaseQuery)
        if connection_name:
            q = q.filter(DatabaseQuery.connection_name == connection_name)
        return [to_dict(r) for r in q.order_by(DatabaseQuery.name).all()]
    finally:
        db.close()


def update(name: str, *, sql: Optional[str] = None, description: Optional[str] = None,
           max_rows: Optional[int] = None) -> dict:
    """Edit a saved query by hand (the Databases page). The input schema follows the SQL."""
    db = SessionLocal()
    try:
        row = db.query(DatabaseQuery).filter(DatabaseQuery.name == name).first()
        if row is None:
            raise LookupError(f"No query activity '{name}'.")
        if sql is not None and sql.strip() != row.sql:
            kind = engines.classify(sql)
            if kind in ("multiple", "destructive"):
                raise QueryError("A query activity is one SELECT, INSERT, UPDATE or DELETE statement.")
            if ("read" if kind == "read" else "write") != row.mode:
                raise QueryError("The new statement must stay a "
                                 + ("read (SELECT)." if row.mode == "read" else "write."))
            mapping = _loads(row.param_map)
            if mapping:
                # The input is the workflow's contract: it stays, the SQL must fit it.
                problems = check_param_map(sql, mapping, _loads(row.input_schema))
                if problems:
                    raise QueryError(" ".join(problems))
            row.sql = sql.strip()
            if not mapping:
                row.input_schema = json.dumps(_input_schema(row.sql, _loads(row.input_schema)))
            row.version = (row.version or 1) + 1
        if description is not None:
            row.description = description[:2000]
        if max_rows is not None:
            row.max_rows = max(1, min(int(max_rows), engines.HARD_MAX_ROWS))
        db.commit()
        db.refresh(row)
        return to_dict(row)
    except EngineError as e:
        raise QueryError(str(e))
    finally:
        db.close()


def delete(name: str) -> bool:
    db = SessionLocal()
    try:
        n = db.query(DatabaseQuery).filter(DatabaseQuery.name == name).delete()
        db.commit()
        return bool(n)
    finally:
        db.close()


# ── As a tool ─────────────────────────────────────────────────────────────


def tool_spec(name: str) -> Optional[dict]:
    """A function-tool schema for ``name`` — what step runners read parameters from."""
    q = get(name)
    if not q:
        return None
    return {"type": "function", "function": {
        "name": q["name"], "description": q["description"] or f"Query {q['connection_name']}",
        "parameters": q["input_schema"]}}


def catalogue_entry(q: dict) -> dict:
    """The planner inventory's activity shape (``layers.workflow.inventory_layer``)."""
    return {"name": q["name"], "description": q["description"],
            "parameters": (q["input_schema"] or {}).get("properties", {}),
            "required": (q["input_schema"] or {}).get("required", []),
            "output_schema": q["output_schema"], "version": None,
            "database": q["connection_name"]}


def execute(name: str, arguments: dict) -> str:
    """Run a saved query; the standard activity envelope, as JSON."""
    from app.db_connections import store
    from app.services.workflow_engine import dry_run

    q = get(name)
    if not q:
        return json.dumps({"status": "error", "error_type": "not_found",
                           "message": f"Query activity '{name}' does not exist on this platform."})
    mapping = q["param_map"] or {}
    params = {p: _dig(arguments or {}, mapping.get(p, p)) for p in engines.bound_parameters(q["sql"])}
    if mapping:
        missing = [f"{p} (from {mapping.get(p, p)})" for p, v in params.items() if v is None]
    else:
        missing = [p for p in q["input_schema"].get("required") or [] if params.get(p) in (None, "")]
    if missing:
        return json.dumps({"status": "error", "error_type": "validation_error",
                           "message": "Missing parameter(s): " + ", ".join(missing)})
    url = store.url_for(q["connection_name"], consumer=f"database_query:{q['name']}")
    if not url:
        return json.dumps({"status": "error", "error_type": "configuration_error",
                           "message": f"Database {q['connection_name']} is not connected: add "
                                      f"{store.secret_name_for(q['connection_name'])} to the vault "
                                      f"(Databases page) or to the environment."})
    conn = store.find(q["connection_name"]) or {}
    # A package without the connection row: the query's own mode decides.
    allow_write = q["mode"] == "write" and conn.get("access", "read_write") == "read_write"
    try:
        result = engines.run(url, q["sql"], params, allow_write=allow_write,
                             max_rows=q["max_rows"], dry_run=dry_run.active())
    except EngineError as e:
        return json.dumps({"status": "error", "error_type": "database_error", "message": str(e)})
    path = q["output_path"]
    if result["kind"] == "write":
        data: dict[str, Any] = {"rows_affected": result.get("rows_affected", 0)}
        if result.get("dry_run"):
            data["dry_run"] = True
        if path:
            data = _place(path, data)
    elif path:
        rows = result.get("rows") or []
        if q["returns"] == "one":
            if not rows:
                return json.dumps({"status": "error", "error_type": "not_found",
                                   "message": f"No row matched in {q['connection_name']} "
                                              f"for {json.dumps(params, default=str)[:300]}."})
            data = _place(path, rows[0])
        else:
            data = _place(path, rows)
    elif q["returns"] == "one":
        rows = result.get("rows") or []
        data = {"found": bool(rows), **(rows[0] if rows else {})}
    else:
        data = {"rows": result.get("rows") or [], "row_count": result.get("row_count", 0),
                "truncated": bool(result.get("truncated"))}
    return json.dumps({"status": "success", "data": data, "source": f"database:{q['connection_name']}"},
                      default=str)
