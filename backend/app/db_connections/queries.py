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

from app.auth import scoping
from app.auth.context import acting_for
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


def write_result_schema(statements: list) -> Optional[dict]:
    """The record a write gives back, from its parsed ``statements``
    (``sql_guard.inspect``) — what ``SqlAdapter`` returns, field for field.
    None when the statement returns rows of its own (RETURNING): those are the record."""
    from app.gateway.adapters import sql_guard

    total = {"type": "integer", "description": "Rows the write added, changed or removed, in total"}
    if len(statements) == 1:
        if statements[0].returning or not statements[0].writes:
            return None
        return {"type": "object", "properties": {"rows_affected": total}, "required": ["rows_affected"]}
    order = "; ".join(f"s{i} {sql_guard.written_table(s) or 'write'}" for i, s in enumerate(statements, 1))
    entry = {
        "id": {"type": "string", "description": "The statement: s1, s2, … in the order they run"},
        "table": {"type": "string", "description": "The table the statement writes"},
        "rows_affected": {"type": "integer", "description": "Rows this statement added, changed or removed; "
                                                            "a row skipped because it exists is not counted"}}
    returned = {c: f"s{i}" for i, s in enumerate(statements, 1) for c in s.returned}
    if returned:
        entry["returning"] = {
            "type": "array", "description": "The rows a statement returned; empty for one that returns none",
            "items": {"type": "object", "properties": {
                c: {"type": ["string", "number", "boolean", "null"], "description": f"{c}, returned by {s}"}
                for c, s in returned.items()}}}
    return {"type": "object", "required": ["rows_affected", "statements"], "properties": {
        "rows_affected": total,
        "statements": {"type": "array", "description": f"One entry per statement, in this order: {order}",
                       "items": {"type": "object", "properties": entry,
                                 "required": ["id", "table", "rows_affected"]}}}}


#: ``:s1.receipt_id`` — a write set's reference to statement 1's RETURNING
#: column, filled by the gateway, not by the step's input.
_RETURNING_REF = re.compile(r"(?<![:\w]):s\d+\.[A-Za-z_][A-Za-z0-9_]*")


def statement_parameters(sql: str) -> list[str]:
    """The ``:name`` parameters the step's input must supply, in order of first use."""
    return engines.bound_parameters(_RETURNING_REF.sub(" NULL ", str(sql or "")))


def _input_schema(sql: str, given: Optional[dict]) -> dict:
    """``given``'s properties for the statement's parameters, each one present."""
    params = statement_parameters(sql)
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
    return {"id": row.id, "workspace_id": row.workspace_id, "name": row.name, "description": row.description,
            "connection_name": row.connection_name, "sql": row.sql, "mode": row.mode,
            "input_schema": _loads(row.input_schema), "output_schema": _loads(row.output_schema),
            "returns": row.returns, "param_map": _loads(row.param_map),
            "output_path": row.output_path or "", "max_rows": row.max_rows,
            "workflow_name": row.workflow_name, "capability_id": row.capability_id,
            "version": row.version}


def _dig(data: Any, path: str) -> Any:
    for part in [p for p in str(path or "").split(".") if p]:
        # The engine keeps a step's output as JSON text ({{step_x_output}} passes
        # that text), so a path into it must read through the text.
        if isinstance(data, str) and data.lstrip()[:1] in ("{", "["):
            try:
                data = json.loads(data)
            except ValueError:
                return None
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
    for p in statement_parameters(sql):
        path = str((param_map or {}).get(p) or p)
        root = path.split(".", 1)[0]
        if props and root not in props:
            problems.append(f":{p} reads '{path}', but the step's input has no '{root}' "
                            f"(it has: {', '.join(props) or 'nothing'}).")
    return problems


