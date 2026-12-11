"""
SQL scripts: what the Databases page's SQL console and .sql upload run.

A workflow step runs one guarded statement (``engines.run``). This module is the
other end: a person with ``databases.execute`` runs a whole script on a saved
connection: schema changes, seed data, a pg_dump file. ``split`` cuts the
text into statements without being fooled by quotes, comments, dollar-quoted
bodies, ``COPY … FROM stdin`` data, MySQL ``DELIMITER`` or SQL Server ``GO``;
``prepare`` classifies them; ``execute`` runs them on one connection.

By default a script is all-or-nothing: one transaction, rolled back at the first
error. A test run executes everything and then rolls back. The script's own
BEGIN / COMMIT lines are skipped in that mode, so a COMMIT halfway down cannot
break the promise. (MySQL and MariaDB commit schema changes immediately, so
there a script with DDL is never undoable; the caller says so instead of
pretending.)
"""

from __future__ import annotations

import io
import re
import time
from dataclasses import dataclass, field
from typing import Optional

from app.db_connections import engines
from app.db_connections.engines import EngineError

#: Per statement: a script may load a lot, but nothing should hang for ever.
SCRIPT_STATEMENT_TIMEOUT_SECONDS = 300
MAX_STATEMENTS = 50_000
#: What a run sends back: every statement up to this many entries, rows for the
#: last few result sets only.
MAX_LOGGED_STATEMENTS = 2_000
MAX_RESULT_SETS = 20
DEFAULT_RESULT_ROWS = 200
HARD_RESULT_ROWS = 1_000
SNIPPET = 240

_TX_CONTROL = re.compile(
    r"^\s*(begin(\s+(work|transaction))?|start\s+transaction.*|commit(\s+(work|transaction))?|end"
    r"(\s+(work|transaction))?)\s*;?\s*$", re.I | re.S)
_COPY_FROM_STDIN = re.compile(r"^\s*copy\b.*\bfrom\s+stdin\b", re.I | re.S)
_FIRST_WORD = re.compile(r"[A-Za-z_]+")
_DDL = {"create", "alter", "drop", "truncate", "comment", "grant", "revoke", "rename", "reindex",
        "cluster", "vacuum", "analyze", "attach", "detach", "refresh", "security"}
_DESTROYS = re.compile(r"\b(drop|truncate)\b", re.I)
_GO = re.compile(r"^[ \t]*go[ \t]*(\d+)?[ \t]*$", re.I | re.M)
_DOLLAR = re.compile(r"\$([A-Za-z_][A-Za-z_0-9]*)?\$")
_IDENT_CHAR = re.compile(r"[A-Za-z0-9_$]")


@dataclass
class Statement:
    sql: str
    source: str
    line: int
    #: The rows of a ``COPY … FROM stdin`` (PostgreSQL), without the ``\\.`` line.
    copy_data: Optional[str] = None
    kind: str = "write"          # read | write | ddl | copy | procedural
    destroys: bool = False       # DROP / TRUNCATE, or DELETE / UPDATE with no WHERE

    def snippet(self) -> str:
        text = re.sub(r"\s+", " ", self.sql).strip()
        return text if len(text) <= SNIPPET else text[: SNIPPET - 1] + "…"


@dataclass
class Plan:
    engine: str
    statements: list[Statement] = field(default_factory=list)
    #: Lines not sent to the database (psql meta-commands, transaction control), with why.
    skipped: list[dict] = field(default_factory=list)

    @property
    def has_ddl(self) -> bool:
        return any(s.kind in ("ddl", "procedural", "copy") for s in self.statements)

    @property
    def writes(self) -> bool:
        return any(s.kind != "read" for s in self.statements)

    def destructive(self, limit: int = 10) -> list[dict]:
        return [{"source": s.source, "line": s.line, "sql": s.snippet()}
                for s in self.statements if s.destroys][:limit]


# ── Splitting ────────────────────────────────────────────────────────────────


def _line_at(text: str, offset: int, cache: dict) -> int:
    """1-based line of ``offset``, counted incrementally (scripts can be megabytes)."""
    last_off, last_line = cache.get("pos", (0, 1))
    if offset < last_off:
        last_off, last_line = 0, 1
    line = last_line + text.count("\n", last_off, offset)
    cache["pos"] = (offset, line)
    return line


