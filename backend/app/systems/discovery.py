"""
Running discovery and storing the catalog (design §6.4, §13.1).

``discover(connection)`` reads a connection's structure through the gateway's
credential and pool, stores the system, its entities and their masked samples,
and returns the diff against the previous discovery. ``ensure(connection)``
discovers only when the catalog is missing or older than ``max_age_minutes``.

Discovery is a planner-side read: it never writes to the user's system.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.database import SessionLocal
from app.systems import fingerprints, masking, sql_discovery
from app.systems.models import EntityRecord, SampleRecord, SystemRecord

logger = logging.getLogger(__name__)


class DiscoveryError(Exception):
    pass


def _loads(raw, default):
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def _engine_for(name: str):
    """(connection info, SQLAlchemy engine, engine name, secret) through the gateway."""
    from app.auth.context import current_workspace_id
    from app.gateway import adapters, connections, credentials

    conn = connections.get(name)
    if conn is None:
        raise DiscoveryError(f"No connection '{name}'.")
    if conn.adapter != "sql":
        raise DiscoveryError(f"Discovery for {conn.adapter} connections arrives in a later phase.")
    secret, why = credentials.resolve(conn, workspace_id=current_workspace_id(), actor="planner")
    if secret is None:
        raise DiscoveryError(f"{name} is not connected: {why}")
    adapter = adapters.get("sql")
    url = secret.reveal()
    engine = adapter._engine(conn, url)
    return conn, engine, adapter._engine_name(conn, url), secret, adapter


def discover(name: str) -> dict:
    """Discover ``name`` now. Returns ``{"connection", "status", "entities", "changes", "error"?}``."""
    from app.auth.context import current_workspace_id
    from app.gateway.connections import normalise_name
    from app.config import settings

    name = normalise_name(name)
    db = SessionLocal()
    try:
        system = db.query(SystemRecord).filter(SystemRecord.connection == name).first()
        if system is None:
            system = SystemRecord(id=uuid.uuid4().hex, connection=name, kind="sql", label=name)
            db.add(system)
        system.discovery_status = "running"
        db.commit()
        old = {e.name: _loads(e.definition, {}) for e in
               db.query(EntityRecord).filter(EntityRecord.connection == name).all()}
        overrides = {e.name: _loads(e.overrides, {}) for e in
                     db.query(EntityRecord).filter(EntityRecord.connection == name).all()}
    finally:
        db.close()

    try:
        conn, engine, engine_name, secret, adapter = _engine_for(name)
        found = sql_discovery.discover(
            engine, engine_name=engine_name, schema=str(conn.config.get("schema_name") or "") or None,
            allowed_tables=conn.config.get("allowed_tables") or None,
            sample_rows=int(settings.SYSTEMS_SAMPLE_ROWS), max_entities=int(settings.SYSTEMS_MAX_ENTITIES),
            salt=masking.workspace_salt(current_workspace_id()), overrides=overrides)
    except Exception as e:  # noqa: BLE001 — recorded on the system, redacted
        message = str(e)
        try:
            from app.vault.redact import scrub

            message = scrub(message, adapter.secret_values(secret)) if "secret" in locals() else message
        except Exception:  # noqa: BLE001
            pass
        message = f"{type(e).__name__}: {message}"[:1000]
        db = SessionLocal()
        try:
            row = db.query(SystemRecord).filter(SystemRecord.connection == name).first()
            if row is not None:
                row.discovery_status, row.discovery_error = "failed", message
                db.commit()
        finally:
            db.close()
        logger.warning("Discovery of %s failed: %s", name, message)
        return {"connection": name, "status": "failed", "error": message, "entities": 0, "changes": []}

    new = {e["name"]: e for e in found["entities"]}
    changes = fingerprints.diff({k: v for k, v in old.items()}, new) if old else []
    prints = {}
    db = SessionLocal()
    try:
        existing = {e.name: e for e in db.query(EntityRecord).filter(EntityRecord.connection == name).all()}
        for entity in found["entities"]:
            sample = entity.pop("sample", [])
            stats = entity.pop("stats", {})
            definition = {k: v for k, v in entity.items() if k not in ("row_estimate", "description")}
            prints[entity["name"]] = fingerprints.entity(entity)
            row = existing.pop(entity["name"], None)
            if row is None:
                row = EntityRecord(id=uuid.uuid4().hex, connection=name, name=entity["name"])
                db.add(row)
            row.kind = entity.get("kind") or "table"
            row.description = entity.get("description")
            row.definition = json.dumps(definition, default=str)
            row.row_estimate = entity.get("row_estimate")
            row.fingerprint = prints[entity["name"]]
            db.query(SampleRecord).filter(SampleRecord.connection == name,
                                          SampleRecord.entity == entity["name"]).delete()
            if sample or stats:
                db.add(SampleRecord(id=uuid.uuid4().hex, connection=name, entity=entity["name"],
                                    rows=json.dumps(sample, default=str), stats=json.dumps(stats, default=str)))
        for gone in existing.values():
            db.query(SampleRecord).filter(SampleRecord.connection == name,
                                          SampleRecord.entity == gone.name).delete()
            db.delete(gone)
        system = db.query(SystemRecord).filter(SystemRecord.connection == name).first()
        system.label = conn.label or name
        system.description = conn.description or None
        system.engine = engine_name
        system.timezone = found.get("timezone")
        system.fingerprint = fingerprints.system(prints)
        system.discovery_status = "ok"
        system.discovery_error = None
        system.discovered_at = datetime.now(timezone.utc).replace(tzinfo=None)
        system.stats = json.dumps({
            "entities": len(found["entities"]),
            "fields": sum(len(e.get("fields") or []) for e in found["entities"]),
            "domains": sum(1 for e in found["entities"] for f in e.get("fields") or [] if f.get("domain")),
            "relations": sum(len(e.get("relations") or []) for e in found["entities"]),
            "truncated": bool(found.get("truncated")),
        })
        db.commit()
    finally:
        db.close()
    return {"connection": name, "status": "ok", "entities": len(found["entities"]), "changes": changes,
            "timezone": found.get("timezone")}


def ensure(name: str, *, max_age_minutes: Optional[float] = None) -> Optional[dict]:
    """Discover when the catalog of ``name`` is missing, failed or too old. None when fresh."""
    from app.config import settings
    from app.gateway.connections import normalise_name

    name = normalise_name(name)
    age = settings.DB_SCHEMA_MAX_AGE_MINUTES if max_age_minutes is None else max_age_minutes
    db = SessionLocal()
    try:
        row = db.query(SystemRecord).filter(SystemRecord.connection == name).first()
        fresh = (row is not None and row.discovery_status == "ok" and row.discovered_at is not None
                 and (age < 0 or datetime.now(timezone.utc).replace(tzinfo=None) - row.discovered_at
                      < timedelta(minutes=age)))
    finally:
        db.close()
    return None if fresh else discover(name)
