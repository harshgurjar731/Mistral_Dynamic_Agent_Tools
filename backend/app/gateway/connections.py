"""
Gateway connections (design §4.3, §19 phase 1 step 3).

During the migration the Databases page still owns database connections: the
``database_connections`` row is the source of truth for what the user edits
(engine, host, access, the vault entry), and its ``gateway_connections`` mirror
holds what only the gateway knows (environment, policy, a disabled switch).

Three ways a mirror is kept current, so nothing depends on one of them:

* :func:`migrate_legacy` on start: one mirror per database connection;
* :func:`get`: a lookup re-reads the database connection and updates its
  mirror when it changed, or makes the mirror if it is missing;
* a connection deleted from the Databases page is gone for the gateway too.

A deployment package may run without any connection row; then
:func:`implicit` describes the connection from its name alone, as
``store.url_for`` did: the secret ``<NAME>_URL`` from the environment.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from app.auth import scoping
from app.database import SessionLocal
from app.gateway.models import GatewayConnection

logger = logging.getLogger(__name__)

ACCESS = ("read_only", "read_write")
ENVIRONMENTS = ("production", "staging", "sandbox")
STATUSES = ("untested", "ok", "failing", "disabled")
_NON_PRODUCTION = re.compile(r"\b(demo|test|testing|staging|stage|sandbox|dev|development|qa|uat)\b", re.I)


@dataclass
class ConnectionInfo:
    name: str
    adapter: str = "sql"
    label: str = ""
    description: str = ""
    config: dict = field(default_factory=dict)
    secret_name: str = ""
    auth: dict = field(default_factory=lambda: {"kind": "connection_string"})
    access: str = "read_only"
    environment: str = "production"
    policy: dict = field(default_factory=dict)
    status: str = "untested"
    last_error: str = ""
    id: str = ""
    workspace_id: Optional[str] = None
    legacy_db_connection_id: Optional[str] = None
    #: Described from its name only (no row anywhere): a deployment package.
    implicit: bool = False
    #: Set on the copy of this connection a ``copy``-mode call runs against
    #: (design §7.2): the adapter keeps a separate pool for it.
    copy_id: Optional[str] = None

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "adapter": self.adapter, "label": self.label,
                "description": self.description, "config": self.config,
                "secret_name": self.secret_name, "auth": self.auth, "access": self.access,
                "environment": self.environment, "policy": self.policy, "status": self.status,
                "last_error": self.last_error, "legacy_db_connection_id": self.legacy_db_connection_id,
                "implicit": self.implicit}


def _loads(raw: Optional[str], default: Any) -> Any:
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def guess_environment(name: str, description: str = "") -> str:
    """``staging`` when the name or description says demo/test/staging/dev, else ``production``.
    Production is the safe default: record mode refuses its writes (design §4.8)."""
    text = f"{name.replace('_', ' ')} {description or ''}"
    return "staging" if _NON_PRODUCTION.search(text) else "production"


def _legacy_config(row) -> dict:
    return {"engine": row.engine, "host": row.host or "", "port": row.port,
            "database": row.database or "", "username": row.username or "",
            "schema_name": row.schema_name or "", "ssl_mode": row.ssl_mode or "",
            "options": _loads(row.options, {}), "allowed_tables": _loads(row.allowed_tables, [])}


def _legacy_status(status: str) -> str:
    return {"ok": "ok", "failed": "failing"}.get(str(status or ""), "untested")


def _info(row: GatewayConnection) -> ConnectionInfo:
    return ConnectionInfo(
        name=row.name, adapter=row.adapter or "sql", label=row.label or row.name,
        description=row.description or "", config=_loads(row.config, {}),
        secret_name=row.secret_name, auth=_loads(row.auth, {"kind": "connection_string"}),
        access=row.access if row.access in ACCESS else "read_only",
        environment=row.environment if row.environment in ENVIRONMENTS else "production",
        policy=_loads(row.policy, {}), status=row.status or "untested",
        last_error=row.last_error or "", id=row.id, workspace_id=row.workspace_id,
        legacy_db_connection_id=row.legacy_db_connection_id)


def _sync_from_legacy(db, legacy, row: Optional[GatewayConnection]) -> tuple[GatewayConnection, bool]:
    """The mirror of ``legacy``, created or brought up to date. Returns (row, changed)."""
    wanted = {
        "label": legacy.label or legacy.name,
        "description": legacy.description,
        "config": json.dumps(_legacy_config(legacy), sort_keys=True),
        "secret_name": legacy.secret_name,
        "access": legacy.access if legacy.access in ACCESS else "read_only",
        "last_error": legacy.last_error,
        "last_tested_at": legacy.last_tested_at,
    }
    if row is None:
        row = GatewayConnection(
            id=uuid.uuid4().hex, workspace_id=legacy.workspace_id, name=legacy.name, adapter="sql",
            auth=json.dumps({"kind": "connection_string"}),
            environment=guess_environment(legacy.name, legacy.description or ""),
            status=_legacy_status(legacy.status), legacy_db_connection_id=legacy.id, **wanted)
        db.add(row)
        return row, True
    changed = False
    for key, value in wanted.items():
        if getattr(row, key) != value:
            setattr(row, key, value)
            changed = True
    if row.status != "disabled" and row.status != _legacy_status(legacy.status):
        row.status = _legacy_status(legacy.status)
        changed = True
    if row.legacy_db_connection_id != legacy.id:
        row.legacy_db_connection_id = legacy.id
        changed = True
    return row, changed


def normalise_name(text: str) -> str:
    from app.db_connections.store import normalise_name as legacy_normalise

    return legacy_normalise(text)


def get(name: str) -> Optional[ConnectionInfo]:
    """The connection called ``name`` in the current workspace, or None."""
    if SessionLocal is None:
        return None
    from app.db_connections.models import DatabaseConnection

    name = normalise_name(name)
    if not name:
        return None
    db = SessionLocal()
    try:
        rows = db.query(GatewayConnection).filter(GatewayConnection.name == name).all()
        legacy = scoping.find_named(db, DatabaseConnection, name)
        row = scoping.own_row(rows) if legacy is None else scoping.row_beside(rows, legacy.workspace_id)
        if legacy is not None:
            owner = legacy.workspace_id
            row, changed = _sync_from_legacy(db, legacy, row)
            if changed:
                try:
                    db.commit()
                except Exception as e:  # noqa: BLE001 — a lookup still answers
                    db.rollback()
                    logger.info("Gateway mirror of %s not saved: %s", name, e)
                    row = scoping.row_beside(db.query(GatewayConnection)
                                             .filter(GatewayConnection.name == name).all(), owner)
                    if row is None:
                        return None
        elif row is not None and row.legacy_db_connection_id:
            # Deleted from the Databases page: the connection is gone.
            return None
        return _info(row) if row is not None else None
    finally:
        db.close()


def implicit(name: str, *, access: str) -> ConnectionInfo:
    """A connection known only by name: its secret ``<NAME>_URL`` from the
    environment or the vault. ``access`` comes from what the operation does,
    as the legacy runner did for a package without the connection row."""
    from app.db_connections.store import secret_name_for

    name = normalise_name(name)
    return ConnectionInfo(name=name, label=name, secret_name=secret_name_for(name),
                          access=access if access in ACCESS else "read_only",
                          environment=guess_environment(name), implicit=True)


def list_connections() -> list[ConnectionInfo]:
    if SessionLocal is None:
        return []
    from app.db_connections.models import DatabaseConnection

    db = SessionLocal()
    try:
        names = {r.name for r in db.query(GatewayConnection.name).all()}
        names |= {r.name for r in db.query(DatabaseConnection.name).all()}
    finally:
        db.close()
    return [c for c in (get(n) for n in sorted(names)) if c is not None]


def update(name: str, *, environment: Optional[str] = None, policy: Optional[dict] = None,
           disabled: Optional[bool] = None) -> ConnectionInfo:
    """Change what only the gateway owns. Engine, host, access and the
    credential are changed on the Databases page."""
    info = get(name)
    if info is None or info.implicit:
        raise LookupError(f"No connection '{name}'.")
    if environment is not None and environment not in ENVIRONMENTS:
        raise ValueError(f"environment must be one of {', '.join(ENVIRONMENTS)}.")
    if policy is not None and not isinstance(policy, dict):
        raise ValueError("policy must be an object.")
    db = SessionLocal()
    try:
        row = scoping.row_beside(db.query(GatewayConnection)
                                 .filter(GatewayConnection.name == info.name).all(), info.workspace_id)
        if environment is not None:
            row.environment = environment
        if policy is not None:
            row.policy = json.dumps(policy, sort_keys=True)
        if disabled is True:
            row.status = "disabled"
        elif disabled is False and row.status == "disabled":
            row.status = "untested"
        db.commit()
    finally:
        db.close()
    return get(info.name)


def migrate_legacy() -> dict:
    """One gateway connection per database connection, one operation per saved
    query. Idempotent: rows that already have a mirror are only brought up to date.
    Runs unscoped at start, so every workspace's rows are covered."""
    if SessionLocal is None:
        return {"connections": 0, "operations": 0}
    from app.auth.context import unscoped
    from app.db_connections.models import DatabaseConnection, DatabaseQuery
    from app.gateway import operations

    made = {"connections": 0, "operations": 0}
    with unscoped():
        db = SessionLocal()
        try:
            for legacy in db.query(DatabaseConnection).all():
                row = (db.query(GatewayConnection)
                       .filter(GatewayConnection.workspace_id == legacy.workspace_id,
                               GatewayConnection.name == legacy.name).first())
                row, changed = _sync_from_legacy(db, legacy, row)
                if changed:
                    made["connections"] += 1
            db.commit()
            for query in db.query(DatabaseQuery).all():
                if operations.sync_legacy_row(db, query):
                    made["operations"] += 1
            db.commit()
        except Exception as e:  # noqa: BLE001 — start-up goes on; lookups migrate lazily
            db.rollback()
            logger.warning("Gateway migration of database connections incomplete: %s", e)
        finally:
            db.close()
    if made["connections"] or made["operations"]:
        logger.info("Gateway: %d connection(s) and %d operation(s) mirrored from the Databases page",
                    made["connections"], made["operations"])
    return made