def split(text: str, engine: str, source: str = "script") -> tuple[list[Statement], list[dict]]:
    """``text`` as statements, and the lines skipped (with why)."""
    text = text.lstrip("﻿")
    if engine == "mssql":
        return _split_batches(text, source)
    pg = engine == "postgresql"
    my = engine in ("mysql", "mariadb")
    out: list[Statement] = []
    skipped: list[dict] = []
    lines: dict = {}
    n = len(text)
    delim = ";"
    i = 0
    #: Offset where the current statement's first code (not comment, not space) is; -1 = none yet.
    code_start = -1

    def specials_for(d: str) -> re.Pattern:
        chars = "'\"-/\n" + d[0] + ("$\\" if pg else "") + ("`#Dd" if my else "")
        return re.compile("[" + re.escape("".join(sorted(set(chars)))) + "]")

    specials = specials_for(delim)

    def finish(end: int, after: int) -> int:
        """Close the statement text[code_start:end]; return where the next one starts."""
        nxt = after
        if code_start >= 0 and text[code_start:end].strip():
            body = text[code_start:end].strip()
            stmt = Statement(sql=body, source=source, line=_line_at(text, code_start, lines))
            if pg and _COPY_FROM_STDIN.match(_strip_comments_and_literals(body, pg=True)):
                # The data runs from the next line to a line holding only "\."
                eol = text.find("\n", after)
                data_start = n if eol < 0 else eol + 1
                m = re.compile(r"^\\\.[ \t]*\r?$", re.M).search(text, data_start)
                if not m:
                    raise EngineError(f"{source} line {stmt.line}: COPY … FROM stdin has no closing "
                                      "'\\.' line.")
                stmt.copy_data = text[data_start:m.start()]
                nxt = m.end()
            out.append(stmt)
        return nxt

    while i < n:
        c = text[i]
        # Client commands, only where a statement could start.
        if c == "\\" and pg and code_start < 0:
            eol = text.find("\n", i)
            eol = n if eol < 0 else eol
            skipped.append({"source": source, "line": _line_at(text, i, lines),
                            "text": text[i:eol].strip()[:120],
                            "why": "psql command, not SQL: skipped (the connection chosen here is used)"})
            i = eol
            continue
        if my and c in "Dd" and code_start < 0:
            m = re.compile(r"DELIMITER[ \t]+(\S+)[ \t]*\r?$", re.I | re.M).match(text, i)
            if m:
                delim = m.group(1)
                specials = specials_for(delim)
                i = m.end()
                continue
        if c == "-" and text.startswith("--", i):
            eol = text.find("\n", i)
            i = n if eol < 0 else eol
            continue
        if c == "#" and my:
            eol = text.find("\n", i)
            i = n if eol < 0 else eol
            continue
        if c == "/" and text.startswith("/*", i):
            i = _skip_block_comment(text, i, nested=pg)
            continue
        if text.startswith(delim, i):
            i = finish(i, i + len(delim))
            code_start = -1
            continue
        if not c.isspace() and code_start < 0:
            code_start = i
        if c == "'":
            backslash = my or (pg and i > 0 and text[i - 1] in "Ee"
                                and (i < 2 or not _IDENT_CHAR.match(text[i - 2])))
            i = _skip_quoted(text, i, "'", backslash)
            continue
        if c == '"':
            i = _skip_quoted(text, i, '"', my)
            continue
        if c == "`" and my:
            i = _skip_quoted(text, i, "`", False)
            continue
        if c == "$" and pg and (i == 0 or not _IDENT_CHAR.match(text[i - 1])):
            m = _DOLLAR.match(text, i)
            if m:
                close = text.find(m.group(0), m.end())
                if close < 0:
                    raise EngineError(f"{source} line {_line_at(text, i, lines)}: the "
                                      f"dollar-quoted text {m.group(0)} is never closed.")
                i = close + len(m.group(0))
                continue
        # Jump to the next character that could matter; note any code passed on the way.
        m = specials.search(text, i + 1)
        j = m.start() if m else n
        if code_start < 0:
            k = len(text[i:j]) - len(text[i:j].lstrip())
            if i + k < j:
                code_start = i + k
        i = j
    finish(n, n)
    return out, skipped


def _skip_quoted(text: str, i: int, quote: str, backslash: bool) -> int:
    n = len(text)
    j = i + 1
    while j < n:
        ch = text[j]
        if backslash and ch == "\\":
            j += 2
            continue
        if ch == quote:
            if j + 1 < n and text[j + 1] == quote:   # doubled quote = escaped
                j += 2
                continue
            return j + 1
        j += 1
    return n   # unterminated: let the database report it


