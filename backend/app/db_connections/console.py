"""
The Databases page's SQL console: run typed SQL or uploaded .sql files on a
saved connection.

Rules, in order:
1. The connection's access decides what may run: read-only runs SELECTs only,
   and is rolled back even then; read-write runs anything.
2. A script that drops or empties tables (DROP, TRUNCATE, DELETE/UPDATE without
   WHERE) needs ``confirm_destructive``; without it nothing runs and the answer
   lists what would be lost.
3. Everything runs as one transaction unless the caller turns that off. A test run
   rolls back at the end. MySQL/MariaDB cannot undo schema changes, so a test run
   of a script with DDL is refused there rather than half-honoured.
4. After a run that kept schema changes, the connection's schema snapshot is
   refreshed: planners and agents see the new tables straight away.
5. Every run is in the audit log: who, which connection, how many statements, the
   outcome. The SQL itself is not stored there (it may hold data).
"""

from __future__ import annotations

import hashlib
import logging

from app.db_connections import scripts, store

logger = logging.getLogger(__name__)

#: Text typed into the console, and uploaded files together.
MAX_SQL_CHARS = 20_000_000
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
SQL_FILE_SUFFIXES = (".sql", ".txt", ".psql", ".pgsql", ".ddl", ".dml")


def decode_upload(name: str, data: bytes) -> str:
    """An uploaded file's text. UTF-8 (with or without BOM); a file that is not is
    refused rather than guessed at, because a wrong guess corrupts the data."""
    if not str(name or "").lower().endswith(SQL_FILE_SUFFIXES):
        raise store.DatabaseConnectionError(
            f"{name}: only SQL text files can be run ({', '.join(SQL_FILE_SUFFIXES)}).")
    if b"\x00" in data[:4096]:
        raise store.DatabaseConnectionError(
            f"{name} is binary. A pg_dump custom-format (-Fc) dump cannot run here: make a "
            "plain SQL dump (pg_dump -Fp) instead.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise store.DatabaseConnectionError(
            f"{name} is not UTF-8 text (byte {e.start}). Save it as UTF-8 and upload it again.") from e


def run(ref: str, sources: list[tuple[str, str]], *, dry_run: bool = False,
        confirm_destructive: bool = False, atomic: bool = True,
        max_rows: int = scripts.DEFAULT_RESULT_ROWS) -> dict:
    """Run ``sources`` (name, SQL text), in order, on connection ``ref``."""
    info = store.get(ref)
    total = sum(len(t) for _, t in sources)
    if total > MAX_SQL_CHARS:
        raise store.DatabaseConnectionError(
            f"That is {total:,} characters; one run takes at most {MAX_SQL_CHARS:,}. Split it.")
    plan = scripts.prepare(sources, info["engine"], atomic=atomic)
    read_only = info["access"] != "read_write"
    base = {"connection": info["name"], "sources": [n for n, _ in sources],
            "statements_total": len(plan.statements), "skipped": plan.skipped[:200],
            "skipped_count": len(plan.skipped)}

    if read_only and plan.writes:
        first = next(s for s in plan.statements if s.kind != "read")
        raise store.DatabaseConnectionError(
            f"{info['name']} is read-only, so only SELECT statements run here. "
            f"{first.source} line {first.line} changes data: {first.snippet()} "
            "Switch the connection to read and write to run it.")
    destructive = plan.destructive()
    if destructive and not confirm_destructive and not dry_run:
        return {**base, "ok": False, "needs_confirmation": True, "destructive": destructive,
                "destructive_count": sum(1 for s in plan.statements if s.destroys)}
    if dry_run and info["engine"] in ("mysql", "mariadb") and plan.has_ddl:
        raise store.DatabaseConnectionError(
            "MySQL and MariaDB save schema changes (CREATE, ALTER, DROP …) at once, so a test "
            "run of this script could not be undone. Run it for real, or test it on a copy.")

    url = store.url_for(info["name"], consumer="settings:database-sql", actor="user")
    if not url:
        raise store.DatabaseConnectionError(f"{info['secret_name']} is not in the vault.")
    result = scripts.execute(url, plan, atomic=atomic, dry_run=dry_run, max_rows=max_rows,
                             read_only=read_only)
    result.update({k: v for k, v in base.items() if k not in result})

    kept_schema = plan.has_ddl and result["statements_kept"] > 0
    if kept_schema:
        try:
            refreshed = store.test_saved(info["name"])
            result["schema_refreshed"] = True
            result["table_count"] = refreshed.get("table_count")
        except Exception as e:  # noqa: BLE001 — the run itself succeeded
            logger.warning("Schema refresh after SQL run on %s failed: %s", info["name"], e)
            result["schema_refreshed"] = False
    _audit(info, sources, result)
    return result


def _audit(info: dict, sources: list[tuple[str, str]], result: dict) -> None:
    try:
        from app.auth import store as auth_store
        from app.auth.context import current_principal, current_workspace_id

        digest = hashlib.sha256("\n".join(t for _, t in sources).encode("utf-8")).hexdigest()[:16]
        auth_store.audit(
            "database.sql_run", actor=current_principal(), target_type="database_connection",
            target_id=info["id"], workspace_id=current_workspace_id(),
            outcome="ok" if result.get("ok") else "failed",
            detail={"connection": info["name"], "sources": [n for n, _ in sources][:20],
                    "sha256_16": digest, "statements": result.get("statements_total"),
                    "statements_run": result.get("statements_run"),
                    "committed": result.get("committed"), "dry_run": result.get("dry_run"),
                    "rows_affected": result.get("rows_affected"),
                    "error": (result.get("error") or {}).get("error", "")[:300] or None})
    except Exception as e:  # noqa: BLE001 — never fail a run over the log
        logger.warning("Audit of SQL run on %s failed: %s", info.get("name"), e)
