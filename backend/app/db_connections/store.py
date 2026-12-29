"""
Connections: create, test, read back and delete — the URL always in the vault.

A connection's URL (password included) is a vault ``connection_string`` entry
named ``<NAME>_URL``; the row holds everything else. ``url_for`` resolves it
when a query runs — from the vault, else from the process environment under the
same name, which is how a deployment package supplies it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from sqlalchemy.exc import IntegrityError

from app.auth import scoping
from app.auth.context import acting_for
from app.database import SessionLocal
from app.db_connections import engines
from app.db_connections.engines import ConnectionParts, EngineError
from app.db_connections.models import DatabaseConnection

logger = logging.getLogger(__name__)

_NAME = re.compile(r"^[A-Z][A-Z0-9_]{1,40}$")
ACCESS = ("read_only", "read_write")


class DatabaseConnectionError(ValueError):
    """A change the store refuses; the message is for the user."""


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _session():
    if SessionLocal is None:
        raise DatabaseConnectionError("The platform database is not reachable.")
    return SessionLocal()


def normalise_name(text: str) -> str:
    name = re.sub(r"[^A-Z0-9]+", "_", str(text or "").upper()).strip("_")
    name = re.sub(r"_(URL|DATABASE_URL|CONNECTION|CONN)$", "", name)
    if name and not name[0].isalpha():
        name = "DB_" + name
    return name[:40]


def valid_name(name: str) -> bool:
    return bool(_NAME.match(name or ""))


def secret_name_for(name: str) -> str:
    return f"{name}_URL"


def _loads(raw: Optional[str], default):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def to_dict(row: DatabaseConnection, *, with_schema: bool = False) -> dict:
    snapshot = _loads(row.schema_snapshot, [])
    out = {
        "id": row.id, "workspace_id": row.workspace_id, "name": row.name,
        "label": row.label, "description": row.description or "",
        "engine": row.engine, "engine_label": engines.ENGINES.get(row.engine, {}).get("label", row.engine),
        "host": row.host or "", "port": row.port, "database": row.database or "",
        "username": row.username or "", "schema_name": row.schema_name or "",
        "ssl_mode": row.ssl_mode or "", "options": _loads(row.options, {}),
        "access": row.access, "secret_name": row.secret_name,
        "allowed_tables": _loads(row.allowed_tables, []),
        "status": row.status, "last_error": row.last_error or "",
        "last_tested_at": _iso(row.last_tested_at), "server_version": row.server_version or "",
        "table_count": len(snapshot), "tables": [t.get("name") for t in snapshot][:engines.MAX_TABLES],
        "origin": row.origin, "origin_ref": row.origin_ref,
        "created_at": _iso(row.created_at), "updated_at": _iso(row.updated_at),
        "driver_installed": engines.driver_installed(row.engine),
    }
    if with_schema:
        out["schema"] = snapshot
    return out


def _find(db, ref: str) -> Optional[DatabaseConnection]:
    ref = str(ref or "").strip()
    return (db.query(DatabaseConnection).filter(DatabaseConnection.id == ref).first()
            or scoping.find_named(db, DatabaseConnection, normalise_name(ref)))


def list_connections() -> list[dict]:
    db = _session()
    try:
        return [to_dict(r) for r in db.query(DatabaseConnection).order_by(DatabaseConnection.name).all()]
    finally:
        db.close()


def get(ref: str, *, with_schema: bool = False) -> dict:
    db = _session()
    try:
        row = _find(db, ref)
        if row is None:
            raise LookupError(f"No database connection '{ref}'.")
        return to_dict(row, with_schema=with_schema)
    finally:
        db.close()


def find(ref: str) -> Optional[dict]:
    try:
        return get(ref)
    except LookupError:
        return None
    except Exception as e:  # noqa: BLE001 — a lookup for a prompt must not fail it
        logger.debug("connection lookup failed: %s", e)
        return None


def _clean_tables(values: Optional[Iterable[str]]) -> list[str]:
    out = []
    for v in values or []:
        v = str(v or "").strip()[:128]
        if v and v not in out:
            out.append(v)
    return out[:200]


def _parts_from(data: dict, password: str) -> ConnectionParts:
    port = data.get("port")
    try:
        port = int(port) if port not in (None, "") else None
    except (TypeError, ValueError):
        raise DatabaseConnectionError("The port must be a number.")
    options = data.get("options") or {}
    if not isinstance(options, dict):
        raise DatabaseConnectionError("Options must be key/value pairs.")
    return ConnectionParts(engine=str(data.get("engine") or "").strip().lower(),
                           host=str(data.get("host") or "").strip(), port=port,
                           database=str(data.get("database") or "").strip(),
                           username=str(data.get("username") or "").strip(),
                           password=password, ssl_mode=str(data.get("ssl_mode") or "").strip(),
                           options=options)


def url_from_form(data: dict) -> str:
    """The URL a connection form describes: a pasted ``url``, or the parts."""
    try:
        if str(data.get("url") or "").strip():
            parts = engines.parse_url(str(data["url"]))
            return engines.compose_url(parts)
        return engines.compose_url(_parts_from(data, str(data.get("password") or "")))
    except EngineError as e:
        raise DatabaseConnectionError(str(e))


def test_form(data: dict) -> dict:
    """Test a connection before it is saved. Never stores anything."""
    url = url_from_form(data)
    result = engines.test(url, schema=str(data.get("schema_name") or ""))
    result["engine"] = engines.engine_of(url)
    return result


def create(data: dict, *, actor: str = "user", origin: str = "settings",
           origin_ref: Optional[str] = None) -> dict:
    """Save a connection. ``data`` is the form: name, label, engine, host, port,
    database, username, password (or a pasted ``url``), schema_name, ssl_mode,
    options, access, allowed_tables, description, ``save_untested``.

    The connection is tested first; one that fails is refused unless
    ``save_untested`` (a database reachable only from the deployed worker)."""
    from app.vault import store as vault

    if not vault.enabled():
        raise DatabaseConnectionError("The vault is switched off (Settings → Vault): a connection's "
                               "password can only be kept there.")
    name = normalise_name(data.get("name") or data.get("label") or data.get("database") or "")
    if not valid_name(name):
        raise DatabaseConnectionError("Name the connection like CLAIMS_DB: capital letters, digits and "
                               "underscores, starting with a letter.")
    access = str(data.get("access") or "read_only")
    if access not in ACCESS:
        raise DatabaseConnectionError("Access must be read_only or read_write.")
    url = url_from_form(data)
    parts = engines.parse_url(url)
    schema = str(data.get("schema_name") or "").strip()
    result = engines.test(url, schema=schema)
    if not result.get("ok") and not data.get("save_untested"):
        raise DatabaseConnectionError(f"Could not connect: {result.get('error')}. Fix the details, or "
                               "save it untested if only the deployed worker can reach it.")
    db = _session()
    try:
        if scoping.name_taken(db, DatabaseConnection, name):
            raise DatabaseConnectionError(f"A connection named {name} already exists.")
    finally:
        db.close()

    secret = vault.create_secret(
        name=secret_name_for(name), value=url, kind="connection_string",
        label=f"{data.get('label') or name} — connection URL",
        service=engines.ENGINES[parts.engine]["label"],
        description=f"Database connection {name} ({parts.database or 'database'} on "
                    f"{parts.host or 'local file'}). Managed from the Databases page.",
        tags=["database", parts.engine], origin="build" if origin == "build" else "settings",
        origin_ref=origin_ref, actor=actor)
    snapshot: list[dict] = []
    if result.get("ok"):
        try:
            snapshot = engines.introspect(url, schema=schema)
        except EngineError as e:
            logger.info("Schema snapshot for %s failed: %s", name, e)
    db = _session()
    try:
        row = DatabaseConnection(
            id=uuid.uuid4().hex, name=name,
            label=str(data.get("label") or "").strip()[:120] or name.replace("_", " ").title(),
            description=str(data.get("description") or "").strip()[:2000] or None,
            engine=parts.engine, host=parts.host or None, port=parts.port, database=parts.database or None,
            username=parts.username or None, schema_name=schema or None,
            ssl_mode=parts.ssl_mode or None, options=json.dumps(parts.options or {}),
            access=access, secret_name=secret["name"],
            allowed_tables=json.dumps(_clean_tables(data.get("allowed_tables"))),
            schema_snapshot=json.dumps(snapshot),
            status="ok" if result.get("ok") else "failed",
            last_error=None if result.get("ok") else str(result.get("error") or "")[:1000],
            last_tested_at=_now(), server_version=str(result.get("server_version") or "")[:200] or None,
            origin=origin if origin in ("settings", "build", "import") else "settings",
            origin_ref=(origin_ref or None) and str(origin_ref)[:200],
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return to_dict(row)
    except Exception as e:
        db.rollback()
        # The row failed: do not leave its URL orphaned in the vault.
        try:
            vault.delete_secret(secret["id"], actor=actor)
        except Exception:  # noqa: BLE001
            pass
        if isinstance(e, IntegrityError):   # another request saved the name since the check
            raise DatabaseConnectionError(f"A connection named {name} already exists.") from e
        raise
    finally:
        db.close()


def _current_password(row: DatabaseConnection) -> str:
    url = url_for(row.id, consumer="settings:database-connections", actor="user") or ""
    try:
        return engines.parse_url(url).password if url else ""
    except EngineError:
        return ""


def update(ref: str, data: dict, *, actor: str = "user") -> dict:
    """Change a connection. Connection details or a new password rewrite the
    vault entry; a blank password keeps the current one."""
    from app.vault import store as vault

    db = _session()
    try:
        row = _find(db, ref)
        if row is None:
            raise LookupError(f"No database connection '{ref}'.")
        for key in ("label", "description"):
            if key in data and data[key] is not None:
                setattr(row, key, str(data[key]).strip()[:2000 if key == "description" else 120] or None)
        if "access" in data and data["access"] is not None:
            if data["access"] not in ACCESS:
                raise DatabaseConnectionError("Access must be read_only or read_write.")
            row.access = data["access"]
        if "allowed_tables" in data and data["allowed_tables"] is not None:
            row.allowed_tables = json.dumps(_clean_tables(data["allowed_tables"]))
        if "schema_name" in data and data["schema_name"] is not None:
            row.schema_name = str(data["schema_name"]).strip() or None
        detail_keys = ("engine", "host", "port", "database", "username", "ssl_mode", "options", "url")
        if any(k in data and data[k] not in (None, "") for k in detail_keys) or data.get("password"):
            current = {"engine": row.engine, "host": row.host, "port": row.port, "database": row.database,
                       "username": row.username, "ssl_mode": row.ssl_mode,
                       "options": _loads(row.options, {})}
            merged = {**current, **{k: v for k, v in data.items() if k in detail_keys and v not in (None, "")}}
            merged["password"] = data.get("password") or _current_password(row)
            url = url_from_form(merged)
            parts = engines.parse_url(url)
            with acting_for(row.workspace_id):
                vault.set_value(row.secret_name, url, actor=actor)
            row.engine, row.host, row.port = parts.engine, parts.host or None, parts.port
            row.database, row.username = parts.database or None, parts.username or None
            row.ssl_mode, row.options = parts.ssl_mode or None, json.dumps(parts.options or {})
            row.status, row.last_error = "untested", None
        db.commit()
        db.refresh(row)
        name = row.name
    finally:
        db.close()
    if any(k in data for k in ("engine", "host", "port", "database", "username", "password", "url",
                               "schema_name")):
        return test_saved(name)
    return get(name)


def delete(ref: str, *, actor: str = "user", keep_secret: bool = False) -> dict:
    from app.vault import store as vault

    db = _session()
    try:
        row = _find(db, ref)
        if row is None:
            raise LookupError(f"No database connection '{ref}'.")
        out = to_dict(row)
        db.delete(row)
        db.commit()
    finally:
        db.close()
    if not keep_secret:
        try:
            with acting_for(out["workspace_id"]):
                vault.delete_secret(out["secret_name"], actor=actor)
        except Exception as e:  # noqa: BLE001 — the connection is gone either way
            logger.info("Vault entry %s not deleted: %s", out["secret_name"], e)
    return out


def url_for(name: str, *, consumer: str, actor: str = "system") -> Optional[str]:
    """The connection's URL right now: the vault, else the environment. None if neither."""
    row = find(name)
    secret_name = (row or {}).get("secret_name") or secret_name_for(normalise_name(name))
    try:
        from app.vault import store as vault

        with acting_for((row or {}).get("workspace_id")):
            resolved = vault.resolve([secret_name], consumer=consumer, actor=actor)
        if resolved.values.get(secret_name):
            return resolved.values[secret_name]
    except Exception as e:  # noqa: BLE001 — fall through to the environment
        logger.debug("vault resolution for %s failed: %s", secret_name, e)
    return os.environ.get(secret_name) or None