def _skip_block_comment(text: str, i: int, *, nested: bool) -> int:
    depth, j, n = 0, i, len(text)
    while j < n:
        if text.startswith("/*", j):
            depth += 1
            j += 2
            if not nested and depth > 1:
                depth = 1
            continue
        if text.startswith("*/", j):
            depth -= 1
            j += 2
            if depth == 0:
                return j
            continue
        j += 1
    return n


def _split_batches(text: str, source: str) -> tuple[list[Statement], list[dict]]:
    """SQL Server: batches separated by GO lines, each sent whole."""
    out, pos = [], 0
    for m in list(_GO.finditer(text)) + [None]:
        end = m.start() if m else len(text)
        body = text[pos:end].strip()
        if body:
            line = text.count("\n", 0, pos + (len(text[pos:end]) - len(text[pos:end].lstrip()))) + 1
            repeat = int(m.group(1)) if m and m.group(1) else 1
            out.extend(Statement(sql=body, source=source, line=line) for _ in range(max(1, repeat)))
        pos = m.end() if m else len(text)
    return out, []


# ── Classifying ──────────────────────────────────────────────────────────────


def _strip_comments_and_literals(sql: str, *, pg: bool) -> str:
    """Keywords only: comments and quoted text blanked (dollar-quoted bodies kept,
    because there they are code, e.g. a DO block)."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        if c in "'\"`":
            j = _skip_quoted(sql, i, c, c == "'" and not pg)
            out.append(" ")
            i = j
            continue
        if sql.startswith("--", i):
            eol = sql.find("\n", i)
            i = n if eol < 0 else eol
            continue
        if sql.startswith("/*", i):
            i = _skip_block_comment(sql, i, nested=pg)
            out.append(" ")
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _classify(stmt: Statement, engine: str) -> None:
    bare = _strip_comments_and_literals(stmt.sql, pg=engine == "postgresql")
    m = _FIRST_WORD.search(bare)
    first = m.group(0).lower() if m else ""
    if stmt.copy_data is not None:
        stmt.kind = "copy"
    elif first in ("do", "begin", "declare", "exec", "execute", "call") and engine != "sqlite":
        stmt.kind = "procedural"
    elif first in _DDL:
        stmt.kind = "ddl"
    else:
        try:
            stmt.kind = "read" if engines.classify(stmt.sql) == "read" else "write"
        except EngineError:
            stmt.kind = "write"
    no_where = first in ("delete", "update") and not re.search(r"\bwhere\b", bare, re.I)
    stmt.destroys = bool(_DESTROYS.search(bare)) or no_where


def prepare(sources: list[tuple[str, str]], engine: str, *, atomic: bool = True) -> Plan:
    """Every source (name, text) split and classified, in order. In atomic mode the
    scripts' own transaction lines are dropped (the run is the transaction)."""
    plan = Plan(engine=engine)
    for name, text in sources:
        statements, skipped = split(text, engine, name)
        plan.skipped.extend(skipped)
        for s in statements:
            if atomic and engine != "mssql" and _TX_CONTROL.match(s.sql):
                plan.skipped.append({"source": s.source, "line": s.line, "text": s.snippet(),
                                     "why": "transaction control: the run is already one transaction"})
                continue
            _classify(s, engine)
            plan.statements.append(s)
            if len(plan.statements) > MAX_STATEMENTS:
                raise EngineError(f"More than {MAX_STATEMENTS:,} statements in one run: split the "
                                  "script into several runs.")
    if not plan.statements:
        raise EngineError("There is no SQL statement to run.")
    return plan


# ── Running ──────────────────────────────────────────────────────────────────


def _driver(raw):
    return getattr(raw, "driver_connection", None) or getattr(raw, "dbapi_connection", None) or raw


def _set_autocommit(conn, engine: str, on: bool) -> None:
    if engine == "postgresql":
        conn.autocommit = on
    elif engine in ("mysql", "mariadb", "mssql"):
        conn.autocommit(on)
    elif engine == "sqlite":
        conn.isolation_level = None   # explicit BEGIN below, so DDL is inside the transaction too


_READ_ONLY_SESSION = {
    # atomic (inside the run's transaction), autocommit (the whole session)
    "postgresql": ("SET TRANSACTION READ ONLY", "SET default_transaction_read_only = on"),
    "mysql": ("SET TRANSACTION READ ONLY", "SET SESSION TRANSACTION READ ONLY"),
    "mariadb": ("SET TRANSACTION READ ONLY", "SET SESSION TRANSACTION READ ONLY"),
    "sqlite": ("PRAGMA query_only = ON", "PRAGMA query_only = ON"),
}