def statement_kind(sql: str, connection_name: str, *, allow_write_set: bool = False) -> str:
    """``read`` or ``write`` for a query activity's SQL, checked on its parse
    tree (``gateway.adapters.sql_guard``): no DDL, no file or server access, one
    statement — or, with ``allow_write_set``, several writes run in one
    transaction (design §9.2.4). Raises :class:`QueryError` with the reason."""
    from app.config import settings
    from app.db_connections import store
    from app.gateway.adapters import sql_guard

    engine = (store.find(connection_name) or {}).get("engine") or "postgresql"
    try:
        infos = sql_guard.inspect(sql, engine, allow_write_set=allow_write_set,
                                  max_statements=int(getattr(settings, "DATA_WRITE_SET_MAX_STATEMENTS", 12) or 12))
    except sql_guard.GuardError as e:
        what = "one SELECT, INSERT, UPDATE or DELETE statement" + (
            " (or a write set: several writes run together)" if allow_write_set else "")
        raise QueryError(f"A query activity is {what}. {e}")
    return sql_guard.kind_of(infos)


def _write_sets_allowed(conn: dict) -> bool:
    from app import gateway

    return gateway.enabled() and conn.get("access") == "read_write"


def save(*, name_hint: str, connection_name: str, sql: str, description: str = "",
         input_schema: Optional[dict] = None, output_schema: Optional[dict] = None,
         returns: str = "many", max_rows: int = engines.DEFAULT_MAX_ROWS,
         workflow_name: str = "", capability_id: str = "",
         param_map: Optional[dict] = None, output_path: str = "",
         contract_input: bool = False) -> dict:
    """Save a query activity, or reuse an identical one: the same statement with the
    same input and output. Raises :class:`QueryError`.

    ``contract_input``: ``input_schema`` is the step's data-contract input (its
    records), kept as it is, and ``param_map`` says where in it each statement
    parameter's value is. Otherwise the input schema is one scalar per parameter."""
    from app.db_connections import store

    conn = store.find(connection_name)
    if conn is None:
        raise QueryError(f"No database connection '{connection_name}'.")
    kind = statement_kind(sql, conn["name"], allow_write_set=_write_sets_allowed(conn))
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
        existing = [r for r in db.query(DatabaseQuery).filter(DatabaseQuery.name.like(f"{base}%")).all()
                    if scoping.owned_here(r)]
        for row in existing:
            if row.sql.strip() == sql.strip() and row.connection_name == conn["name"] and \
                    _loads(row.input_schema) == schema_in and _loads(row.output_schema) == schema_out and \
                    _loads(row.param_map) == param_map and \
                    (row.output_path or "") == (output_path or "").strip()[:200]:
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
        row = scoping.find_named(db, DatabaseQuery, str(name or "").split("@", 1)[0])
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
        row = scoping.find_named(db, DatabaseQuery, name)
        if row is None:
            raise LookupError(f"No query activity '{name}'.")
        if sql is not None and sql.strip() != row.sql:
            from app.db_connections import store

            kind = statement_kind(sql, row.connection_name,
                                  allow_write_set=_write_sets_allowed(store.find(row.connection_name) or {}))
            if kind != row.mode:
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
        row = scoping.find_named(db, DatabaseQuery, name)
        if row is None:
            return False
        db.delete(row)
        db.commit()
        return True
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


def parameters_from(q: dict, arguments: dict) -> dict:
    """The statement's parameter values, read from the step's ``arguments``."""
    mapping = q.get("param_map") or {}
    return {p: _bindable(_dig(arguments or {}, mapping.get(p, p)))
            for p in statement_parameters(q["sql"])}


def _bindable(value: Any) -> Any:
    """A value the database driver can bind. A driver cannot bind an object, or
    a list of objects: those go as JSON text, which the statement reads with
    CAST(:param AS jsonb) (PostgreSQL) or the dialect's JSON functions. A list of
    scalars stays a list (``= ANY(:ids)``)."""
    if isinstance(value, dict) or (
            isinstance(value, (list, tuple)) and any(isinstance(v, (dict, list, tuple)) for v in value)):
        return json.dumps(value, default=str)
    return value


