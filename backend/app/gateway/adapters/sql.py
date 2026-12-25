"""
The SQL adapter (design §4.6.1): PostgreSQL, MySQL, MariaDB, SQL Server, SQLite.

It wraps ``db_connections.engines`` (URL handling, drivers, connect arguments,
value conversion) and adds what a gateway needs:

* **Pools.** One small pool per connection (``pool_size=2``, ``max_overflow=4``,
  ``pool_recycle=300``, ``pool_pre_ping``), replaced when the credential changes
  and disposed after ``GATEWAY_SQL_POOL_IDLE_SECONDS`` unused. SQLite opens a
  file per call (no pool).
* **Guards** on the parse tree (``sql_guard``), at every call — not only when
  a statement is saved.
* **Binding.** Scalars as they are; an object or a list of objects as JSON
  text (read with ``CAST(:p AS jsonb)`` / the dialect's JSON functions); a list
  of scalars as an array on PostgreSQL and as an expanded ``IN (…)`` list
  elsewhere (``= ANY(:p)`` is rewritten to ``IN (:p)`` off PostgreSQL).
* **Reads** in a transaction that is always rolled back; on PostgreSQL also
  ``READ ONLY`` with ``SET LOCAL statement_timeout`` from the call's deadline.
* **Writes** in one transaction per call. A *write set* — several write
  statements separated by semicolons — runs in order in that one
  transaction; a later statement reads an earlier one's ``RETURNING`` value as
  ``:s1.receipt_id`` (statement 1's ``receipt_id``).
* **Simulate** runs reads for real and writes inside a transaction that is
  rolled back after ``RETURNING`` rows and row counts are collected, with a
  savepoint per statement so the failing one is named (PostgreSQL, SQL
  Server). MySQL and MariaDB writes are only planned (``EXPLAIN``): a MyISAM
  table ignores a rollback.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Optional

from app.gateway.adapters import sql_guard
from app.gateway.adapters.base import Secret, TestResult
from app.gateway.context import CallContext
from app.gateway.envelope import AdapterResult, Cost, Effect

logger = logging.getLogger(__name__)

#: ``:s2.receipt_id`` — statement 2's RETURNING column, in a write set.
_RETURNING_REF = re.compile(r"(?<![:\w]):(s\d+)\.([A-Za-z_][A-Za-z0-9_]*)")
_AUTH_ERROR = re.compile(r"password authentication failed|access denied for user|login failed|"
                         r"authentication failed|invalid password|role .* does not exist", re.I)
_NETWORK_ERROR = re.compile(r"could not connect|connection refused|could not translate host|"
                            r"server closed the connection|connection reset|no route to host|"
                            r"name or service not known|can't connect|unable to connect|"
                            r"network is unreachable|connection timed out|adaptive server is unavailable|"
                            r"lost connection|is the server running", re.I)
_TIMEOUT = re.compile(r"statement timeout|canceling statement due to|query execution was interrupted|"
                      r"timeout expired|max_execution_time|lock request time out", re.I)
_RETRY_CONFLICT = re.compile(r"deadlock|could not serialize|serialization failure|lock wait timeout|"
                             r"database is locked", re.I)
_UNIQUE = re.compile(r"unique|duplicate", re.I)


class _Pool:
    __slots__ = ("engine", "url_digest", "last_used")

    def __init__(self, engine, url_digest: str):
        self.engine = engine
        self.url_digest = url_digest
        self.last_used = time.monotonic()


def _digest(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class SqlAdapter:
    kind = "sql"
    supports = frozenset({"transactions", "discover"})
    config_schema = {
        "type": "object",
        "properties": {
            "engine": {"enum": ["postgresql", "mysql", "mariadb", "mssql", "sqlite"]},
            "host": {"type": "string"}, "port": {"type": ["integer", "null"]},
            "database": {"type": "string"}, "username": {"type": "string"},
            "schema_name": {"type": "string"}, "ssl_mode": {"type": "string"},
            "options": {"type": "object"},
            "allowed_tables": {"type": "array", "items": {"type": "string"}},
        },
    }

    def __init__(self):
        self._pools: dict[tuple, _Pool] = {}
        self._lock = threading.Lock()

    # ── Pools ────────────────────────────────────────────────────────────

    def _idle_seconds(self) -> float:
        from app.config import settings

        return float(getattr(settings, "GATEWAY_SQL_POOL_IDLE_SECONDS", 120) or 0)

    def sweep(self, *, now: Optional[float] = None) -> int:
        """Dispose pools unused for longer than the idle limit. Returns how many."""
        now = time.monotonic() if now is None else now
        limit = self._idle_seconds()
        gone = []
        with self._lock:
            for key, pool in list(self._pools.items()):
                if limit <= 0 or now - pool.last_used > limit:
                    gone.append(self._pools.pop(key))
        for pool in gone:
            pool.engine.dispose()
        return len(gone)

    def dispose_all(self) -> None:
        with self._lock:
            pools, self._pools = list(self._pools.values()), {}
        for pool in pools:
            pool.engine.dispose()

    def pool_count(self) -> int:
        return len(self._pools)

    def _engine(self, conn, url: str):
        from app.db_connections import engines

        self.sweep()
        key = (conn.workspace_id, conn.name, getattr(conn, "copy_id", None))
        digest = _digest(url)
        with self._lock:
            pool = self._pools.get(key)
            if pool is not None and pool.url_digest == digest:
                pool.last_used = time.monotonic()
                return pool.engine
            stale = self._pools.pop(key, None)
        if stale is not None:  # the credential changed: the old pool's sockets go
            stale.engine.dispose()
        engine = engines.engine_of(url)
        spec = engines.ENGINES.get(engine)
        if not spec:
            raise engines.EngineError(f"Unsupported database '{engine}'.")
        if not engines.driver_installed(engine):
            raise engines.EngineError(f"The {spec['label']} driver is not installed on this server — "
                                      f"install '{spec['pip']}' and try again.")
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool

        if engine == "sqlite":
            eng = create_engine(engines._strip_flags(url), connect_args=engines._connect_args(url),
                                poolclass=NullPool)
        else:
            eng = create_engine(engines._strip_flags(url), connect_args=engines._connect_args(url),
                                pool_size=2, max_overflow=4, pool_recycle=300, pool_pre_ping=True,
                                pool_timeout=10)
        with self._lock:
            self._pools[key] = _Pool(eng, digest)
        return eng

    # ── Helpers ──────────────────────────────────────────────────────────

    @staticmethod
    def _engine_name(conn, url: str) -> str:
        from app.db_connections import engines

        return str(conn.config.get("engine") or "") or engines.engine_of(url) or "postgresql"

    @staticmethod
    def secret_values(secret: Secret) -> dict[str, str]:
        """Every form of the secret that could appear in a driver message."""
        from app.db_connections import engines

        url = secret.reveal()
        out = {secret.name: url}
        try:
            password = engines.parse_url(url).password
            if password:
                out[f"{secret.name}:password"] = password
        except Exception:  # noqa: BLE001
            pass
        return out

    def _error(self, e: Exception, url: str, secret: Secret, *, statement: Optional[int] = None,
               write: bool = False) -> AdapterResult:
        """An adapter error for a driver exception, with the URL and password
        removed from the message (drivers echo connection strings)."""
        from app.db_connections import engines
        from app.vault.redact import scrub

        text = str(getattr(e, "orig", None) or e).strip().splitlines()[0][:400] if str(e).strip() else type(e).__name__
        text = scrub(engines.redact(text), self.secret_values(secret))
        where = f"Statement {statement}: " if statement else ""
        detail = {"statement": statement} if statement else None
        name = type(e).__name__
        if isinstance(e, engines.EngineError):
            return AdapterResult.error("configuration_error", f"{where}{text}", detail=detail)
        if _AUTH_ERROR.search(text):
            return AdapterResult.error("auth_error", f"The database refused the credential: {text}")
        if _TIMEOUT.search(text):
            return AdapterResult.error("timeout", f"{where}The statement ran past its deadline: {text}",
                                       detail=detail, retryable=True)
        if _NETWORK_ERROR.search(text):
            return AdapterResult.error("network_error", f"Could not reach the database: {text}",
                                       retryable=True)
        if _RETRY_CONFLICT.search(text):
            return AdapterResult.error("conflict", f"{where}{text}", detail=detail, retryable=True)
        if name == "IntegrityError":
            kind = "conflict" if _UNIQUE.search(text) else "validation_error"
            return AdapterResult.error(kind, f"{where}The database refused the values: {text}",
                                       detail=detail, retryable=False)
        if name in ("DataError", "ProgrammingError") or engines.schema_error(text) or \
                re.search(r"row value misused|misuse of|wrong number of arguments", text, re.I):
            return AdapterResult.error("validation_error", f"{where}The database refused the statement: {text}",
                                       detail=detail, retryable=False)
        if name == "OperationalError":
            return AdapterResult.error("upstream_error", f"{where}Database error: {text}", detail=detail,
                                       retryable=True)
        return AdapterResult.error("upstream_error", f"{where}Database error: {text}", detail=detail,
                                   retryable=not write)

    @staticmethod
    def _rewrite_refs(sql: str) -> str:
        return _RETURNING_REF.sub(lambda m: f":__{m.group(1)}__{m.group(2)}", sql)

    @staticmethod
    def _bind(conn_engine: str, sql: str, params: dict):
        """A ``text()`` clause for ``sql`` with ``params`` bound by the binding rules."""
        from sqlalchemy import bindparam, text

        from app.db_connections.queries import _bindable

        values = {k: _bindable(v) for k, v in params.items()}
        expanding = []
        for name, value in values.items():
            if not isinstance(value, (list, tuple)):
                continue
            if conn_engine != "postgresql":
                sql = re.sub(rf"=\s*any\s*\(\s*:{name}\s*\)", f"IN (:{name})", sql, flags=re.I)
            if re.search(rf"\bin\s*\(\s*:{name}\s*\)", sql, re.I):
                # An expanding parameter brings its own parentheses.
                sql = re.sub(rf"\bin\s*\(\s*:{name}\s*\)", f"IN :{name}", sql, flags=re.I)
                expanding.append(name)
                values[name] = list(value)
            elif conn_engine != "postgresql":
                # Not used in IN (…) and the driver cannot bind an array: JSON text.
                values[name] = json.dumps(list(value), default=str)
        clause = text(sql)
        if expanding:
            clause = clause.bindparams(*[bindparam(n, expanding=True) for n in expanding])
        return clause, values

    @staticmethod
    def _used(sql: str) -> list[str]:
        from app.db_connections import engines

        return engines.bound_parameters(sql)

    def _timeout(self, connection, engine: str, ctx: CallContext) -> None:
        from sqlalchemy import text

        if engine == "postgresql":
            ms = max(1000, min(ctx.remaining_ms(), 600_000))
            connection.execute(text(f"SET LOCAL statement_timeout = {int(ms)}"))

    @staticmethod
    def _rows(result, limit: int) -> tuple[list, bool, list]:
        from app.db_connections.engines import _jsonable

        columns = list(result.keys())
        rows, truncated = [], False
        for i, row in enumerate(result.mappings()):
            if i >= limit:
                truncated = True
                break
            rows.append({k: _jsonable(v) for k, v in dict(row).items()})
        return rows, truncated, columns

    # ── Running ─────────────────────────────────────────────────────────

    def _read(self, conn, secret: Secret, sql: str, params: dict, ctx: CallContext,
              max_rows: int) -> AdapterResult:
        url = secret.reveal()
        engine = self._engine_name(conn, url)
        started = time.monotonic()
        try:
            eng = self._engine(conn, url)
            clause, values = self._bind(engine, sql, params)
            with eng.connect() as c:
                trans = c.begin()
                try:
                    if engine == "postgresql":
                        from sqlalchemy import text

                        c.execute(text("SET TRANSACTION READ ONLY"))
                    self._timeout(c, engine, ctx)
                    result = c.execute(clause, values)
                    if result.returns_rows:
                        rows, truncated, columns = self._rows(result, max_rows)
                        data = {"kind": "read", "columns": columns, "rows": rows,
                                "row_count": len(rows), "truncated": truncated}
                    else:
                        data = {"kind": "read", "columns": [], "rows": [], "row_count": 0,
                                "truncated": False}
                finally:
                    if trans.is_active:
                        trans.rollback()
        except Exception as e:  # noqa: BLE001 — every failure becomes an envelope
            return self._error(e, url, secret)
        ms = int((time.monotonic() - started) * 1000)
        return AdapterResult(ok=True, data=data, truncated=data["truncated"],
                             cost=Cost(rows=data["row_count"], ms=ms))

    def _write(self, conn, secret: Secret, statements: list, params: dict, ctx: CallContext, *,
               simulate: bool) -> AdapterResult:
        """Run ``statements`` (``StatementInfo``) in one transaction."""
        from sqlalchemy import text

        url = secret.reveal()
        engine = self._engine_name(conn, url)
        started = time.monotonic()
        explain_only = simulate and engine in ("mysql", "mariadb")
        savepoints = simulate and engine in ("postgresql", "mssql")
        outcomes: list[dict] = []
        effects: list[Effect] = []
        returned: dict[str, Any] = {}
        failed: Optional[AdapterResult] = None
        try:
            eng = self._engine(conn, url)
        except Exception as e:  # noqa: BLE001
            return self._error(e, url, secret, write=True)
        committed = False
        try:
            with eng.connect() as c:
                trans = c.begin()
                try:
                    self._timeout(c, engine, ctx)
                    for index, info in enumerate(statements, 1):
                        sql = self._rewrite_refs(info.sql)
                        own = {p: params.get(p) for p in self._used(sql) if not p.startswith("__s")}
                        for p in self._used(sql):
                            m = re.match(r"__(s\d+)__(\w+)$", p)
                            if m:
                                own[p] = (returned.get(m.group(1)) or {}).get(m.group(2))
                        if explain_only:
                            sql = "EXPLAIN " + sql
                        clause, values = self._bind(engine, sql, own)
                        savepoint = c.begin_nested() if savepoints else None
                        try:
                            result = c.execute(clause, values)
                        except Exception as e:  # noqa: BLE001
                            if savepoint is not None and savepoint.is_active:
                                savepoint.rollback()
                            failed = self._error(e, url, secret, statement=index if len(statements) > 1 else None,
                                                 write=True)
                            break
                        rows: list = []
                        if result.returns_rows and not explain_only:
                            rows, _, _ = self._rows(result, 500)
                            count = len(rows)
                        else:
                            count = 0 if explain_only else max(0, int(result.rowcount or 0))
                        if savepoint is not None and savepoint.is_active:
                            savepoint.commit()
                        returned[f"s{index}"] = rows[0] if rows else {}
                        outcomes.append({"id": f"s{index}", "table": sql_guard.written_table(info),
                                         "rows_affected": count, "returning": rows[:50]})
                        for w in info.writes or [{"table": "", "action": "write"}]:
                            keys = rows[0] if rows and len(rows[0]) <= 10 else {}
                            effects.append(Effect(entity=w.get("table") or "", action=w.get("action") or "write",
                                                  keys=keys, count=count))
                    if failed is not None or simulate:
                        trans.rollback()
                    else:
                        try:
                            trans.commit()
                            committed = True
                        except Exception as e:  # noqa: BLE001 — the commit's fate is unknown
                            out = self._error(e, url, secret, write=True)
                            out.detail = {**(out.detail or {}), "applied": "unknown"}
                            out.retryable = False
                            return out
                except Exception:
                    if trans.is_active:
                        trans.rollback()
                    raise
        except Exception as e:  # noqa: BLE001
            if committed:
                logger.info("Connection closing after a committed write failed: %s", type(e).__name__)
            else:
                return self._error(e, url, secret, write=True)
        if failed is not None:
            if simulate and outcomes:
                failed.detail = {**(failed.detail or {}), "simulated_before_failure": outcomes}
            return failed
        ms = int((time.monotonic() - started) * 1000)
        total = sum(o["rows_affected"] for o in outcomes)
        data: dict[str, Any] = {"kind": "write", "rows_affected": total, "statements": outcomes}
        if len(outcomes) == 1 and outcomes[0]["returning"]:
            data.update({"columns": list(outcomes[0]["returning"][0].keys()),
                         "rows": outcomes[0]["returning"], "row_count": len(outcomes[0]["returning"])})
        if simulate:
            data.update({"dry_run": True, "simulated": True})
            if explain_only:
                data["note"] = "Planned only (EXPLAIN): MySQL tables may ignore a rollback."
        return AdapterResult(ok=True, data=data, rows_affected=total, effects=effects,
                             cost=Cost(rows=total, ms=ms))

    # ── Statement operations ────────────────────────────────────────────

    def _statements(self, conn, op, engine: str) -> tuple[Optional[list], Optional[AdapterResult]]:
        from app.config import settings

        sql = str(op.definition.get("sql") or "")
        try:
            infos = sql_guard.inspect(sql, engine, allow_write_set=op.writes,
                                      max_statements=int(getattr(settings, "DATA_WRITE_SET_MAX_STATEMENTS", 12)))
        except sql_guard.GuardError as e:
            return None, AdapterResult.error(
                "configuration_error", f"{op.ref}: {e} Fix the statement on the Databases page.")
        kind = sql_guard.kind_of(infos)
        if kind == "write" and not op.writes:
            return None, AdapterResult.error(
                "not_permitted", f"{op.ref} is registered as a read, but its statement changes data.")
        outside = sql_guard.tables_outside(infos, conn.config.get("allowed_tables"))
        if outside:
            return None, AdapterResult.error(
                "not_permitted", f"{conn.name} may only be used for its allowed tables; not: {', '.join(outside)}.")
        return infos, None

    @staticmethod
    def _query_view(op) -> dict:
        """The saved-query dict ``queries`` helpers read (shape, output checks)."""
        d = op.definition
        return {"name": op.legacy_query_name or op.ref, "connection_name": op.connection,
                "sql": d.get("sql") or "", "param_map": d.get("param_map") or {},
                "output_path": d.get("output_path") or "", "returns": d.get("returns") or "many",
                "max_rows": int(d.get("max_rows") or 500), "mode": "write" if op.writes else "read",
                "input_schema": op.input_schema, "output_schema": op.output_schema}

    def parameters(self, op, args: dict) -> tuple[dict, list[str]]:
        """The statement's parameter values from the call's ``args``, and the missing ones."""
        from app.db_connections import queries

        q = self._query_view(op)
        sql = self._rewrite_refs(q["sql"])
        mapping = q["param_map"]
        params = {p: queries._dig(args or {}, mapping.get(p, p))
                  for p in self._used(sql) if not p.startswith("__s")}
        if mapping:
            missing = [f"{p} (from {mapping.get(p, p)})" for p, v in params.items() if v is None]
        else:
            required = (op.input_schema or {}).get("required") or list(params)
            missing = [p for p in required if p in params and params.get(p) in (None, "")]
        return params, missing

    def execute(self, conn, secret: Secret, op, args: dict, ctx: CallContext,
                key: Optional[str]) -> AdapterResult:
        if op.source == "builtin":
            return self._builtin(conn, secret, op, args, ctx, simulate=False)
        return self._statement(conn, secret, op, args, ctx, simulate=False)

    def simulate(self, conn, secret: Secret, op, args: dict, ctx: CallContext) -> AdapterResult:
        if op.source == "builtin":
            return self._builtin(conn, secret, op, args, ctx, simulate=True)
        return self._statement(conn, secret, op, args, ctx, simulate=True)

    def execute_many(self, conn, secret: Secret, items: list, ctx: CallContext,
                     transaction: bool) -> list[AdapterResult]:
        # Phase 1: a write set is one operation with several statements; calls
        # to several operations run one after another.
        return [self.execute(conn, secret, op, args, ctx, key) for op, args, key in items]

    def _statement(self, conn, secret: Secret, op, args: dict, ctx: CallContext, *,
                   simulate: bool) -> AdapterResult:
        from app.db_connections import queries

        engine = self._engine_name(conn, secret.reveal())
        infos, problem = self._statements(conn, op, engine)
        if problem:
            return problem
        params, missing = self.parameters(op, args)
        if missing:
            return AdapterResult.error("validation_error", "Missing parameter(s): " + ", ".join(missing))
        q = self._query_view(op)
        if not op.writes:
            limit = max(1, int(q["max_rows"]))
            result = self._read(conn, secret, infos[0].sql, params, ctx, limit)
            if not result.ok:
                return result
            if result.truncated and q["output_path"]:
                return AdapterResult.error(
                    "limit_exceeded",
                    f"{op.ref} matched more than {limit} rows; the workflow's record would be cut short. "
                    "Narrow the statement or raise its row limit on the Databases page.",
                    detail={"max_rows": limit})
            data, not_found = queries.shape(q, result.data, params)
            if not_found:
                return AdapterResult.error("not_found", not_found)
            result.data = data
            return result
        result = self._write(conn, secret, infos, params, ctx, simulate=simulate)
        if not result.ok:
            return result
        raw = result.data
        if len(infos) == 1:
            single = {k: v for k, v in raw.items() if k != "statements"}
            data, _ = queries.shape(q, single, params)
            if simulate and isinstance(data, dict) and "rows_affected" in data:
                data.setdefault("simulated", True)
        else:
            body = {"rows_affected": raw["rows_affected"], "statements": raw["statements"]}
            if simulate:
                body.update({"dry_run": True, "simulated": True})
            data = queries._place(q["output_path"], body) if q["output_path"] else body
        result.data = data
        return result

    def check_output(self, op, data: Any) -> list[str]:
        if op.source == "builtin" or op.writes:
            return []
        from app.db_connections import queries

        return queries.output_problems(self._query_view(op), data)

    def probe(self, conn, secret: Secret, op, args: dict, ctx: CallContext) -> Optional[bool]:
        """Whether a ledger write already happened, by its probe; None without one."""
        sql = str(op.probe or "").strip()
        if not sql:
            return None
        from app.db_connections import queries

        mapping = (op.definition or {}).get("param_map") or {}
        params = {p: queries._dig(args or {}, mapping.get(p, p)) for p in self._used(sql)}
        result = self._read(conn, secret, sql, params, ctx, 1)
        if not result.ok:
            return None
        return bool((result.data or {}).get("rows"))

    # ── Built-in operations ─────────────────────────────────────────────

    def builtin_operations(self, conn) -> list:
        from app.gateway import operations

        return [operations.builtin(conn.name, n) for n in operations.SQL_BUILTINS]

    def _builtin(self, conn, secret: Secret, op, args: dict, ctx: CallContext, *,
                 simulate: bool) -> AdapterResult:
        from app.db_connections import engines

        name = op.name
        url = secret.reveal()
        engine = self._engine_name(conn, url)
        if name == "describe":
            return self._describe(conn, secret, args)
        sql = str((args or {}).get("sql") or "")
        params = (args or {}).get("params") if isinstance((args or {}).get("params"), dict) else {}
        try:
            infos = sql_guard.inspect(sql, engine)
        except sql_guard.GuardError as e:
            return AdapterResult.error("validation_error", str(e))
        outside = sql_guard.tables_outside(infos, conn.config.get("allowed_tables"))
        if outside:
            return AdapterResult.error("not_permitted", f"{conn.name} may only be used for its allowed "
                                                        f"tables; not: {', '.join(outside)}.")
        kind = sql_guard.kind_of(infos)
        missing = [p for p in self._used(sql) if p not in params]
        if missing:
            return AdapterResult.error("validation_error", "Missing value(s) for :" + ", :".join(missing)
                                       + " in params.")
        if name in ("query", "explain"):
            if kind != "read":
                return AdapterResult.error(
                    "not_permitted", f"{op.ref} runs reads only (SELECT)."
                    + (" Use execute for a change." if conn.access == "read_write" else
                       f" {conn.name} is read-only."))
            if name == "explain":
                sql = "EXPLAIN " + infos[0].sql
            try:
                limit = max(1, min(int((args or {}).get("max_rows") or 200), engines.HARD_MAX_ROWS))
            except (TypeError, ValueError):
                return AdapterResult.error("validation_error", "max_rows must be a whole number.")
            return self._read(conn, secret, sql if name == "explain" else infos[0].sql, params, ctx, limit)
        if name == "execute":
            if kind != "write":
                return AdapterResult.error("validation_error", f"{op.ref} runs one change; use query to read.")
            result = self._write(conn, secret, infos, params, ctx, simulate=simulate)
            if result.ok:
                result.data = {k: v for k, v in result.data.items() if k != "statements"}
                if simulate:
                    result.data["note"] = "Not kept — this is a dry run; the change was rolled back."
            return result
        return AdapterResult.error("not_found", f"No built-in operation '{name}'.")

    def _describe(self, conn, secret: Secret, args: dict) -> AdapterResult:
        from app.db_connections import engines, store

        tables = (args or {}).get("tables") if isinstance((args or {}).get("tables"), list) else None
        if not conn.implicit:
            info = store.find(conn.name) or {}
            return AdapterResult(ok=True, data={
                "connection": conn.name, "engine": info.get("engine_label") or conn.config.get("engine"),
                "database": info.get("database") or conn.config.get("database"), "access": conn.access,
                "allowed_tables": conn.config.get("allowed_tables") or [],
                "schema": store.schema_text(conn.name, tables=tables, limit=12000)})
        try:
            snapshot = engines.introspect(secret.reveal(), tables=tables)
        except Exception as e:  # noqa: BLE001
            return self._error(e, secret.reveal(), secret)
        lines = [f"TABLE {t['name']} (" + ", ".join(f"{c['name']} {c['type']}" for c in t.get("columns") or [])
                 + ")" for t in snapshot]
        return AdapterResult(ok=True, data={"connection": conn.name, "access": conn.access,
                                            "schema": "\n".join(lines)[:12000]})

    # ── Connection checks ───────────────────────────────────────────────

    def test(self, conn, secret: Secret) -> TestResult:
        from app.db_connections import engines
        from app.vault.redact import scrub

        result = engines.test(secret.reveal(), schema=str(conn.config.get("schema_name") or ""))
        message = scrub(str(result.get("error") or ""), self.secret_values(secret))
        return TestResult(ok=bool(result.get("ok")), message=message,
                          latency_ms=int(result.get("latency_ms") or 0),
                          detail={"server_version": result.get("server_version", ""),
                                  "table_count": result.get("table_count", 0)})

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        from app.db_connections import engines

        return {"tables": engines.introspect(secret.reveal(), schema=str(conn.config.get("schema_name") or ""))}

    def canonical_request(self, op, args: dict) -> dict:
        params, _ = self.parameters(op, args) if op.source != "builtin" else ((args or {}).get("params") or {}, [])
        return {"ref": op.ref, "params": params}