def execute(url: str, plan: Plan, *, atomic: bool = True, dry_run: bool = False,
            max_rows: int = DEFAULT_RESULT_ROWS, read_only: bool = False) -> dict:
    """Run ``plan`` on ``url``. Never raises for a failing statement: the result says
    which one failed and what was kept. Raises :class:`EngineError` only when the
    database cannot be reached at all.

    ``read_only`` (a read-only connection): the database is told so where it can be,
    and the run is always rolled back, so even a SELECT that calls a function which
    writes keeps nothing."""
    engine = plan.engine
    if read_only:
        atomic, dry_run = True, True
    if dry_run and not atomic:
        raise EngineError("A test run needs 'one transaction' so everything can be undone.")
    max_rows = max(1, min(int(max_rows or DEFAULT_RESULT_ROWS), HARD_RESULT_ROWS))
    eng = engines._engine(url, statement_timeout=SCRIPT_STATEMENT_TIMEOUT_SECONDS)
    started = time.monotonic()
    log: list[dict] = []
    result_sets = 0
    rows_total = 0
    failed: Optional[dict] = None
    done = 0
    try:
        raw = eng.raw_connection()
    except Exception as e:  # noqa: BLE001
        eng.dispose()
        raise EngineError(f"Could not connect: {engines._friendly(e, url)}") from e
    conn = _driver(raw)
    try:
        _set_autocommit(conn, engine, not atomic)
        cur = conn.cursor()
        if read_only and engine == "sqlite":
            cur.execute(_READ_ONLY_SESSION["sqlite"][0])
        if atomic and engine == "sqlite":
            cur.execute("BEGIN")
        if read_only and engine in ("postgresql", "mysql", "mariadb"):
            cur.execute(_READ_ONLY_SESSION[engine][0])
        # Result sets are kept for the last MAX_RESULT_SETS reads only: count them first.
        readers = [k for k, s in enumerate(plan.statements) if s.kind == "read"]
        keep_rows_from = set(readers[-MAX_RESULT_SETS:])
        for k, s in enumerate(plan.statements):
            t0 = time.monotonic()
            entry = {"index": k + 1, "source": s.source, "line": s.line, "kind": s.kind,
                     "sql": s.snippet()}
            try:
                if s.copy_data is not None:
                    cur.copy_expert(s.sql, io.StringIO(s.copy_data))
                else:
                    cur.execute(s.sql)
                rc = getattr(cur, "rowcount", -1)
                if cur.description:
                    columns = [d[0] for d in cur.description]
                    entry["columns"] = columns
                    if k in keep_rows_from:
                        fetched = cur.fetchmany(max_rows + 1)
                        entry["rows"] = [{c: engines._jsonable(v) for c, v in zip(columns, row)}
                                         for row in fetched[:max_rows]]
                        entry["row_count"] = len(entry["rows"])
                        entry["truncated"] = len(fetched) > max_rows
                        result_sets += 1
                    elif engine in ("mysql", "mariadb", "mssql"):
                        cur.fetchall()   # these drivers need a result read before the next statement
                elif rc is not None and rc >= 0:
                    entry["rows_affected"] = rc
                    rows_total += rc
            except Exception as e:  # noqa: BLE001
                message = engines._friendly(e, url)
                hint = ""
                if "cannot run inside a transaction block" in message.lower():
                    hint = " Turn off 'one transaction' to run this statement."
                failed = {**entry, "error": message + hint}
                break
            entry["duration_ms"] = int((time.monotonic() - t0) * 1000)
            done += 1
            if len(log) < MAX_LOGGED_STATEMENTS:
                log.append(entry)
        if atomic:
            if failed or dry_run:
                conn.rollback()
            else:
                conn.commit()
        committed = atomic and not failed and not dry_run
        kept = 0 if atomic else done
        return {
            "ok": failed is None,
            "engine": engine,
            "atomic": atomic,
            "dry_run": dry_run,
            "read_only": read_only,
            "committed": committed,
            # with one transaction, a failure keeps nothing; without, what ran before it stays
            "statements_kept": (done if committed else kept),
            "statements_total": len(plan.statements),
            "statements_run": done,
            "rows_affected": rows_total,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "statements": log,
            "statements_truncated": done > len(log),
            "result_sets": result_sets,
            "error": failed,
            "skipped": plan.skipped[:200],
            "skipped_count": len(plan.skipped),
        }
    except EngineError:
        raise
    except Exception as e:  # noqa: BLE001 — e.g. the connection dropped mid-run
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise EngineError(f"The run stopped: {engines._friendly(e, url)}") from e
    finally:
        try:
            raw.close()
        finally:
            eng.dispose()
