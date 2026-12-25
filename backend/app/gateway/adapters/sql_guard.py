"""
SQL guards on the parse tree (design §4.6.1 "Guards").

:func:`inspect` reads a statement (or a write set's statements) with
``sqlglot`` in the connection's dialect and says what it does:

* ``kind``: ``read``, ``write``, ``forbidden`` (DDL, permissions, transaction
  control, server commands, ``SELECT … INTO``) or ``multiple``;
* the tables it reads and the tables it writes, with the action on each;
* whether a write is naturally idempotent (``ON CONFLICT``, ``MERGE``, a
  ``DELETE``, an ``UPDATE`` whose new values do not read the row).

Two layers, so a parser gap never opens a hole:

1. the parse tree, when ``sqlglot`` reads the statement;
2. a deny-list on the statement's text, literals removed, applied always:
   file and shell access (``pg_read_file``, ``xp_cmdshell``, ``LOAD DATA``,
   ``INTO OUTFILE``, ``ATTACH DATABASE`` …).

When the parser cannot read a statement, the legacy classifier
(``engines.classify``) decides, as before the gateway.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)
# sqlglot warns on every statement it falls back to parsing as a command.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

#: engine (engines.ENGINES key) → sqlglot dialect
DIALECTS = {"postgresql": "postgres", "mysql": "mysql", "mariadb": "mysql",
            "mssql": "tsql", "sqlite": "sqlite"}

_DENY_FUNCTIONS = (
    "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "pg_file_write",
    "lo_import", "lo_export", "lo_from_bytea", "xp_cmdshell", "sp_oacreate", "sp_configure",
    "openrowset", "opendatasource", "openquery", "load_file", "dblink", "dblink_exec",
    "dblink_connect", "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf",
    "set_config", "pg_sleep", "sleep", "benchmark", "waitfor",
)
_DENY = [
    (re.compile(r"\b(" + "|".join(_DENY_FUNCTIONS) + r")\s*\(", re.I), "calls {0}(), which reaches files, "
     "the server or other databases"),
    (re.compile(r"\binto\s+(outfile|dumpfile)\b", re.I), "writes a file on the database server"),
    (re.compile(r"\bload\s+data\b", re.I), "loads a file into the database"),
    (re.compile(r"\battach\s+database\b", re.I), "attaches another database file"),
    (re.compile(r"\bcopy\b[^;]*\b(program|from\s+stdin|to\s+stdout|from\s+'|to\s+')", re.I),
     "copies data to or from a file or program"),
    (re.compile(r"\bwaitfor\s+delay\b", re.I), "pauses the server"),
]

_READ_COMMANDS = ("explain", "show", "describe", "desc")


class GuardError(ValueError):
    """A statement the gateway will not run; the message is for the user."""


@dataclass
class StatementInfo:
    sql: str
    kind: str                                   # read | write | forbidden
    reads: list = field(default_factory=list)   # table names (lower case)
    writes: list = field(default_factory=list)  # [{"table", "action"}]
    natural: bool = False                       # repeating it has no further effect
    returning: bool = False
    #: The statement's own RETURNING columns, by name; empty when there are none or it says ``*``.
    returned: list = field(default_factory=list)
    parsed: bool = True                         # False: the legacy classifier decided
    reason: str = ""


def _without_literals(sql: str) -> str:
    from app.db_connections import engines

    return engines._without_literals(engines._strip_comments(sql))


def deny_reason(sql: str) -> str:
    """Why the deny-list refuses ``sql``, or ''."""
    body = _without_literals(sql)
    for pattern, message in _DENY:
        m = pattern.search(body)
        if m:
            return message.format(m.group(1).lower() if m.groups() else "")
    return ""


def split(sql: str, engine: str) -> list[str]:
    """The statements in ``sql``, in order, each without its trailing semicolon."""
    body = str(sql or "").strip()
    if not body:
        return []
    try:
        import sqlglot

        dialect = DIALECTS.get(engine, None)
        tokens = sqlglot.tokenize(body, read=dialect)
        parts, start = [], 0
        from sqlglot.tokens import TokenType

        for tok in tokens:
            if tok.token_type == TokenType.SEMICOLON:
                chunk = body[start:tok.start].strip()
                if chunk:
                    parts.append(chunk)
                start = tok.end + 1
        tail = body[start:].strip().rstrip(";").strip()
        if tail:
            parts.append(tail)
        return parts
    except Exception:  # noqa: BLE001 — fall back to a split outside literals
        out, buf, quote = [], [], None
        for ch in body:
            if quote:
                buf.append(ch)
                if ch == quote:
                    quote = None
            elif ch in ("'", '"'):
                quote = ch
                buf.append(ch)
            elif ch == ";":
                if "".join(buf).strip():
                    out.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        if "".join(buf).strip():
            out.append("".join(buf).strip())
        return out


def _table_name(node) -> str:
    from sqlglot import exp

    if node is None:
        return ""
    table = node.find(exp.Table) if not isinstance(node, exp.Table) else node
    return str(table.name or "").lower() if table is not None else ""


def _natural_update(node) -> bool:
    """An UPDATE whose SET values read no column: running it twice changes nothing more."""
    from sqlglot import exp

    for assignment in node.expressions or []:
        value = assignment.expression if isinstance(assignment, exp.EQ) else assignment
        if value is not None and value.find(exp.Column) is not None:
            return False
    return True


def _from_tree(tree, sql: str) -> StatementInfo:
    from sqlglot import exp

    cte_names = {str(c.alias or "").lower() for c in tree.find_all(exp.CTE)}
    reads = sorted({str(t.name or "").lower() for t in tree.find_all(exp.Table)
                    if t.name and str(t.name).lower() not in cte_names})
    info = StatementInfo(sql=sql, kind="read", reads=reads)

    forbidden = (exp.Create, exp.Drop, exp.Alter, exp.TruncateTable, exp.Grant, exp.Copy,
                 exp.Command, exp.Use, exp.Set, exp.Transaction, exp.Commit, exp.Rollback)
    for name in ("Attach", "Detach", "Execute", "Revoke", "Analyze", "Kill", "LoadData", "Refresh",
                 "Cache", "Uncache", "Describe"):
        cls = getattr(exp, name, None)
        if cls is not None:
            forbidden = forbidden + (cls,)

    if isinstance(tree, exp.Command):
        word = str(tree.this or "").strip().lower()
        if word == "explain" and re.search(r"\banaly[sz]e\b", sql, re.I):
            # EXPLAIN ANALYZE runs the statement it explains.
            return StatementInfo(sql=sql, kind="forbidden",
                                 reason="EXPLAIN ANALYZE runs the statement; use plain EXPLAIN")
        if word in _READ_COMMANDS:
            return StatementInfo(sql=sql, kind="read", reads=reads)
        return StatementInfo(sql=sql, kind="forbidden", reason=f"{word.upper() or 'this command'} "
                             "statements are never run from a workflow")
    describe = getattr(exp, "Describe", None)
    if describe is not None and isinstance(tree, describe):
        return StatementInfo(sql=sql, kind="read", reads=reads)
    pragma = getattr(exp, "Pragma", None)
    if pragma is not None and isinstance(tree, pragma):
        if "=" in sql:
            return StatementInfo(sql=sql, kind="forbidden", reason="a PRAGMA that changes a setting")
        return StatementInfo(sql=sql, kind="read", reads=reads)
    if isinstance(tree, forbidden):
        return StatementInfo(sql=sql, kind="forbidden",
                             reason=f"{type(tree).__name__.upper()} statements (schema, permission or "
                                    "server changes) are never run from a workflow")

    writes = []
    natural = True
    for node in tree.walk():
        node = node[0] if isinstance(node, tuple) else node
        if node.find_ancestor(exp.Merge) is not None:
            continue  # WHEN MATCHED THEN UPDATE … belongs to the MERGE
        if isinstance(node, exp.Insert):
            writes.append({"table": _table_name(node.this), "action": "insert"})
            natural = natural and node.args.get("conflict") is not None
        elif isinstance(node, exp.Update):
            writes.append({"table": _table_name(node.this), "action": "update"})
            natural = natural and _natural_update(node)
        elif isinstance(node, exp.Delete):
            writes.append({"table": _table_name(node.this), "action": "delete"})
        elif isinstance(node, exp.Merge):
            writes.append({"table": _table_name(node.this), "action": "merge"})
    if isinstance(tree, exp.Select) and tree.args.get("into") is not None:
        return StatementInfo(sql=sql, kind="forbidden",
                             reason="SELECT … INTO creates a table; select the rows instead")
    if writes:
        info.kind = "write"
        info.writes = writes
        info.natural = natural
        info.returning = tree.find(exp.Returning) is not None or bool(re.search(r"\boutput\s+inserted\b", sql, re.I))
        own = tree.args.get("returning")
        names = [e.alias_or_name for e in own.expressions] if own is not None else []
        info.returned = names if all(n and n != "*" for n in names) else []
        written = {w["table"] for w in writes}
        info.reads = [t for t in reads if t not in written]
        return info
    if isinstance(tree, exp.Select) and tree.args.get("locks"):
        # SELECT … FOR UPDATE takes row locks: a write, as engines.classify said.
        info.kind = "write"
        info.writes = []
        info.natural = True
        return info
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Values, exp.Subquery)):
        return StatementInfo(sql=sql, kind="forbidden",
                             reason=f"{type(tree).__name__} statements are not run from a workflow")
    return info


def written_table(info: StatementInfo) -> str:
    """The table(s) a write statement changes, as one name ("" when not known)."""
    return ", ".join(dict.fromkeys(w["table"] for w in info.writes if w.get("table")))


def inspect_one(sql: str, engine: str) -> StatementInfo:
    """What one statement does. Never raises; a refusal is ``kind == "forbidden"``."""
    from app.db_connections import engines

    sql = str(sql or "").strip().rstrip(";").strip()
    if not sql:
        return StatementInfo(sql=sql, kind="forbidden", reason="the statement is empty")
    denied = deny_reason(sql)
    if denied:
        return StatementInfo(sql=sql, kind="forbidden", reason=f"the statement {denied}")
    try:
        import sqlglot

        trees = [t for t in sqlglot.parse(sql, read=DIALECTS.get(engine)) if t is not None]
    except Exception as e:  # noqa: BLE001 — unparseable: the legacy classifier decides
        logger.debug("sqlglot could not parse a statement (%s); using the legacy classifier", e)
        trees = None
    if trees is not None and len(trees) > 1:
        return StatementInfo(sql=sql, kind="forbidden", reason="several statements in one")
    if trees:
        try:
            return _from_tree(trees[0], sql)
        except Exception as e:  # noqa: BLE001 — an unexpected tree: the legacy classifier decides
            logger.debug("Could not read the parse tree (%s); using the legacy classifier", e)
    try:
        legacy = engines.classify(sql)
    except engines.EngineError as e:
        return StatementInfo(sql=sql, kind="forbidden", reason=str(e), parsed=False)
    if legacy == "read":
        return StatementInfo(sql=sql, kind="read", parsed=False)
    if legacy == "write":
        return StatementInfo(sql=sql, kind="write", parsed=False)
    return StatementInfo(sql=sql, kind="forbidden", parsed=False,
                         reason="schema changes and several statements at once are never run")


def inspect(sql: str, engine: str, *, allow_write_set: bool = False,
            max_statements: int = 12) -> list[StatementInfo]:
    """Every statement in ``sql``. Raises :class:`GuardError` naming the first
    problem: a forbidden statement, several statements where one is allowed, or
    a write set that mixes reads in (reads belong in a preceding read step)."""
    parts = split(sql, engine)
    if not parts:
        raise GuardError("The statement is empty.")
    infos = [inspect_one(p, engine) for p in parts]
    for i, info in enumerate(infos, 1):
        if info.kind == "forbidden":
            where = f"Statement {i}" if len(infos) > 1 else "The statement"
            raise GuardError(f"{where} is refused: {info.reason}.")
    if len(infos) > 1:
        if not allow_write_set:
            raise GuardError("Run one statement at a time.")
        if any(i.kind != "write" for i in infos):
            raise GuardError("A write set holds only INSERT, UPDATE, DELETE or MERGE statements; "
                             "read what it needs in an earlier step.")
        if len(infos) > max_statements:
            raise GuardError(f"A write set may hold at most {max_statements} statements.")
    return infos


def kind_of(infos: list[StatementInfo]) -> str:
    return "write" if any(i.kind == "write" for i in infos) else "read"


def tables_outside(infos: list[StatementInfo], allowed: Optional[list]) -> list[str]:
    """Tables the statements touch that are not in ``allowed`` (empty = any)."""
    if not allowed:
        return []
    ok = {str(a).lower().split(".")[-1] for a in allowed}
    used = set()
    for info in infos:
        used |= set(info.reads)
        used |= {w["table"] for w in info.writes if w.get("table")}
    return sorted(t for t in used if t and t not in ok)