def shape(q: dict, result: dict, params: Optional[dict] = None) -> tuple[Optional[dict], Optional[str]]:
    """``(data, None)`` — the envelope's ``data`` for an engine ``result`` — or
    ``(None, message)`` when a single-row query found no row."""
    path = q.get("output_path") or ""
    if result.get("kind") == "write" and not result.get("columns"):
        data: dict[str, Any] = {"rows_affected": result.get("rows_affected", 0)}
        if result.get("dry_run"):
            data["dry_run"] = True
        return (_place(path, data) if path else data), None
    rows = result.get("rows") or []
    if path:
        if q.get("returns") == "one":
            if not rows:
                return None, (f"No row matched in {q.get('connection_name')} "
                              f"for {json.dumps(params or {}, default=str)[:300]}.")
            return _place(path, rows[0]), None
        return _place(path, rows), None
    if q.get("returns") == "one":
        return {"found": bool(rows), **(rows[0] if rows else {})}, None
    return {"rows": rows, "row_count": result.get("row_count", len(rows)),
            "truncated": bool(result.get("truncated"))}, None


def _contract_schema(q: dict) -> Optional[dict]:
    """The output schema to hold the query to — only a workflow's data contract
    (a query placed at ``output_path``); a hand-made query's generic envelope is not checked."""
    schema = q.get("output_schema")
    path = str(q.get("output_path") or "")
    if not path or not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        return None
    # A contract record holds the path's first part; the generic envelope
    # (rows / row_count, found) saved for a query without a contract does not.
    return schema if path.split(".", 1)[0] in schema["properties"] else None


def output_problems(q: dict, data: Any, limit: int = 6) -> list[str]:
    """Where ``data`` (shaped by :func:`shape`) breaks the query's output contract.

    Optional fields the database left NULL are dropped and values are coerced
    the way an activity's arguments are before the check, so only a real
    mismatch — a missing or renamed field, a record where a list belongs — is
    reported."""
    schema = _contract_schema(q)
    if schema is None or data is None:
        return []
    try:
        import jsonschema

        from app.services.workflow_engine.conform import conform, drop_optional_nulls_deep
    except ImportError:  # pragma: no cover
        return []
    value = conform(drop_optional_nulls_deep(data, schema), schema)
    problems = []
    for error in sorted(jsonschema.Draft7Validator(schema).iter_errors(value),
                        key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in error.absolute_path) or "output"
        got = ""
        if error.validator == "required" and isinstance(error.instance, dict):
            got = f" (the row has: {', '.join(sorted(error.instance)[:20])})"
        problems.append(f"{where}: {error.message[:200]}{got}")
        if len(problems) >= limit:
            break
    return problems


def _schema_at(schema: Any, path: str) -> Any:
    for part in [p for p in str(path or "").split(".") if p]:
        if not isinstance(schema, dict):
            return None
        schema = (schema.get("properties") or {}).get(part)
    return schema


def required_fields(schema: Any, prefix: str = "", depth: int = 0) -> list[str]:
    """Every required field of ``schema`` as a dot path (``[]`` marks a list's items)."""
    if not isinstance(schema, dict) or depth > 6:
        return []
    out: list[str] = []
    if schema.get("type") == "array" or isinstance(schema.get("items"), dict):
        return required_fields(schema.get("items"), f"{prefix}[]", depth + 1)
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    for name in schema.get("required") or []:
        path = f"{prefix}.{name}" if prefix else name
        out.append(path)
        out += required_fields(props.get(name), path, depth + 1)
    return out


def column_problems(q: dict, columns: list[str]) -> list[str]:
    """The record fields a read must select, missing from the ``columns`` it selects.
    Checked even when the trial returned no row (column names are always known)."""
    schema = _contract_schema(q)
    if schema is None or not columns:
        return []
    target = _schema_at(schema, q.get("output_path") or "")
    if q.get("returns") != "one" and isinstance(target, dict):
        target = target.get("items") if isinstance(target.get("items"), dict) else target
    if not isinstance(target, dict) or not isinstance(target.get("properties"), dict):
        return []
    have = {str(c) for c in columns}
    missing = [f for f in target.get("required") or [] if f not in have]
    if not missing:
        return []
    return [f"the statement selects {', '.join(sorted(have)[:20])}, but the record at "
            f"'{q.get('output_path')}' requires {', '.join(missing)} — alias the columns to those "
            "exact names (or compute them in SQL)"]


# ── Real values from the database (build-time checks and test scenarios) ──

