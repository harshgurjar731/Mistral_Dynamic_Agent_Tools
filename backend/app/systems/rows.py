"""
Rows matching a scenario's preconditions (design §6.9, §12.2).

A scenario says "a shipment in status shipped with no customer receipt"; the
scenario builder turns that into conditions and asks for real rows, so test
inputs are built from records that exist (a copy's, or the live system's in
read-only form) rather than invented.

Conditions are a dict ``{field: value}`` or ``{field: {"op": value}}`` with
ops ``eq ne lt le gt ge in not_in is_null like``. Field names are checked
against the catalog; values are always bound parameters. ``absent`` takes
``[{"entity", "on": {child_field: parent_field}}]`` — rows with no related
row in that entity (NOT EXISTS). PII fields come back masked unless the call
reads a copy (already masked).
"""

from __future__ import annotations

from typing import Any, Optional

_OPS = {"eq", "ne", "lt", "le", "gt", "ge", "in", "not_in", "is_null", "like"}
MAX_ROWS = 100


class RowsError(ValueError):
    pass


def _check_field(entity: dict, name: str) -> dict:
    found = next((f for f in entity.get("fields") or [] if f.get("name") == name), None)
    if found is None:
        raise RowsError(f"{entity['name']} has no field {name}.")
    return found


def _check_value(entity: dict, f: dict, value: Any) -> None:
    domain = f.get("domain") or {}
    values = value if isinstance(value, (list, tuple)) else [value]
    if domain.get("kind") == "enum":
        bad = [v for v in values if v is not None and v not in domain.get("values", [])]
        if bad:
            raise RowsError(f"{entity['name']}.{f['name']} cannot be {bad[0]!r}; it is one of "
                            f"{', '.join(map(str, domain['values']))}.")


def find_rows(connection: str, entity_name: str, where: Optional[dict] = None, *,
              absent: Optional[list] = None, limit: int = 5, order_by: Optional[str] = None,
              copy_set: Optional[str] = None, masked_values: Optional[set] = None) -> list[dict]:
    """``masked_values``, when given, collects every value this read masked (a live
    read masks PII fields), so a caller can tell a masked value from a real one."""
    from sqlalchemy import MetaData, Table, and_, create_engine, exists, not_, select
    from sqlalchemy.pool import NullPool

    from app.auth.context import current_workspace_id
    from app.systems import catalog, copies, masking
    from app.systems.discovery import _engine_for

    entity = catalog.entity(connection, entity_name)
    if entity is None:
        raise RowsError(f"{connection} has no entity {entity_name} in the catalog.")
    limit = max(1, min(int(limit or 5), MAX_ROWS))

    conn, engine, _engine_name, _secret, _adapter = _engine_for(connection)
    own_engine = None
    if copy_set:
        secret, why = copies.credential(copy_set, conn)
        if secret is None:
            raise RowsError(why)
        engine = own_engine = create_engine(secret.reveal(), poolclass=NullPool)
    schema = str(conn.config.get("schema_name") or "") or None
    try:
        meta = MetaData()
        table = Table(entity["name"], meta, schema=schema, autoload_with=engine)
        clauses = []
        for name, cond in (where or {}).items():
            f = _check_field(entity, name)
            col = table.c[name]
            items = cond.items() if isinstance(cond, dict) else [("eq", cond)]
            for op, value in items:
                if op not in _OPS:
                    raise RowsError(f"Unknown condition '{op}' on {name}.")
                if op in ("eq", "ne", "in", "not_in"):
                    _check_value(entity, f, value)
                if op == "eq":
                    clauses.append(col.is_(None) if value is None else col == value)
                elif op == "ne":
                    clauses.append(col.is_not(None) if value is None else col != value)
                elif op == "lt":
                    clauses.append(col < value)
                elif op == "le":
                    clauses.append(col <= value)
                elif op == "gt":
                    clauses.append(col > value)
                elif op == "ge":
                    clauses.append(col >= value)
                elif op == "in":
                    clauses.append(col.in_(list(value)))
                elif op == "not_in":
                    clauses.append(col.not_in(list(value)))
                elif op == "is_null":
                    clauses.append(col.is_(None) if value else col.is_not(None))
                elif op == "like":
                    clauses.append(col.like(str(value)))
        for spec in absent or []:
            child_entity = catalog.entity(connection, spec.get("entity", ""))
            if child_entity is None:
                raise RowsError(f"{connection} has no entity {spec.get('entity')}.")
            child = Table(child_entity["name"], meta, schema=schema, autoload_with=engine)
            on = spec.get("on") or {}
            if not on:
                raise RowsError("An 'absent' condition needs 'on': {child_field: parent_field}.")
            joins = []
            for child_field, parent_field in on.items():
                _check_field(child_entity, child_field)
                _check_field(entity, parent_field)
                joins.append(child.c[child_field] == table.c[parent_field])
            clauses.append(not_(exists(select(1).select_from(child).where(and_(*joins)))))
        query = select(table)
        if clauses:
            query = query.where(and_(*clauses))
        key = order_by or next(iter(entity.get("business_key") or entity.get("primary_key") or []), None)
        if key:
            _check_field(entity, key)
            query = query.order_by(table.c[key])
        with engine.connect() as c:
            rows = [dict(r._mapping) for r in c.execute(query.limit(limit))]
    finally:
        if own_engine is not None:
            own_engine.dispose()

    from app.systems.sql_discovery import _json_safe

    rows = [{k: _json_safe(v) for k, v in r.items()} for r in rows]
    if not copy_set:
        classes = {f["name"]: f.get("pii") for f in entity.get("fields") or []
                   if f.get("pii") not in (None, "none")}
        rows = masking.mask_rows(rows, classes, masking.workspace_salt(current_workspace_id()))
        if masked_values is not None:
            masked_values.update(r[k] for r in rows for k in classes
                                 if isinstance(r.get(k), (str, int, float)) and not isinstance(r.get(k), bool))
    return rows
