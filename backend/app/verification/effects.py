"""
What each step of a workflow reads and writes (design §8.6), from its operation.

A data step's saved query or registered statement is parsed (sqlglot, the
dialect of its connection) into the tables and fields each statement reads
and writes; an API step's operation carries its effect. Agents, code and
connector steps are described by kind only (an agent's database tool is
checked by the gateway at the call, not here).

Used by the verifier (which tables to snapshot, which step wrote a table), the
coverage targets, the version manifest (fingerprints of what a version
depends on) and drift impact (does a removed field appear in a statement).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class StepEffects:
    step_id: str
    kind: str                                   # data | api | connector | agent | code | transform | decision | other
    ref: str = ""                               # the gateway operation
    connection: str = ""
    effect: str = "none"                        # read | write | external | none | unknown
    version: Optional[int] = None
    #: table → fields the statements name for it ("*" = every field of the table)
    reads: dict = field(default_factory=dict)
    writes: dict = field(default_factory=dict)
    #: table → insert | update | delete actions
    actions: dict = field(default_factory=dict)
    #: fields named without a table, which may belong to any table the statement reads
    loose: set = field(default_factory=set)

    @property
    def writes_data(self) -> bool:
        return self.effect in ("write", "external")

    def names(self, table: str, column: str) -> bool:
        """Whether a statement of this step names ``column`` of ``table``."""
        table, column = table.lower(), column.lower()
        for side in (self.reads, self.writes):
            cols = side.get(table)
            if cols is not None and (column in cols or "*" in cols):
                return True
        return column in self.loose and (table in self.reads or table in self.writes)

    def to_dict(self) -> dict:
        return {"step": self.step_id, "kind": self.kind, "ref": self.ref, "connection": self.connection,
                "effect": self.effect, "version": self.version,
                "reads": {t: sorted(c) for t, c in self.reads.items()},
                "writes": {t: sorted(c) for t, c in self.writes.items()},
                "actions": {t: sorted(a) for t, a in self.actions.items()}, "loose": sorted(self.loose)}


def _engine_of(connection: str) -> str:
    from app.gateway import connections

    conn = connections.get(connection)
    if conn is None:
        return "postgresql"
    return str((conn.config or {}).get("engine") or "postgresql")


def statement_fields(sql: str, engine: str) -> dict:
    """``{"reads": {table: {cols}}, "writes": {table: {cols}}, "actions": {table: {action}},
    "loose": {cols}}`` for SQL text (one statement or a write set)."""
    import sqlglot
    from sqlglot import exp

    from app.gateway.adapters import sql_guard
    from app.gateway.adapters.sql import SqlAdapter

    out = {"reads": {}, "writes": {}, "actions": {}, "loose": set()}
    dialect = sql_guard.DIALECTS.get(engine)
    for statement in sql_guard.split(sql, engine) or [sql]:
        text = SqlAdapter._rewrite_refs(statement)
        try:
            tree = sqlglot.parse_one(text, read=dialect)
        except Exception as e:  # noqa: BLE001 — unparseable: nothing known, never a crash
            logger.debug("Effects: could not parse a statement: %s", e)
            continue
        if tree is None:
            continue
        ctes = {str(c.alias or "").lower() for c in tree.find_all(exp.CTE)}
        aliases: dict[str, str] = {}
        tables: set[str] = set()
        for t in tree.find_all(exp.Table):
            name = str(t.name or "").lower()
            if not name or name in ctes:
                continue
            tables.add(name)
            aliases[str(t.alias_or_name or name).lower()] = name
            aliases[name] = name
        written: dict[str, str] = {}
        for node in tree.find_all(exp.Insert, exp.Update, exp.Delete):
            target = node.this
            table = target.find(exp.Table) if not isinstance(target, exp.Table) else target
            if table is None:
                continue
            name = str(table.name or "").lower()
            action = "insert" if isinstance(node, exp.Insert) else "update" if isinstance(node, exp.Update) \
                else "delete"
            written[name] = action
            out["actions"].setdefault(name, set()).add(action)
            cols = out["writes"].setdefault(name, set())
            if isinstance(node, exp.Insert):
                schema = node.this if isinstance(node.this, exp.Schema) else None
                if schema is not None:
                    cols.update(str(c.name).lower() for c in schema.expressions if getattr(c, "name", None))
                else:
                    cols.add("*")
            elif isinstance(node, exp.Update):
                for assignment in node.expressions or []:
                    left = assignment.this if isinstance(assignment, exp.EQ) else None
                    if isinstance(left, exp.Column):
                        cols.add(str(left.name).lower())
        for col in tree.find_all(exp.Column):
            name = str(col.name or "").lower()
            if not name:
                continue
            qualifier = str(col.table or "").lower()
            if qualifier and qualifier in aliases:
                out["reads"].setdefault(aliases[qualifier], set()).add(name)
            elif qualifier in ctes:
                continue
            else:
                out["loose"].add(name)
        for name in tables:
            if name not in written:
                out["reads"].setdefault(name, set())
        for star in tree.find_all(exp.Star):
            parent = star.parent
            if isinstance(parent, exp.Column) and parent.table:
                q = str(parent.table).lower()
                if q in aliases:
                    out["reads"].setdefault(aliases[q], set()).add("*")
            else:
                for name in tables:
                    if name not in written:
                        out["reads"].setdefault(name, set()).add("*")
    return out


def _kind(step) -> str:
    kind = str(getattr(step.type, "value", step.type))
    config = step.config or {}
    if kind == "transform":
        return "decision" if config.get("decision_table") else "transform"
    if kind == "tool":
        from app.db_connections import queries

        name = str(config.get("tool_name") or "")
        if name and queries.is_query_tool(name):
            return "data"
        if config.get("operation") and not name:
            return "api"
        return "code"
    return kind if kind in ("agent", "connector", "condition", "human_review") else "other"


def of_step(step) -> StepEffects:
    """The effects of one step, from its operation when it has one."""
    from app.gateway import operations

    kind = _kind(step)
    found = StepEffects(step_id=step.id, kind=kind)
    config = step.config or {}
    if kind == "connector":
        found.effect = "external"
        found.connection = str(config.get("connector_name") or config.get("connector_id") or "")
        return found
    if kind in ("agent", "code"):
        found.effect = "unknown"
        return found
    if kind not in ("data", "api"):
        return found
    ref = str(config.get("tool_name") or config.get("operation") or "")
    try:
        op = operations.resolve(ref.split("@", 1)[0])
    except Exception as e:  # noqa: BLE001 — a missing operation is the gate's to report
        logger.debug("Effects: %s: %s", ref, e)
        op = None
    if op is None:
        found.effect = "unknown"
        found.ref = ref
        return found
    found.ref, found.connection, found.effect, found.version = op.ref, op.connection, op.effect, op.version
    sql = str((op.definition or {}).get("sql") or "")
    if sql:
        facts = statement_fields(sql, _engine_of(op.connection))
        found.reads, found.writes, found.actions, found.loose = (facts["reads"], facts["writes"],
                                                                 facts["actions"], facts["loose"])
    return found


def of_definition(definition) -> dict[str, StepEffects]:
    return {step.id: of_step(step) for step in definition.steps}


def writing_steps(definition) -> list[str]:
    return [sid for sid, e in of_definition(definition).items() if e.writes_data]


def written_tables(definition) -> dict[str, set]:
    """connection → tables some step writes."""
    out: dict[str, set] = {}
    for e in of_definition(definition).values():
        if e.writes and e.connection:
            out.setdefault(e.connection, set()).update(e.writes)
    return out


def connections_used(definition) -> dict[str, str]:
    """connection → "write" when a step writes it, else "read" (SQL and API connections)."""
    out: dict[str, str] = {}
    for e in of_definition(definition).values():
        if e.connection and e.kind in ("data", "api"):
            if e.writes_data:
                out[e.connection] = "write"
            else:
                out.setdefault(e.connection, "read")
    return out


def steps_writing(definition, connection: str, table: str) -> list[str]:
    table = table.lower()
    return [sid for sid, e in of_definition(definition).items()
            if e.connection == connection and table in e.writes]
