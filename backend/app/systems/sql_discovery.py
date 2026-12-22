"""
SQL discovery (design §6.4.1): what a database says about itself, never guessed.

For each table and view (within the connection's ``allowed_tables``):

* columns — catalog type (``types.from_sql``), nullability, default, length,
  precision, scale, comment; ``timestamp`` → ``datetime_naive`` and
  ``timestamptz`` → ``datetime_aware`` (this decides time handling);
* keys — primary key, unique constraints and unique indexes, foreign keys;
* CHECK constraints parsed into value domains with ``sqlglot``:
  ``col IN ('a','b')`` and PostgreSQL's ``col = ANY (ARRAY['a', 'b'])`` → enum;
  ``col > 0``, ``col >= 0 AND col <= 100``, ``BETWEEN`` → range; anything else
  is kept as text (``checks``) — the compiler cannot check constants against it;
* PostgreSQL enum types → enum;
* a business key: the first unique key whose columns end in ``_no``, ``_code``,
  ``_number`` or ``_ref``, else the primary key;
* a row estimate (``pg_class.reltuples`` on PostgreSQL, ``COUNT(*)`` elsewhere);
* samples: the most recent rows by primary key, masked (``masking.py``), with
  per-field statistics.

The result is plain data (``discover(engine, …) -> dict``); ``discovery.py``
stores it.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import logging
import uuid
from typing import Any, Optional

from app.systems import masking, types

logger = logging.getLogger(__name__)

_KEY_SUFFIXES = ("_no", "_code", "_number", "_ref", "_num", "_key")


def _json_safe(value: Any) -> Any:
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (dict, list, str, int, float, bool)) or value is None:
        return value
    return str(value)


# ── CHECK constraints → value domains ─────────────────────────────────────


def _number(node) -> Optional[float]:
    """A numeric literal under PostgreSQL's casts and parentheses (``(0)::numeric``, ``-(5)``), else None."""
    from sqlglot import exp

    sign = 1.0
    while isinstance(node, (exp.Cast, exp.Paren, exp.Neg)):
        if isinstance(node, exp.Neg):
            sign = -sign
        node = node.this
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return sign * float(node.this)
        except ValueError:
            return None
    return None