def test_saved(ref: str) -> dict:
    """Test a saved connection and refresh its schema snapshot."""
    info = get(ref)
    url = url_for(info["id"], consumer="settings:database-connections", actor="user")
    if not url:
        result = {"ok": False, "error": f"{info['secret_name']} is not in the vault or the environment."}
    else:
        result = engines.test(url, schema=info["schema_name"])
    snapshot = None
    if result.get("ok"):
        try:
            snapshot = engines.introspect(url, schema=info["schema_name"])
        except EngineError as e:
            result = {**result, "schema_error": str(e)}
    db = _session()
    try:
        row = _find(db, info["id"])
        row.status = "ok" if result.get("ok") else "failed"
        row.last_error = None if result.get("ok") else str(result.get("error") or "")[:1000]
        row.last_tested_at = _now()
        if result.get("server_version"):
            row.server_version = str(result["server_version"])[:200]
        if snapshot is not None:
            row.schema_snapshot = json.dumps(snapshot)
        db.commit()
        db.refresh(row)
        return {**to_dict(row), "test": result}
    finally:
        db.close()


# ── For prompts ───────────────────────────────────────────────────────────


def catalogue() -> list[dict]:
    """Connections for a planning prompt: never a URL or a password."""
    try:
        return [{"name": c["name"], "label": c["label"], "engine": c["engine_label"],
                 "database": c["database"], "access": c["access"], "status": c["status"],
                 "description": c["description"][:200], "tables": c["tables"][:40]}
                for c in list_connections()]
    except Exception as e:  # noqa: BLE001 — planning works without it
        logger.debug("database catalogue unavailable: %s", e)
        return []


