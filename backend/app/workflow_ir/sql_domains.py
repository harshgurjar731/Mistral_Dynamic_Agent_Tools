"""
C4 for SQL: constants written to, or compared with, a field that has a value
domain must be in the domain (design §8.4).

    UPDATE customer_order_lines SET line_status = 'shipped_late' WHERE …
        → line_status is one of open|allocated|…|delivered|returned|cancelled

Literals are found with sqlglot in INSERT … VALUES, UPDATE … SET, and
comparisons (``=``, ``<>``, ``IN``) in WHERE / ON / CASE. A column is resolved
to its table through the statement's aliases; an unqualified column belongs to
the one table in scope that has it. Bound parameters (``:status``) are not
constants and are checked by the step's input types instead.
"""

from __future__ import annotations

from typing import Callable, Optional

#: (entity, field) → domain dict or None
DomainLookup = Callable[[str, str], Optional[dict]]
#: entity → its field names
FieldsLookup = Callable[[str], set]


def _literal(node):
    import sqlglot.expressions as exp

    while isinstance(node, (exp.Cast, exp.Paren)):
        node = node.this
    if isinstance(node, exp.Literal):
        if node.is_string:
            return True, node.this
        try:
            return True, float(node.this) if "." in node.this else int(node.this)
        except ValueError:
            return True, node.this
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and not node.this.is_string:
        ok, value = _literal(node.this)
        return ok, -value if isinstance(value, (int, float)) else value
    return False, None


def _violation(domain: Optional[dict], value) -> Optional[str]:
    if not domain or value is None:
        return None
    if domain.get("kind") == "enum":
        values = domain.get("values") or []
        if value not in values and str(value) not in [str(v) for v in values]:
            return "is one of " + "|".join(str(v) for v in values)
    if domain.get("kind") == "range" and isinstance(value, (int, float)):
        lo, hi = domain.get("min"), domain.get("max")
        if lo is not None and (value <= lo if domain.get("min_exclusive") else value < lo):
            return f"must be {'>' if domain.get('min_exclusive') else '>='} {lo}"
        if hi is not None and (value >= hi if domain.get("max_exclusive") else value > hi):
            return f"must be {'<' if domain.get('max_exclusive') else '<='} {hi}"
    return None


def _values(node) -> list:
    """The constants ``node`` can produce: a literal, or the literal branches of a
    CASE / COALESCE / IF (a non-constant branch is checked by the step's inputs)."""
    import sqlglot.expressions as exp

    while isinstance(node, (exp.Cast, exp.Paren, exp.Alias)):
        node = node.this
    ok, value = _literal(node)
    if ok:
        return [value]
    out: list = []
    if isinstance(node, exp.Case):
        for branch in node.args.get("ifs") or []:
            out += _values(branch.args.get("true"))
        if node.args.get("default") is not None:
            out += _values(node.args["default"])
    elif isinstance(node, exp.If):
        out += _values(node.args.get("true"))
        if node.args.get("false") is not None:
            out += _values(node.args["false"])
    elif isinstance(node, exp.Coalesce):
        out += _values(node.this)
        for arg in node.expressions:
            out += _values(arg)
    return out


