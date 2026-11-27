"""
Database connections and query activities in a deployment package.

``export`` writes what a package needs to run the workflow's database steps
and agents' database tools on another server: each connection's definition
(never its URL or password) and every query activity's statement. The package's
bootstrap ``import_seed``s it into the worker's own database, then checks each
connection. The URL itself comes from the server's ``.env`` under the
connection's vault name (``<NAME>_URL``) — ``store.url_for`` falls back to the
environment, so the same code runs unchanged.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Iterable

logger = logging.getLogger(__name__)


def connections_in_text(text: str, known: Iterable[str]) -> set[str]:
    """Connection names an agent's instructions mention (whole words)."""
    out = set()
    for name in known:
        if name and re.search(rf"(?<![A-Z0-9_]){re.escape(name)}(?![A-Z0-9_])", text or ""):
            out.add(name)
    return out


def export(connection_names: Iterable[str], query_names: Iterable[str]) -> dict:
    """``{"connections": [...], "queries": [...]}`` for a package's seed file.
    Raises LookupError naming what does not exist."""
    from app.db_connections import queries, store

    qs = []
    missing = []
    names = set(connection_names)
    for qname in sorted(set(query_names)):
        q = queries.get(qname)
        if q is None:
            missing.append(f"query activity '{qname}'")
            continue
        names.add(q["connection_name"])
        qs.append({k: q[k] for k in ("name", "description", "connection_name", "sql", "mode",
                                     "input_schema", "output_schema", "returns", "param_map",
                                     "output_path", "max_rows", "workflow_name", "capability_id",
                                     "version")})
    conns = []
    for name in sorted(names):
        c = store.find(name)
        if c is None:
            missing.append(f"database connection '{name}'")
            continue
        full = store.get(name, with_schema=True)
        conns.append({k: full[k] for k in ("name", "label", "description", "engine", "host", "port",
                                           "database", "username", "schema_name", "ssl_mode",
                                           "options", "access", "secret_name", "allowed_tables")}
                     | {"schema_snapshot": full.get("schema") or []})
    if missing:
        raise LookupError("The workflow uses " + ", ".join(missing) + ", which no longer exist(s).")
    return {"connections": conns, "queries": qs}


def import_seed(data: dict, *, check: bool = True) -> list[str]:
    """Load a package's seed into this database (idempotent, by name). One line
    per connection, saying whether it was reachable."""
    from app.database import SessionLocal
    from app.db_connections import engines, store
    from app.db_connections.models import DatabaseConnection, DatabaseQuery
    from app.db_setup import prepare_database

    prepare_database(seed_rules=False)
    db = SessionLocal()
    try:
        for c in data.get("connections") or []:
            row = db.query(DatabaseConnection).filter(DatabaseConnection.name == c["name"]).first()
            if row is None:
                row = DatabaseConnection(id=uuid.uuid4().hex, name=c["name"], origin="import")
                db.add(row)
            row.label = c.get("label") or c["name"]
            row.description = c.get("description") or None
            row.engine = c["engine"]
            row.host, row.port, row.database = c.get("host") or None, c.get("port"), c.get("database") or None
            row.username, row.schema_name = c.get("username") or None, c.get("schema_name") or None
            row.ssl_mode = c.get("ssl_mode") or None
            row.options = json.dumps(c.get("options") or {})
            row.access = c.get("access") or "read_only"
            row.secret_name = c.get("secret_name") or store.secret_name_for(c["name"])
            row.allowed_tables = json.dumps(c.get("allowed_tables") or [])
            row.schema_snapshot = json.dumps(c.get("schema_snapshot") or [])
            row.status = row.status or "untested"
        for q in data.get("queries") or []:
            row = db.query(DatabaseQuery).filter(DatabaseQuery.name == q["name"]).first()
            if row is None:
                row = DatabaseQuery(id=uuid.uuid4().hex, name=q["name"])
                db.add(row)
            row.description = q.get("description") or ""
            row.connection_name = q["connection_name"]
            row.sql, row.mode = q["sql"], q.get("mode") or "read"
            row.input_schema = json.dumps(q.get("input_schema") or {})
            row.output_schema = json.dumps(q.get("output_schema") or {})
            row.returns = q.get("returns") or "many"
            row.param_map = json.dumps(q.get("param_map") or {})
            row.output_path = q.get("output_path") or None
            row.max_rows = int(q.get("max_rows") or engines.DEFAULT_MAX_ROWS)
            row.workflow_name, row.capability_id = q.get("workflow_name"), q.get("capability_id")
            row.version = int(q.get("version") or 1)
        db.commit()
    finally:
        db.close()

    lines = []
    for c in data.get("connections") or []:
        secret = c.get("secret_name") or store.secret_name_for(c["name"])
        url = store.url_for(c["name"], consumer="deployment:bootstrap")
        if not url:
            lines.append(f"{c['name']}: {secret} is not set in .env — its steps fail until it is")
            continue
        if not check:
            lines.append(f"{c['name']}: configured")
            continue
        result = engines.test(url, schema=c.get("schema_name") or "")
        lines.append(f"{c['name']}: " + (f"reachable ({result.get('table_count', 0)} tables)"
                                         if result.get("ok") else f"NOT reachable — {result.get('error')}"))
    n = len(data.get("queries") or [])
    if n:
        lines.append(f"{n} query activit{'y' if n == 1 else 'ies'} loaded")
    return lines