def parse_check(sqltext: str, dialect: str = "") -> Optional[dict]:
    """``{"column", "domain"}`` when the constraint constrains one column to a
    set or a range; None when it is something else (kept as text)."""
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError:  # pragma: no cover
        return None
    read = {"postgresql": "postgres", "sqlite": "sqlite", "mysql": "mysql", "mariadb": "mysql",
            "mssql": "tsql"}.get(dialect) or None
    text = (sqltext or "").strip()
    try:
        tree = sqlglot.parse_one(f"SELECT 1 WHERE {text}", read=read)
    except Exception:  # noqa: BLE001 — unparseable: kept as text
        return None
    where = tree.args.get("where")
    if where is None:
        return None
    cond = where.this
    columns = {c.name for c in cond.find_all(exp.Column)}
    if len(columns) != 1:
        return None
    column = next(iter(columns))

    # Enum: IN (…), = ANY (ARRAY[…]), or col = 'a' OR col = 'b' …
    if cond.find(exp.In) or cond.find(exp.Any) or (cond.find(exp.Or) and not cond.find(exp.GT, exp.LT,
                                                                                      exp.GTE, exp.LTE)):
        values = [lit.this for lit in cond.find_all(exp.Literal) if lit.is_string]
        if values and not cond.find(exp.Not):
            seen: list = []
            for v in values:
                if v not in seen:
                    seen.append(v)
            return {"column": column, "domain": {"kind": "enum", "values": seen, "source": "check_constraint"}}
        return None

    # Range: comparisons with numbers, joined by AND, or BETWEEN.
    domain: dict = {"kind": "range", "source": "check_constraint"}
    while isinstance(cond, exp.Paren):
        cond = cond.this
    parts = list(cond.flatten()) if isinstance(cond, exp.And) else [cond]
    for part in parts:
        if isinstance(part, exp.Paren):
            part = part.this
        if isinstance(part, exp.Between):
            low, high = _number(part.args.get("low")), _number(part.args.get("high"))
            if low is None or high is None:
                return None
            domain["min"], domain["max"] = low, high
            continue
        if isinstance(part, exp.Not) and isinstance(part.this, exp.Is):
            continue      # col IS NOT NULL: nullability, not a domain
        if not isinstance(part, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
            return None
        left, right = part.this, part.expression
        flipped = _number(left) is not None
        bound = _number(left if flipped else right)
        if bound is None:
            return None
        kind = type(part)
        if flipped:
            kind = {exp.GT: exp.LT, exp.GTE: exp.LTE, exp.LT: exp.GT, exp.LTE: exp.GTE}[kind]
        if kind in (exp.GT, exp.GTE):
            domain["min"], domain["min_exclusive"] = bound, kind is exp.GT
        else:
            domain["max"], domain["max_exclusive"] = bound, kind is exp.LT
    if "min" not in domain and "max" not in domain:
        return None
    for key in ("min", "max"):
        if isinstance(domain.get(key), float) and domain[key].is_integer():
            domain[key] = int(domain[key])
    return {"column": column, "domain": domain}


# ── Discovery ─────────────────────────────────────────────────────────────


def _business_key(primary: list, uniques: list[list]) -> list:
    for key in uniques:
        if key and all(str(c).lower().endswith(_KEY_SUFFIXES) for c in key):
            return list(key)
    for key in uniques:
        if len(key) == 1 and not str(key[0]).lower().endswith("_id"):
            return list(key)
    return list(primary)


def _enum_of(col_type) -> Optional[list]:
    values = getattr(col_type, "enums", None)
    return list(values) if values else None


def _row_estimate(connection, engine: str, table: str, schema: Optional[str]) -> Optional[int]:
    from sqlalchemy import text

    try:
        if engine == "postgresql":
            value = connection.execute(text(
                "SELECT c.reltuples::bigint FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relname = :t AND n.nspname = COALESCE(:s, current_schema())"),
                {"t": table, "s": schema}).scalar()
            if value is not None and int(value) >= 0:
                return int(value)
        quoted = connection.dialect.identifier_preparer.quote(table)
        prefix = f"{connection.dialect.identifier_preparer.quote(schema)}." if schema else ""
        return int(connection.execute(text(f"SELECT COUNT(*) FROM {prefix}{quoted}")).scalar() or 0)
    except Exception:  # noqa: BLE001 — unknown is fine
        return None


def _sample(connection, table: str, schema: Optional[str], primary: list, limit: int) -> list[dict]:
    from sqlalchemy import text

    if limit <= 0:
        return []
    prep = connection.dialect.identifier_preparer
    name = f"{prep.quote(schema)}.{prep.quote(table)}" if schema else prep.quote(table)
    order = " ORDER BY " + ", ".join(f"{prep.quote(c)} DESC" for c in primary) if primary else ""
    sql = f"SELECT * FROM {name}{order}"
    if connection.dialect.name == "mssql":
        sql = sql.replace("SELECT *", f"SELECT TOP {int(limit)} *", 1)
    else:
        sql += f" LIMIT {int(limit)}"
    try:
        result = connection.execute(text(sql))
        return [{k: _json_safe(v) for k, v in row._mapping.items()} for row in result]
    except Exception as e:  # noqa: BLE001
        logger.info("No sample of %s: %s", table, type(e).__name__)
        return []


def _stats(rows: list[dict], fields: list[str]) -> dict:
    out = {}
    n = len(rows)
    for field in fields:
        values = [r.get(field) for r in rows]
        present = [v for v in values if v is not None]
        counts: dict = {}
        for v in present:
            if isinstance(v, (str, int, float, bool)):
                counts[v] = counts.get(v, 0) + 1
        top = sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))[:10]
        entry = {"null_fraction": round(1 - len(present) / n, 3) if n else None, "distinct": len(counts),
                 "top_values": [v for v, _ in top]}
        nums = [v for v in present if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if nums:
            entry["min"], entry["max"] = min(nums), max(nums)
        out[field] = entry
    return out


def discover(engine, *, engine_name: str, schema: Optional[str] = None,
             allowed_tables: Optional[list] = None, sample_rows: int = 20, max_entities: int = 500,
             salt: str = "", overrides: Optional[dict] = None) -> dict:
    """Everything the database says about itself: ``{"entities": [...], "timezone", "truncated"}``.

    ``overrides``: ``{entity: {field: {"pii": ...}}}`` corrections to apply to the
    PII classes before masking samples."""
    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy import text

    overrides = overrides or {}
    inspector = sa_inspect(engine)
    schema = schema or None
    tables = [(t, "table") for t in inspector.get_table_names(schema=schema)]
    try:
        tables += [(v, "view") for v in inspector.get_view_names(schema=schema)]
    except NotImplementedError:
        pass
    if allowed_tables:
        allowed = {str(a).lower() for a in allowed_tables}
        tables = [(t, k) for t, k in tables if t.lower() in allowed]
    tables.sort()
    truncated = len(tables) > max_entities
    detailed = tables[:max_entities]

    timezone = None
    entities: list[dict] = []
    with engine.connect() as connection:
        if engine_name == "postgresql":
            try:
                timezone = str(connection.execute(text("SHOW timezone")).scalar() or "") or None
            except Exception:  # noqa: BLE001
                timezone = None
            connection.rollback()
        for table, kind in detailed:
            entity = _entity(inspector, connection, engine_name, table, kind, schema, sample_rows, salt,
                             overrides.get(table) or {})
            entities.append(entity)
            if engine_name == "postgresql":
                connection.rollback()
    for table, kind in tables[max_entities:]:
        entities.append({"name": table, "kind": kind, "fields": [], "partial": True})
    return {"entities": entities, "timezone": timezone, "truncated": truncated, "engine": engine_name}


def _entity(inspector, connection, engine_name: str, table: str, kind: str, schema: Optional[str],
            sample_rows: int, salt: str, overrides: dict) -> dict:
    columns = inspector.get_columns(table, schema=schema)
    try:
        primary = list((inspector.get_pk_constraint(table, schema=schema) or {}).get("constrained_columns")
                       or [])
    except Exception:  # noqa: BLE001 — views
        primary = []
    uniques: list[list] = []
    try:
        uniques += [list(u.get("column_names") or []) for u in inspector.get_unique_constraints(table, schema=schema)]
    except (NotImplementedError, Exception):  # noqa: BLE001
        pass
    try:
        uniques += [list(i.get("column_names") or []) for i in inspector.get_indexes(table, schema=schema)
                    if i.get("unique")]
    except (NotImplementedError, Exception):  # noqa: BLE001
        pass
    uniques = [u for i, u in enumerate(uniques) if u and u not in uniques[:i] and u != primary]
    relations = []
    try:
        for fk in inspector.get_foreign_keys(table, schema=schema):
            if fk.get("referred_table"):
                relations.append({"from_fields": list(fk.get("constrained_columns") or []),
                                  "to_entity": fk["referred_table"],
                                  "to_fields": list(fk.get("referred_columns") or []),
                                  "kind": "foreign_key"})
    except (NotImplementedError, Exception):  # noqa: BLE001
        pass
    domains: dict[str, dict] = {}
    checks: list[str] = []
    try:
        for check in inspector.get_check_constraints(table, schema=schema):
            parsed = parse_check(check.get("sqltext") or "", engine_name)
            if parsed and parsed["column"] in {c["name"] for c in columns}:
                domains[parsed["column"]] = parsed["domain"]
            elif check.get("sqltext"):
                checks.append(str(check["sqltext"]))
    except (NotImplementedError, Exception):  # noqa: BLE001
        pass
    try:
        comment = (inspector.get_table_comment(table, schema=schema) or {}).get("text")
    except (NotImplementedError, Exception):  # noqa: BLE001
        comment = None

    sample = _sample(connection, table, schema, primary, sample_rows)
    fields = []
    for col in columns:
        name = col["name"]
        mapped = types.from_sql(str(col.get("type") or ""), column=name, engine=engine_name)
        enum = _enum_of(col.get("type"))
        domain = domains.get(name) or ({"kind": "enum", "values": enum, "source": "enum_type"} if enum else None)
        values = [r.get(name) for r in sample]
        pii = (overrides.get(name) or {}).get("pii") or masking.classify(table, name, values)
        field = {"name": name, **mapped, "nullable": bool(col.get("nullable", True)),
                 "default": str(col["default"]) if col.get("default") is not None else None,
                 "pii": pii, "description": col.get("comment") or None}
        if domain:
            field["domain"] = domain
        if col.get("identity") or (col.get("autoincrement") is True and name in primary):
            field["identity"] = True        # the database numbers it (sql_semantics S1)
        for key in ("unit", "timezone"):
            if (overrides.get(name) or {}).get(key):
                field[key] = overrides[name][key]
        fields.append(field)
    classes = {f["name"]: f["pii"] for f in fields}
    masked = masking.mask_rows(sample, classes, salt)
    entity_overrides = overrides.get("_entity") or {}
    return {
        "name": table, "kind": kind, "description": comment, "fields": fields, "primary_key": primary,
        "unique_keys": uniques,
        "business_key": entity_overrides.get("business_key") or _business_key(primary, uniques),
        "relations": relations, "checks": checks,
        "row_estimate": _row_estimate(connection, engine_name, table, schema) if kind == "table" else None,
        "sample": masked, "stats": _stats(masked, [f["name"] for f in fields if f["pii"] != "secret"]),
    }