_TABLE_REF = re.compile(
    r'\b(?:from|join)\s+((?:"?[A-Za-z_][\w$]*"?\.)?"?[A-Za-z_][\w$]*"?)(?:\s+(?:as\s+)?("?[A-Za-z_]\w*"?))?',
    re.I)
_NOT_ALIAS = {"on", "where", "join", "left", "right", "inner", "outer", "full", "cross", "group",
              "order", "limit", "using", "natural", "union", "having", "lateral", "select", "with",
              "offset", "fetch", "window", "set", "values", "returning", "top"}


def _unquote(name: str) -> str:
    return str(name or "").replace('"', "").replace("`", "").replace("[", "").replace("]", "")


def referenced_tables(sql: str) -> dict[str, str]:
    """``{alias or table: table}`` (lower case, schema prefix dropped) for the
    tables a statement reads (FROM / JOIN) — a best-effort reading."""
    out: dict[str, str] = {}
    body = engines._without_literals(engines._strip_comments(sql))
    for m in _TABLE_REF.finditer(body):
        table = _unquote(m.group(1)).split(".")[-1].lower()
        alias = _unquote(m.group(2) or "").lower()
        out[table] = table
        if alias and alias not in _NOT_ALIAS:
            out[alias] = table
    for m in re.finditer(r"\b(?:update|into)\s+((?:\"?\w+\"?\.)?\"?\w+\"?)", body, re.I):
        table = _unquote(m.group(1)).split(".")[-1].lower()
        out.setdefault(table, table)
    return out


def param_columns(sql: str, tables: dict[str, list[str]]) -> dict[str, tuple[str, str]]:
    """``{parameter: (table, column)}`` for parameters compared with a column
    (``col = :p``, ``t.col = :p``, ``:p = col``, ``col IN (:p)``, ``col LIKE :p``).
    ``tables`` is the schema: ``{table (lower): [column, …]}``."""
    refs = referenced_tables(sql)
    body = engines._without_literals(engines._strip_comments(sql))
    out: dict[str, tuple[str, str]] = {}
    for p in engines.bound_parameters(sql):
        found = None
        for pattern in (
                rf'(?:("?\w+"?)\.)?("?\w+"?)\s*(?:=|<>|!=|>=|<=|>|<|\bin\s*\(|\blike\b|\bilike\b)\s*:{p}\b',
                rf':{p}\s*=\s*(?:("?\w+"?)\.)?("?\w+"?)'):
            m = re.search(pattern, body, re.I)
            if m:
                found = (_unquote(m.group(1) or "").lower(), _unquote(m.group(2)))
                break
        if not found:
            continue
        qualifier, col = found
        candidates = [refs[qualifier]] if qualifier and qualifier in refs else list(dict.fromkeys(refs.values()))
        for table in candidates:
            cols = {c.lower(): c for c in tables.get(table) or []}
            if col.lower() in cols:
                out[p] = (table, cols[col.lower()])
                break
    return out


def sample_inputs(q: dict, url: str, *, schema_name: str = "", tables: Optional[dict] = None,
                  want: int = 3, probe: int = 10) -> list[dict]:
    """Parameter values that exist in the database, with what the query returns for them.

    Each parameter compared with a column gets that column's real values; the
    statement is then tried (rolled back) with up to ``probe`` combinations and
    the first ``want`` that return a row are kept: ``[{"params", "data", "rows"}]``.
    Empty when a parameter cannot be traced to a column or nothing matches."""
    from app.db_connections import store

    params = engines.bound_parameters(q["sql"])
    if not params:
        try:
            result = engines.trial(url, q["sql"], {}, max_rows=3)
        except EngineError:
            return []
        if not result.get("rows"):
            return []
        data, _ = shape(q, {**result, "kind": "read"}, {})
        return [{"params": {}, "data": data, "rows": result["rows"]}]
    tables = tables if tables is not None else store.table_columns(q["connection_name"])
    mapped = param_columns(q["sql"], tables)
    if any(p not in mapped for p in params):
        return []
    by_table: dict[str, list[str]] = {}
    for p in params:
        table, col = mapped[p]
        if col not in by_table.setdefault(table, []):
            by_table[table].append(col)
    values: dict[str, list[dict]] = {}
    for table, cols in by_table.items():
        try:
            values[table] = engines.distinct_values(url, table, cols, schema=schema_name, limit=probe)
        except EngineError as e:
            logger.info("Sample values of %s unavailable: %s", table, e)
            return []
        if not values[table]:
            return []
    found = []
    for i in range(probe):
        combo = {}
        for p in params:
            table, col = mapped[p]
            rows = values[table]
            combo[p] = rows[min(i, len(rows) - 1)].get(col)
        if found and any(f["params"] == combo for f in found):
            continue
        try:
            result = engines.trial(url, q["sql"], combo, max_rows=3)
        except EngineError:
            continue
        if result.get("rows"):
            data, _ = shape(q, {**result, "kind": "read"}, combo)
            found.append({"params": combo, "data": data, "rows": result["rows"]})
            if len(found) >= want:
                break
        if all(len(values[t]) <= i + 1 for t in values):
            break
    return found