def schema_text(name: str, *, tables: Optional[list[str]] = None, limit: int = 6000) -> str:
    """The connection's tables and columns as compact DDL-like lines."""
    try:
        info = get(name, with_schema=True)
    except Exception:  # noqa: BLE001
        return ""
    allowed = {t.lower() for t in info.get("allowed_tables") or []}
    wanted = {t.lower() for t in tables or []}
    lines: list[str] = []
    for table in info.get("schema") or []:
        tname = str(table.get("name") or "")
        if allowed and tname.lower() not in allowed:
            continue
        cols = ", ".join(f"{c['name']} {c['type']}{' PK' if c.get('primary_key') else ''}"
                         f"{' GENERATED' if c.get('generated') else ''}"
                         f"{'' if c.get('nullable', True) else ' NOT NULL'}"
                         for c in table.get("columns") or [])
        line = f"TABLE {tname} ({cols})"
        # Tables the work names first, then the rest while room is left.
        if wanted and tname.lower() in wanted:
            lines.insert(0, line)
        else:
            lines.append(line)
    text, used = [], 0
    for line in lines:
        if used + len(line) > limit:
            text.append(f"… {len(lines) - len(text)} more table(s) not shown")
            break
        text.append(line)
        used += len(line)
    return "\n".join(text)


