"""
What a database step's writes put in each column (design §9.3, after C4).

C4 (``sql_domains``) checks that a constant is a value the column allows. It
cannot see a statement that writes allowed values that are not the step's: the
Receive-and-verify build wrote, on a run the copies verified,

    INSERT INTO customer_receipts (receipt_id, …, received_at, acknowledged_by, …)
    SELECT (SELECT COALESCE(MAX(receipt_id), 0) FROM customer_receipts) + ROW_NUMBER() …,
           …, NOW(), 'customer', …

— every value allowed, and three of them wrong. The rules here, each a message
the SQL writer is given to fix:

* **S1 — the database numbers it.** A column with a sequence or identity default
  is left out of an INSERT (``RETURNING`` gives the number); ``MAX(col) + n``,
  ``ROW_NUMBER()`` or a literal number written to it races other writers and
  skips the sequence.
* **S2 — the step's time, not the clock.** ``NOW()`` (or ``CURRENT_TIMESTAMP`` …)
  written to a column whose name the step's input carries: the input says when
  it happened; the clock says when the workflow ran.
* **S3 — the step's value, not a constant.** A constant written to a column whose
  name the step's input carries (``acknowledged_by = 'customer'``). A column
  with a value domain (a status, a type) is exempt: setting a status is the
  write's job.

A ``COALESCE(:value, NOW())`` keeps the input first and is not reported.
"""

from __future__ import annotations

from typing import Callable, Optional

#: (table, field) → the catalog field, or None
FieldLookup = Callable[[str, str], Optional[dict]]

_CLOCK_NAMES = {"now", "current_timestamp", "localtimestamp", "current_date", "sysdate", "getdate",
                "statement_timestamp", "clock_timestamp", "transaction_timestamp", "sysdatetime",
                "utc_timestamp", "current_time", "localtime"}


def input_field_names(schema, out: Optional[set] = None) -> set[str]:
    """Every property name at any depth of a JSON schema."""
    out = out if out is not None else set()
    if isinstance(schema, dict):
        for name, sub in (schema.get("properties") or {}).items():
            out.add(str(name))
            input_field_names(sub, out)
        if isinstance(schema.get("items"), dict):
            input_field_names(schema["items"], out)
        for key in ("anyOf", "oneOf", "allOf"):
            for sub in schema.get(key) or []:
                input_field_names(sub, out)
    return out


def numbered(field: Optional[dict]) -> bool:
    """The database gives this column its value (a sequence or identity)."""
    if not field:
        return False
    default = str(field.get("default") or "").lower()
    return bool(field.get("identity")) or "nextval(" in default or "identity" in default \
        or "autoincrement" in default


def _unwrap(node):
    import sqlglot.expressions as exp

    while isinstance(node, (exp.Cast, exp.Paren, exp.Alias, exp.TryCast)):
        node = node.this
    return node


def _is_clock(node) -> bool:
    import sqlglot.expressions as exp

    node = _unwrap(node)
    clock_types = tuple(t for t in (getattr(exp, n, None) for n in (
        "CurrentTimestamp", "CurrentDate", "CurrentTime", "CurrentDatetime", "Localtimestamp")) if t)
    if clock_types and isinstance(node, clock_types):
        return True
    if isinstance(node, exp.Anonymous) and str(node.name).lower() in _CLOCK_NAMES:
        return True
    if isinstance(node, exp.Column) and not node.table and str(node.name).lower() in _CLOCK_NAMES:
        return True          # CURRENT_TIMESTAMP parsed as a bare name by some dialects
    return False


def _constant(node):
    """(True, value) for a literal string or number, else (False, None)."""
    import sqlglot.expressions as exp

    node = _unwrap(node)
    if isinstance(node, exp.Literal):
        return True, node.this
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and not node.this.is_string:
        return True, "-" + node.this.this
    return False, None


def _computes_a_number(node) -> bool:
    """MAX(...) + n, ROW_NUMBER() or a literal number: a value made up in the statement."""
    import sqlglot.expressions as exp

    node = _unwrap(node)
    if isinstance(node, exp.Literal) and not node.is_string:
        return True
    return any(isinstance(n, (exp.Max, exp.RowNumber, exp.Count)) for n in node.walk())


def problems(sql: str, dialect: str, *, input_fields: set[str], field_of: FieldLookup) -> list[str]:
    """S1–S3 problems of ``sql`` (every INSERT and UPDATE, also inside CTEs)."""
    import sqlglot
    import sqlglot.expressions as exp

    out: list[str] = []
    try:
        statements = sqlglot.parse(sql, read=dialect or None)
    except Exception:  # noqa: BLE001 — the SQL guard reports unparsable SQL
        return out
    wanted = {f.lower() for f in input_fields}

    def add(text: str) -> None:
        if text not in out:
            out.append(text)

    def check(table: str, column: str, value, inserting: bool) -> None:
        field = field_of(table, column)
        where = f"{table}.{column}"
        if inserting and numbered(field) and _computes_a_number(value):
            add(f"{where} is numbered by the database ({field.get('default') or 'identity'}): leave it "
                "out of the INSERT and read the new number with RETURNING — MAX(...) + n or ROW_NUMBER() "
                "races other writers and skips the sequence")
            return
        if column.lower() in wanted and _is_clock(value):
            add(f"{where} is set to the current time, but the step's input carries {column}: write "
                f":{column} (when it happened), not the time the workflow ran")
            return
        ok, constant = _constant(value)
        if ok and column.lower() in wanted and not (field or {}).get("domain"):
            add(f"{where} is set to the constant {constant!r}, but the step's input carries {column}: "
                f"write :{column} from the input")

    for stmt in statements:
        if stmt is None:
            continue
        for insert in stmt.find_all(exp.Insert):
            target = insert.this
            table = target.this if isinstance(target, exp.Schema) else target
            columns = [c.name for c in target.expressions] if isinstance(target, exp.Schema) else []
            if not columns or not isinstance(table, exp.Table):
                continue
            source = insert.expression
            rows = []
            if isinstance(source, exp.Values):
                rows = [row.expressions for row in source.expressions]
            elif isinstance(source, exp.Select):
                rows = [source.expressions]
            elif isinstance(source, exp.Union):
                rows = [s.expressions for s in source.find_all(exp.Select)
                        if s.find_ancestor(exp.Select) is None]
            for row in rows:
                for col, item in zip(columns, row):
                    check(table.name, col, item, inserting=True)
        for update in stmt.find_all(exp.Update):
            if not isinstance(update.this, exp.Table):
                continue
            for assignment in update.expressions:
                if isinstance(assignment, exp.EQ) and isinstance(assignment.this, exp.Column):
                    check(update.this.name, assignment.this.name, assignment.expression, inserting=False)
    return out


def for_connection(connection: str, sql: str, input_fields: set[str]) -> list[str]:
    """S1–S3 problems of ``sql`` against the catalog of ``connection`` ([] without one)."""
    from app.systems import catalog

    system = catalog.system(connection)
    if not system or system.get("discovery_status") != "ok":
        return []
    entities = {e["name"].lower(): e for e in catalog.entities(connection)}

    def field_of(table: str, field: str) -> Optional[dict]:
        for f in (entities.get(table.lower()) or {}).get("fields") or []:
            if f["name"] == field:
                return f
        return None

    dialect = {"postgresql": "postgres", "mssql": "tsql", "mariadb": "mysql"}.get(system.get("engine") or "",
                                                                                  system.get("engine") or "")
    return problems(sql, dialect, input_fields=input_fields, field_of=field_of)
