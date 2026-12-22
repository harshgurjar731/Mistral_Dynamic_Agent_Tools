"""
Database engines: composing a connection URL from a form, and connecting to it —
to test it, to read its schema, and to run one guarded statement.

Every connection is opened for one operation and disposed of: these are user
databases reached rarely (a test, a planning-time check, a workflow step), and
a pool held per URL would keep sockets open to systems we do not own.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import quote, quote_plus, unquote, urlsplit, parse_qsl

logger = logging.getLogger(__name__)

#: engine → how it is reached. ``driver`` is the SQLAlchemy dialect+driver,
#: ``module`` the import that must succeed, ``pip`` what installs it.
ENGINES: dict[str, dict] = {
    "postgresql": {"label": "PostgreSQL", "port": 5432, "driver": "postgresql+psycopg2",
                   "module": "psycopg2", "pip": "psycopg2-binary", "schemas": True},
    "mysql": {"label": "MySQL", "port": 3306, "driver": "mysql+pymysql",
              "module": "pymysql", "pip": "pymysql", "schemas": False},
    "mariadb": {"label": "MariaDB", "port": 3306, "driver": "mysql+pymysql",
                "module": "pymysql", "pip": "pymysql", "schemas": False},
    "mssql": {"label": "Microsoft SQL Server", "port": 1433, "driver": "mssql+pymssql",
              "module": "pymssql", "pip": "pymssql", "schemas": True},
    "sqlite": {"label": "SQLite (file on the server)", "port": None, "driver": "sqlite",
               "module": "sqlite3", "pip": "", "schemas": False},
}

SSL_MODES = ("disable", "prefer", "require", "verify-ca", "verify-full")

#: Hard limits on what one statement may cost.
DEFAULT_MAX_ROWS = 500
HARD_MAX_ROWS = 5000
CONNECT_TIMEOUT_SECONDS = 10
STATEMENT_TIMEOUT_SECONDS = 30
#: Tables listed in a schema snapshot, and columns per table.
MAX_TABLES = 200
MAX_COLUMNS = 120

_READ_START = re.compile(r"^\s*(select|with|show|explain|describe|desc|values|pragma)\b", re.I)
#: A word that makes a statement starting like a read a write after all: a
#: data-modifying CTE, SELECT … INTO, SELECT … FOR UPDATE. (Not REPLACE: that
#: is also a string function.)
_WRITE_WORDS = re.compile(
    r"\b(insert|update|delete|merge|upsert|drop|alter|create|truncate|grant|revoke|into|"
    r"attach|detach|vacuum|lock)\b", re.I)
_DESTRUCTIVE = re.compile(r"^\s*(drop|alter|create|truncate|grant|revoke|rename|attach|detach)\b", re.I)


class EngineError(ValueError):
    """A connection or statement the engine refuses; the message is for the user."""


@dataclass
class ConnectionParts:
    engine: str
    host: str = ""
    port: Optional[int] = None
    database: str = ""
    username: str = ""
    password: str = ""
    ssl_mode: str = ""
    options: dict = field(default_factory=dict)



def _numbered(column: dict) -> bool:
    """A sequence or identity column (as SQLAlchemy's inspector reports it)."""
    default = str(column.get("default") or "").lower()
    return bool(column.get("identity")) or "nextval(" in default or "identity" in default

def engines_catalogue() -> list[dict]:
    """For the connection form: each engine, its default port, and whether its
    driver is installed here."""
    return [{"engine": key, "label": e["label"], "default_port": e["port"],
             "supports_schemas": e["schemas"], "driver_installed": driver_installed(key),
             "pip": e["pip"]}
            for key, e in ENGINES.items()]


def driver_installed(engine: str) -> bool:
    spec = ENGINES.get(engine)
    if not spec:
        return False
    try:
        return importlib.util.find_spec(spec["module"]) is not None
    except (ImportError, ValueError):
        return False


def compose_url(parts: ConnectionParts) -> str:
    """The SQLAlchemy URL for ``parts``. Raises :class:`EngineError` when a part is missing."""
    engine = (parts.engine or "").strip().lower()
    spec = ENGINES.get(engine)
    if not spec:
        raise EngineError(f"Unsupported database engine '{parts.engine}'. Use one of: "
                          + ", ".join(ENGINES) + ".")
    if engine == "sqlite":
        path = (parts.database or "").strip()
        if not path:
            raise EngineError("Give the SQLite database file's path on the server.")
        return f"sqlite:///{path}"
    host = (parts.host or "").strip()
    database = (parts.database or "").strip()
    if not host:
        raise EngineError("Give the database server's host name or IP address.")
    if not database:
        raise EngineError("Give the name of the database to connect to.")
    if any(c in host for c in "/@? "):
        raise EngineError("The host must be a name or IP address only — no scheme, path or port.")
    port = parts.port or spec["port"]
    auth = ""
    if parts.username:
        auth = quote(parts.username, safe="")
        if parts.password:
            auth += ":" + quote(parts.password, safe="")
        auth += "@"
    query = {k: str(v) for k, v in (parts.options or {}).items() if str(k).strip() and v not in (None, "")}
    ssl = (parts.ssl_mode or "").strip().lower()
    if ssl and ssl != "disable":
        if ssl not in SSL_MODES:
            raise EngineError(f"SSL mode must be one of {', '.join(SSL_MODES)}.")
        if engine == "postgresql":
            query.setdefault("sslmode", ssl)
        elif engine in ("mysql", "mariadb"):
            # PyMySQL takes ssl settings as connect args; a flag in the URL
            # is read by ``_connect_args``.
            query.setdefault("ssl", "true")
    qs = "&".join(f"{quote_plus(k)}={quote_plus(v)}" for k, v in sorted(query.items()))
    return f"{spec['driver']}://{auth}{host}:{port}/{quote(database, safe='')}" + (f"?{qs}" if qs else "")


def parse_url(url: str) -> ConnectionParts:
    """A pasted URL, back into its parts (for a connection given as one string)."""
    url = (url or "").strip()
    if "://" not in url:
        raise EngineError("A connection URL looks like postgresql://user:password@host:5432/database.")
    scheme = url.split("://", 1)[0].split("+", 1)[0].lower()
    engine = {"postgres": "postgresql"}.get(scheme, scheme)
    if engine not in ENGINES:
        raise EngineError(f"Unsupported database '{scheme}'. Use one of: {', '.join(ENGINES)}.")
    if engine == "sqlite":
        return ConnectionParts(engine="sqlite", database=url.split(":///", 1)[-1])
    parsed = urlsplit(url)
    options = dict(parse_qsl(parsed.query))
    ssl = options.pop("sslmode", "") or ("require" if options.pop("ssl", "") in ("true", "1") else "")
    return ConnectionParts(
        engine=engine, host=parsed.hostname or "", port=parsed.port,
        database=unquote((parsed.path or "").lstrip("/")),
        username=unquote(parsed.username or ""), password=unquote(parsed.password or ""),
        ssl_mode=ssl, options=options)


def redact(url: str) -> str:
    """``url`` without its password, for messages and logs."""
    return re.sub(r"(://[^:/@]+):[^@]*@", r"\1:••••@", str(url or ""))


def engine_of(url: str) -> str:
    scheme = str(url or "").split("://", 1)[0].split("+", 1)[0].lower()
    return {"postgres": "postgresql"}.get(scheme, scheme)


def _connect_args(url: str, statement_timeout: Optional[int] = None) -> dict:
    engine = engine_of(url)
    limit = int(statement_timeout or STATEMENT_TIMEOUT_SECONDS)
    if engine == "sqlite":
        return {"check_same_thread": False, "timeout": CONNECT_TIMEOUT_SECONDS}
    if engine == "postgresql":
        return {"connect_timeout": CONNECT_TIMEOUT_SECONDS,
                "options": f"-c statement_timeout={limit * 1000}"}
    if engine in ("mysql", "mariadb"):
        args: dict[str, Any] = {"connect_timeout": CONNECT_TIMEOUT_SECONDS,
                                "read_timeout": limit, "write_timeout": limit}
        if "ssl=true" in url:
            args["ssl"] = {"check_hostname": False}
        return args
    if engine == "mssql":
        return {"login_timeout": CONNECT_TIMEOUT_SECONDS, "timeout": limit}
    return {}


def _strip_flags(url: str) -> str:
    """Remove query flags SQLAlchemy would pass to the driver unchanged."""
    return re.sub(r"([?&])ssl=true(&|$)", lambda m: m.group(1) if m.group(2) else "", url).rstrip("?&")


def _engine(url: str, *, statement_timeout: Optional[int] = None):
    """A throwaway engine for one operation. ``statement_timeout`` (seconds) lifts
    the per-statement limit, for SQL scripts run from the Databases page."""
    engine = engine_of(url)
    spec = ENGINES.get(engine)
    if not spec:
        raise EngineError(f"Unsupported database '{engine}'.")
    if not driver_installed(engine):
        raise EngineError(f"The {spec['label']} driver is not installed on this server — "
                          f"install '{spec['pip']}' (pip install {spec['pip']}) and try again.")
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    return create_engine(_strip_flags(url), connect_args=_connect_args(url, statement_timeout),
                         poolclass=NullPool,
                         pool_pre_ping=False)


def _friendly(e: Exception, url: str) -> str:
    text = str(getattr(e, "orig", None) or e).strip().splitlines()[0][:400]
    return redact(text) or type(e).__name__


# ── Operations ────────────────────────────────────────────────────────────


def test(url: str, *, schema: str = "") -> dict:
    """Connect, ask the server's version, list tables. Never raises."""
    started = time.monotonic()
    try:
        eng = _engine(url)
    except EngineError as e:
        return {"ok": False, "error": str(e), "latency_ms": 0, "tables": []}
    try:
        from sqlalchemy import inspect, text

        with eng.connect() as conn:
            version = _server_version(conn, engine_of(url))
            conn.execute(text("SELECT 1"))
            names = inspect(conn).get_table_names(schema=schema or None)
        return {"ok": True, "latency_ms": int((time.monotonic() - started) * 1000),
                "server_version": version, "tables": sorted(names)[:MAX_TABLES],
                "table_count": len(names)}
    except Exception as e:  # noqa: BLE001 — the message is the result
        return {"ok": False, "error": _friendly(e, url),
                "latency_ms": int((time.monotonic() - started) * 1000), "tables": []}
    finally:
        eng.dispose()


def _server_version(conn, engine: str) -> str:
    from sqlalchemy import text

    query = {"postgresql": "SELECT version()", "mysql": "SELECT version()",
             "mariadb": "SELECT version()", "mssql": "SELECT @@VERSION",
             "sqlite": "SELECT sqlite_version()"}.get(engine)
    if not query:
        return ""
    try:
        return str(conn.execute(text(query)).scalar() or "")[:200]
    except Exception:  # noqa: BLE001
        return ""


def introspect(url: str, *, schema: str = "", tables: Optional[list[str]] = None) -> list[dict]:
    """Tables and their columns (``tables`` narrows it). Raises :class:`EngineError`."""
    eng = _engine(url)
    try:
        from sqlalchemy import inspect

        with eng.connect() as conn:
            insp = inspect(conn)
            names = sorted(insp.get_table_names(schema=schema or None))
            if tables:
                wanted = {t.lower() for t in tables}
                names = [n for n in names if n.lower() in wanted]
            out = []
            for name in names[:MAX_TABLES]:
                try:
                    pk = set((insp.get_pk_constraint(name, schema=schema or None) or {})
                             .get("constrained_columns") or [])
                    cols = insp.get_columns(name, schema=schema or None)
                except Exception as e:  # noqa: BLE001 — one unreadable table is not fatal
                    out.append({"name": name, "columns": [], "error": _friendly(e, url)})
                    continue
                out.append({"name": name, "columns": [
                    {"name": c["name"], "type": str(c.get("type")), "nullable": bool(c.get("nullable", True)),
                     "primary_key": c["name"] in pk,
                     # The database gives it its value: an INSERT leaves it out.
                     **({"generated": True} if _numbered(c) else {})}
                    for c in cols[:MAX_COLUMNS]]})
            return out
    except EngineError:
        raise
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"Could not read the schema: {_friendly(e, url)}") from e
    finally:
        eng.dispose()