def describe(name: str, *, tables: Optional[list[str]] = None, limit: int = 6000) -> dict[str, Any]:
    """One connection for an agent's instructions or a query author's prompt.
    ``tables`` are listed first; the rest follow while ``limit`` characters allow."""
    info = find(name) or {}
    return {"name": info.get("name") or name, "engine": info.get("engine_label") or "",
            "engine_key": info.get("engine") or "", "database": info.get("database") or "",
            "access": info.get("access") or "read_only",
            "schema_name": info.get("schema_name") or "",
            "schema": schema_text(name, tables=tables, limit=limit)}


def table_columns(name: str) -> dict[str, list[str]]:
    """``{table (lower case): [column, …]}`` from the connection's schema snapshot."""
    try:
        info = get(name, with_schema=True)
    except Exception:  # noqa: BLE001
        return {}
    return {str(t.get("name") or "").lower(): [str(c.get("name")) for c in t.get("columns") or []]
            for t in info.get("schema") or [] if t.get("name")}


def column_types(name: str) -> dict[str, dict[str, str]]:
    """``{table (lower case): {column (lower case): declared type}}`` from the snapshot."""
    try:
        info = get(name, with_schema=True)
    except Exception:  # noqa: BLE001
        return {}
    return {str(t.get("name") or "").lower(): {str(c.get("name") or "").lower(): str(c.get("type") or "")
                                               for c in t.get("columns") or [] if c.get("name")}
            for t in info.get("schema") or [] if t.get("name")}


def ensure_fresh(name: str, *, max_age_minutes: Optional[float] = None) -> dict[str, Any]:
    """Re-test a connection whose schema snapshot is older than ``max_age_minutes``
    (default: the ``DB_SCHEMA_MAX_AGE_MINUTES`` setting; 0 = always), so planning
    writes SQL against the tables as they are now. Never raises: a connection that
    cannot be reached keeps its last snapshot. Returns ``{"refreshed", "error"}``."""
    from datetime import timedelta

    if max_age_minutes is None:
        from app.config import settings

        max_age_minutes = float(getattr(settings, "DB_SCHEMA_MAX_AGE_MINUTES", 60) or 0)
    if max_age_minutes < 0:
        return {"refreshed": False, "error": ""}
    try:
        db = _session()
        try:
            row = _find(db, name)
            if row is None:
                return {"refreshed": False, "error": f"No database connection '{name}'."}
            tested = row.last_tested_at
            has_snapshot = bool(_loads(row.schema_snapshot, []))
        finally:
            db.close()
        if has_snapshot and tested and max_age_minutes > 0 and \
                _now() - tested < timedelta(minutes=max_age_minutes):
            return {"refreshed": False, "error": ""}
        result = test_saved(name)
        test = result.get("test") or {}
        error = "" if test.get("ok") and not test.get("schema_error") else \
            str(test.get("schema_error") or test.get("error") or "")
        if error:
            logger.info("Schema refresh of %s failed — keeping the last snapshot: %s", name, error)
        return {"refreshed": not error, "error": error}
    except Exception as e:  # noqa: BLE001 — planning goes on with the last snapshot
        logger.info("Schema refresh of %s skipped: %s", name, e)
        return {"refreshed": False, "error": str(e)}