def execute(name: str, arguments: dict, ctx=None) -> str:
    """Run a saved query; the standard activity envelope, as JSON.

    With ``GATEWAY_ENABLED`` on, the connection gateway runs it (policy,
    idempotent writes, simulated writes in a dry run, an audit record);
    ``ctx`` is the gateway call context, built from the running step when
    not given. Off, it runs directly, as before the gateway."""
    from app import gateway

    if gateway.enabled():
        from app.verification import promotion

        # A live version's run calls the query at the version it was verified with.
        envelope = gateway.invoke_sync(name, arguments or {}, ctx or gateway.current(),
                                       op_version=promotion.pinned_op_version(name))
        return json.dumps(envelope, default=str)
    return _execute_direct(name, arguments)


def _execute_direct(name: str, arguments: dict) -> str:
    from app.db_connections import store
    from app.services.workflow_engine import dry_run

    q = get(name)
    if not q:
        return json.dumps({"status": "error", "error_type": "not_found",
                           "message": f"Query activity '{name}' does not exist on this platform."})
    mapping = q["param_map"] or {}
    params = parameters_from(q, arguments)
    if mapping:
        missing = [f"{p} (from {mapping.get(p, p)})" for p, v in params.items() if v is None]
    else:
        missing = [p for p in q["input_schema"].get("required") or [] if params.get(p) in (None, "")]
    if missing:
        return json.dumps({"status": "error", "error_type": "validation_error",
                           "message": "Missing parameter(s): " + ", ".join(missing)})
    # Its own workspace's connection, when this runs without a workspace.
    with acting_for(q.get("workspace_id")):
        url = store.url_for(q["connection_name"], consumer=f"database_query:{q['name']}")
        conn = store.find(q["connection_name"]) or {}
    if not url:
        return json.dumps({"status": "error", "error_type": "configuration_error",
                           "message": f"Database {q['connection_name']} is not connected: add "
                                      f"{store.secret_name_for(q['connection_name'])} to the vault "
                                      f"(Databases page) or to the environment."})
    # A package without the connection row: the query's own mode decides.
    allow_write = q["mode"] == "write" and conn.get("access", "read_write") == "read_write"
    try:
        result = engines.run(url, q["sql"], params, allow_write=allow_write,
                             max_rows=q["max_rows"], dry_run=dry_run.active())
    except EngineError as e:
        return json.dumps({"status": "error", "error_type": "database_error", "message": str(e)})
    data, not_found = shape(q, result, params)
    if not_found:
        return json.dumps({"status": "error", "error_type": "not_found", "message": not_found})
    # The query's output is the workflow's data contract: a row that does not fit
    # it fails here, naming the query and the fields — not later, in the step
    # that reads it, as an argument error that points at the wrong place.
    if result.get("kind") == "read":
        problems = output_problems(q, data)
        if problems:
            return json.dumps({
                "status": "error", "error_type": "output_contract_error",
                "message": (f"Query activity '{q['name']}' returned data that does not match its "
                            f"output record: " + "; ".join(problems)
                            + ". Fix its SQL on the Databases page so the selected columns carry the "
                              "record's field names.")})
    return json.dumps({"status": "success", "data": data, "source": f"database:{q['connection_name']}"},
                      default=str)