def problems(sql: str, dialect: str, domain_of: DomainLookup, fields_of: FieldsLookup) -> list[str]:
    """Every constant written to, or compared with, a column outside its domain.

    Written: ``INSERT … VALUES``, ``INSERT … SELECT`` (by position), ``UPDATE … SET``
    — including each constant branch of a CASE / COALESCE. Compared: a plain constant
    in ``=``, ``<>`` and ``[NOT] IN`` against a column, a scalar subquery's column, or
    a CTE's column traced back to its table.
    """
    import sqlglot
    import sqlglot.expressions as exp

    out: list[str] = []
    try:
        statements = sqlglot.parse(sql, read=dialect or None)
    except Exception:  # noqa: BLE001 — the SQL guard reports unparsable SQL
        return out

    def check(table: Optional[str], field: str, value) -> None:
        if not table:
            return
        domain = domain_of(table, field)
        why = _violation(domain, value)
        if why:
            text = f"{table}.{field} cannot be {value!r}; it {why}"
            if isinstance(value, str) and domain and domain.get("kind") == "enum":
                same = [v for v in domain.get("values") or [] if str(v).lower() == value.lower()]
                if same:
                    text += f" (values are case-sensitive: write {same[0]!r})"
            if text not in out:
                out.append(text)

    for stmt in statements:
        if stmt is None:
            continue
        ctes: dict = {}
        for cte in stmt.find_all(exp.CTE):
            ctes[cte.alias_or_name.lower()] = cte.this

        def sources(scope) -> dict:
            """alias → table or CTE name, for the FROM / JOIN / target of ``scope``."""
            found: dict = {}
            # sqlglot names the FROM clause "from_" in newer versions, "from" in older ones.
            parts = [scope.args.get("from_") or scope.args.get("from"), *(scope.args.get("joins") or [])]
            if isinstance(scope, (exp.Update, exp.Delete)):
                parts.append(scope.this)
            for part in parts:
                if part is None:
                    continue
                tables = [part] if isinstance(part, exp.Table) else \
                    [t for t in part.find_all(exp.Table) if t.find_ancestor(exp.Subquery, exp.Select) in
                     (None, scope) or t.parent is part]
                for t in tables:
                    found[(t.alias_or_name or t.name).lower()] = t.name
                    found.setdefault(t.name.lower(), t.name)
            return found

        def scope_of(node):
            return node.find_ancestor(exp.Select, exp.Update, exp.Delete) or stmt

        def projection(select, name: str):
            if not isinstance(select, exp.Select):
                return None
            for item in select.expressions:
                if item.alias_or_name == name:
                    return item.this if isinstance(item, exp.Alias) else item
            return None

        def resolve(column, scope, depth: int = 0) -> Optional[tuple]:
            """(table, field) a column reads, through CTEs; None when unknown."""
            if depth > 6 or not isinstance(column, exp.Column):
                return None
            names = sources(scope)
            qualifier = (column.table or "").lower()
            if qualifier:
                target = names.get(qualifier)
                candidates = [target] if target else []
            else:
                candidates = [t for t in dict.fromkeys(names.values())
                              if (t.lower() in ctes and projection(ctes[t.lower()], column.name) is not None)
                              or (t.lower() not in ctes and column.name in fields_of(t))]
            if len(candidates) != 1:
                return None
            target = candidates[0]
            if target.lower() in ctes:
                inner = projection(ctes[target.lower()], column.name)
                return resolve(inner, ctes[target.lower()], depth + 1) if isinstance(inner, exp.Column) else None
            return target, column.name

        def field_of(node) -> Optional[tuple]:
            while isinstance(node, exp.Paren):
                node = node.this
            if isinstance(node, exp.Column):
                return resolve(node, scope_of(node))
            if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select) \
                    and len(node.this.expressions) == 1:
                item = node.this.expressions[0]
                item = item.this if isinstance(item, exp.Alias) else item
                return resolve(item, node.this) if isinstance(item, exp.Column) else None
            return None

        # Every INSERT and UPDATE, also those inside data-modifying CTEs
        # (WITH r AS (INSERT … RETURNING …) …).
        for insert in stmt.find_all(exp.Insert):
            target = insert.this
            table = target.this if isinstance(target, exp.Schema) else target
            columns = [c.name for c in target.expressions] if isinstance(target, exp.Schema) else []
            source = insert.expression
            if columns and isinstance(table, exp.Table):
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
                        for value in _values(item):
                            check(table.name, col, value)
        for update in stmt.find_all(exp.Update):
            if not isinstance(update.this, exp.Table):
                continue
            for assignment in update.expressions:
                if isinstance(assignment, exp.EQ) and isinstance(assignment.this, exp.Column):
                    for value in _values(assignment.expression):
                        check(update.this.name, assignment.this.name, value)
        for cmp in stmt.find_all(exp.EQ, exp.NEQ):
            if isinstance(cmp.parent, exp.Update) and cmp in cmp.parent.expressions:
                continue          # SET assignments, checked above
            for side, other in ((cmp.this, cmp.expression), (cmp.expression, cmp.this)):
                found = field_of(side)
                if found:
                    ok, value = _literal(other)
                    if ok:   # a plain constant; a computed side (COALESCE(x, 0)) is no constant
                        check(found[0], found[1], value)
        for isin in stmt.find_all(exp.In):
            found = field_of(isin.this)
            if found:
                for item in isin.expressions:
                    ok, value = _literal(item)
                    if ok:
                        check(found[0], found[1], value)
    return out


def for_connection(connection: str, sql: str) -> list[str]:
    """C4 problems of ``sql`` against the catalog of ``connection`` ([] without a catalog)."""
    from app.systems import catalog

    system = catalog.system(connection)
    if not system or system.get("discovery_status") != "ok":
        return []
    entities = {e["name"].lower(): e for e in catalog.entities(connection)}

    def fields_of(table: str) -> set:
        return {f["name"] for f in (entities.get(table.lower()) or {}).get("fields") or []}

    def domain_of(table: str, field: str) -> Optional[dict]:
        for f in (entities.get(table.lower()) or {}).get("fields") or []:
            if f["name"] == field:
                return f.get("domain")
        return None

    dialect = {"postgresql": "postgres", "mssql": "tsql", "mariadb": "mysql"}.get(system.get("engine") or "",
                                                                                  system.get("engine") or "")
    return problems(sql, dialect, domain_of, fields_of)