def classify(sql: str) -> str:
    """read | write | destructive | multiple — what one statement does."""
    body = _strip_comments(sql).strip().rstrip(";").strip()
    if not body:
        raise EngineError("The statement is empty.")
    if ";" in _without_literals(body):
        return "multiple"
    if _DESTRUCTIVE.match(body):
        return "destructive"
    if _READ_START.match(body) and not _WRITE_WORDS.search(_without_literals(body)):
        return "read"
    return "write"


def _strip_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", str(sql or ""), flags=re.S)
    return re.sub(r"--[^\n]*", " ", sql)


def _without_literals(sql: str) -> str:
    return re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", "''", sql)


def run(url: str, sql: str, params: Optional[dict] = None, *, allow_write: bool = False,
        max_rows: int = DEFAULT_MAX_ROWS, dry_run: bool = False) -> dict:
    """Run one statement. Returns ``{"kind", "rows", "row_count", "truncated", "columns"}``
    for a read, ``{"kind", "rows_affected"}`` for a write. Raises :class:`EngineError`.

    A read runs in a transaction that is rolled back, so nothing it does is
    kept; on PostgreSQL that transaction is also declared read-only. A write
    needs ``allow_write`` (the connection's access) and is never run during a
    dry run. Schema changes and several statements at once are always refused.
    """
    kind = classify(sql)
    if kind == "multiple":
        raise EngineError("Run one statement at a time.")
    if kind == "destructive":
        raise EngineError("Schema changes (DROP, ALTER, CREATE, TRUNCATE, GRANT…) are never run "
                          "from a build.")
    if kind == "write" and not allow_write:
        raise EngineError("This connection is read-only: only SELECT statements may run. "
                          "Change its access to read-write to allow changes.")
    max_rows = max(1, min(int(max_rows or DEFAULT_MAX_ROWS), HARD_MAX_ROWS))
    params = {k: v for k, v in (params or {}).items()}
    if kind == "write" and dry_run:
        return {"kind": "write", "dry_run": True, "rows_affected": 0,
                "note": "Not run — this is a dry run; a write is never made while testing."}
    eng = _engine(url)
    try:
        from sqlalchemy import text

        with eng.connect() as conn:
            trans = conn.begin()
            try:
                if kind == "read" and engine_of(url) == "postgresql":
                    conn.execute(text("SET TRANSACTION READ ONLY"))
                result = conn.execute(text(sql), params)
                if result.returns_rows:
                    columns = list(result.keys())
                    rows = []
                    truncated = False
                    for i, row in enumerate(result.mappings()):
                        if i >= max_rows:
                            truncated = True
                            break
                        rows.append({k: _jsonable(v) for k, v in dict(row).items()})
                    out = {"kind": kind, "columns": columns, "rows": rows,
                           "row_count": len(rows), "truncated": truncated}
                else:
                    out = {"kind": kind, "rows_affected": int(result.rowcount or 0)}
                if kind == "write":
                    trans.commit()
                else:
                    trans.rollback()
                return out
            except Exception:
                if trans.is_active:
                    trans.rollback()
                raise
    except EngineError:
        raise
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"Database error: {_friendly(e, url)}") from e
    finally:
        eng.dispose()