#: Adapters whose connections are made here rather than on the Databases page.
OWN_ADAPTERS = ("http", "web", "mcp", "files", "mail", "graphql", "soap", "mcp_remote", "queue", "ldap")
_HTTP_AUTH = ("none", "api_key", "bearer", "basic", "oauth2_client_credentials")
#: Auth kinds per adapter. ``secret``: the vault entry is the whole credential
#: (a broker URL); every kind but ``none`` needs a vault entry.
AUTH_KINDS = {"http": _HTTP_AUTH, "graphql": _HTTP_AUTH, "soap": _HTTP_AUTH, "mcp_remote": _HTTP_AUTH,
              "web": ("none",), "mcp": ("none",), "files": ("none",), "mail": ("none", "basic"),
              "queue": ("secret",), "ldap": ("none", "basic")}
#: Adapters whose ``config.base_url`` is an HTTP endpoint.
_HTTP_LIKE = ("http", "graphql", "soap", "mcp_remote")


def save(*, name: str, adapter: str, config: dict, auth: Optional[dict] = None, secret_name: str = "",
         access: str = "read_only", environment: Optional[str] = None, label: str = "",
         description: str = "", policy: Optional[dict] = None, admin: bool = False) -> ConnectionInfo:
    """Create or replace a connection the gateway owns (an API, connector, folder or mailbox).

    ``config.private_network`` (an HTTP system inside the company network) is
    kept only when ``admin`` is true; otherwise it is dropped (design §12.3).
    No secret is stored here: ``secret_name`` names the vault entry.
    """
    from app.auth.context import current_workspace_id

    name = normalise_name(name)
    if not name:
        raise ValueError("A connection needs a name.")
    if adapter not in OWN_ADAPTERS:
        raise ValueError(f"adapter must be one of {', '.join(OWN_ADAPTERS)} (databases are added on the "
                         "Databases page).")
    auth = dict(auth or {"kind": "none"})
    kind = str(auth.get("kind") or "none")
    if kind not in AUTH_KINDS[adapter]:
        raise ValueError(f"auth.kind must be one of {', '.join(AUTH_KINDS[adapter])} for {adapter}.")
    if kind != "none" and not secret_name:
        raise ValueError(f"auth {kind} needs secret_name: the vault entry holding the credential.")
    if access not in ACCESS:
        raise ValueError(f"access must be one of {', '.join(ACCESS)}.")
    if environment is not None and environment not in ENVIRONMENTS:
        raise ValueError(f"environment must be one of {', '.join(ENVIRONMENTS)}.")
    config = dict(config or {})
    if config.get("private_network") and not admin:
        config.pop("private_network")
    if adapter in _HTTP_LIKE:
        from urllib.parse import urlsplit

        base = urlsplit(str(config.get("base_url") or ""))
        if base.scheme not in ("http", "https") or not base.hostname:
            raise ValueError("config.base_url must be an http(s) URL with a host.")
        if base.username or base.password:
            raise ValueError("config.base_url may not contain a user name or password; use the vault.")
    if adapter == "ldap" and not str(config.get("base_dn") or "").strip():
        raise ValueError("config.base_dn names the part of the directory the connection may read.")
    if adapter == "queue" and not config.get("queues"):
        raise ValueError("config.queues lists the queues the connection may use.")
    for key in ("password", "token", "api_key", "secret", "client_secret"):
        if key in config:
            raise ValueError(f"config.{key} looks like a secret; put it in the vault and name it in secret_name.")
    db = SessionLocal()
    try:
        row = db.query(GatewayConnection).filter(GatewayConnection.name == name).first()
        if row is not None and (row.legacy_db_connection_id or row.adapter == "sql"):
            raise ValueError(f"{name} is a database connection; edit it on the Databases page.")
        if row is None:
            row = GatewayConnection(id=uuid.uuid4().hex, workspace_id=current_workspace_id(), name=name)
            db.add(row)
        row.adapter = adapter
        row.label = label or name
        row.description = description or ""
        row.config = json.dumps(config, sort_keys=True)
        row.auth = json.dumps(auth, sort_keys=True)
        row.secret_name = secret_name or ""
        row.access = access
        row.environment = environment or guess_environment(name, description)
        row.policy = json.dumps(policy or {}, sort_keys=True)
        if row.status != "disabled":
            row.status = "untested"
        db.commit()
    finally:
        db.close()
    return get(name)


def delete(name: str) -> None:
    info = get(name)
    if info is None or info.adapter not in OWN_ADAPTERS:
        raise LookupError(f"No connection '{name}' managed here.")
    from app.gateway.models import GatewayOperation

    db = SessionLocal()
    try:
        db.query(GatewayOperation).filter(GatewayOperation.connection == info.name).delete()
        db.query(GatewayConnection).filter(GatewayConnection.name == info.name).delete()
        db.commit()
    finally:
        db.close()