#: A database error that says the statement itself is wrong — a table, column
#: or function that does not exist, bad syntax, a type the column cannot take —
#: as opposed to one about the data (a NOT NULL, unique, foreign-key or check
#: constraint) that a trial with placeholder values is expected to hit.
_SCHEMA_ERROR = re.compile(
    r"does not exist|doesn't exist|no such (table|column|function)|unknown (column|table)|"
    r"invalid (column|object) name|has no column named|syntax error|ambiguous|undefined|"
    r"invalid input syntax|is of type .+ but expression is of type|operator does not exist|"
    r"must appear in the group by|could not find|incorrect syntax", re.I)


def schema_error(message: str) -> bool:
    """Whether ``message`` (an :class:`EngineError`'s) faults the statement rather than the data."""
    return bool(_SCHEMA_ERROR.search(str(message or "")))


def trial(url: str, sql: str, params: Optional[dict] = None, *, max_rows: int = 1) -> dict:
    """Run one statement — a read or a write — and undo it: a build-time check.

    The statement runs in a transaction that is always rolled back, so the
    database checks every table, column and type without anything being kept.
    A read on PostgreSQL is also declared read-only. MySQL and MariaDB writes
    are only planned (``EXPLAIN``), never run: a MyISAM table ignores a rollback.
    Returns what :func:`run` returns, with ``"rolled_back": True``. Raises
    :class:`EngineError`.
    """
    kind = classify(sql)
    if kind == "multiple":
        raise EngineError("Run one statement at a time.")
    if kind == "destructive":
        raise EngineError("Schema changes (DROP, ALTER, CREATE, TRUNCATE, GRANT…) are never run "
                          "from a build.")
    engine = engine_of(url)
    statement = sql
    explain_only = kind == "write" and engine in ("mysql", "mariadb")
    if explain_only:
        statement = "EXPLAIN " + _strip_comments(sql).strip().rstrip(";")
    eng = _engine(url)
    try:
        from sqlalchemy import text

        with eng.connect() as conn:
            trans = conn.begin()
            try:
                if kind == "read" and engine == "postgresql":
                    conn.execute(text("SET TRANSACTION READ ONLY"))
                result = conn.execute(text(statement), dict(params or {}))
                if result.returns_rows and not explain_only:
                    columns = list(result.keys())
                    rows = []
                    for i, row in enumerate(result.mappings()):
                        if i >= max(1, int(max_rows or 1)):
                            break
                        rows.append({k: _jsonable(v) for k, v in dict(row).items()})
                    out = {"kind": kind, "columns": columns, "rows": rows, "row_count": len(rows)}
                    if kind == "write":
                        out["rows_affected"] = len(rows)
                else:
                    out = {"kind": kind, "rows_affected": 0 if explain_only else int(result.rowcount or 0)}
                    if explain_only:
                        out["explained_only"] = True
                return {**out, "rolled_back": True}
            finally:
                if trans.is_active:
                    trans.rollback()
    except EngineError:
        raise
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"Database error: {_friendly(e, url)}") from e
    finally:
        eng.dispose()


def distinct_values(url: str, table: str, columns: list[str], *, schema: str = "",
                    limit: int = 10) -> list[dict]:
    """Up to ``limit`` distinct non-null combinations of ``columns`` in ``table``,
    highest first (recent identifiers usually sort last). Read-only, rolled back.
    Built with SQLAlchemy so names are quoted and the row limit fits the dialect."""
    if not table or not columns:
        return []
    eng = _engine(url)
    try:
        from sqlalchemy import and_, column, desc, select, table as table_clause

        t = table_clause(table, *[column(c) for c in columns], schema=schema or None)
        stmt = (select(*[t.c[c] for c in columns]).distinct()
                .where(and_(*[t.c[c].isnot(None) for c in columns]))
                .order_by(*[desc(t.c[c]) for c in columns])
                .limit(max(1, min(int(limit), 50))))
        with eng.connect() as conn:
            trans = conn.begin()
            try:
                return [{k: _jsonable(v) for k, v in dict(r).items()}
                        for r in conn.execute(stmt).mappings()]
            finally:
                trans.rollback()
    except Exception as e:  # noqa: BLE001
        raise EngineError(f"Database error: {_friendly(e, url)}") from e
    finally:
        eng.dispose()


def _jsonable(value: Any) -> Any:
    from datetime import date, datetime, time as dtime
    from decimal import Decimal
    from uuid import UUID

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value) if value == value.to_integral_value() or abs(value) < 1e15 else str(value)
    if isinstance(value, (datetime, date, dtime)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return str(value)


def bound_parameters(sql: str) -> list[str]:
    """The ``:name`` parameters a statement uses, in order of first use."""
    body = _without_literals(_strip_comments(sql))
    return list(dict.fromkeys(re.findall(r"(?<![:\w]):([A-Za-z_][A-Za-z0-9_]*)", body)))
