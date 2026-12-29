"""
The operation registry (design §4.3 "Operation", §4.6.1).

Operations come from three places in phase 1:

* **statement** operations mirror the saved query activities (``dbq_*``,
  ``database_queries``). The Databases page and the planner still write those
  rows; each has one ``gateway_operations`` row, ``<CONNECTION>.<name without
  dbq_>``, brought up to date whenever it is looked up, so a query edited by
  hand is run as edited.
* **builtin** operations every SQL connection has, never stored:
  ``query`` (one read, for agents and the console), ``execute`` (one write,
  for agents on a read-write connection — what ``query_database`` always
  allowed), ``describe`` (the schema snapshot) and ``explain``.
* **user** operations, registered through :func:`register_statement`.

A step names its operation by tool name (``dbq_fetch_context``) or by ref
(``O2C_DB.fetch_context``); :func:`resolve` accepts both.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from app.auth import scoping
from app.database import SessionLocal
from app.gateway.models import GatewayConnection, GatewayOperation, GatewayOperationVersion

logger = logging.getLogger(__name__)

SOURCES = ("builtin", "discovered", "statement", "user")
EFFECTS = ("none", "read", "write", "external")
IDEMPOTENCY = ("natural", "keyed", "ledger", "none")

#: name → (effect, idempotency, description)
SQL_BUILTINS: dict[str, tuple[str, str, str]] = {
    "query": ("read", "natural", "Run one read-only, parameterised statement."),
    "execute": ("write", "none", "Run one parameterised write (read-write connections only)."),
    "describe": ("none", "natural", "The connection's tables and columns."),
    "explain": ("read", "natural", "The database's plan for one read statement."),
}

_BUILTIN_INPUT = {
    "query": {"type": "object", "properties": {
        "sql": {"type": "string"}, "params": {"type": "object"}, "max_rows": {"type": "integer"}},
        "required": ["sql"]},
    "execute": {"type": "object", "properties": {
        "sql": {"type": "string"}, "params": {"type": "object"}}, "required": ["sql"]},
    "describe": {"type": "object", "properties": {
        "tables": {"type": "array", "items": {"type": "string"}}}},
    "explain": {"type": "object", "properties": {
        "sql": {"type": "string"}, "params": {"type": "object"}}, "required": ["sql"]},
}


@dataclass
class OperationInfo:
    ref: str
    connection: str
    name: str
    source: str = "statement"
    effect: str = "read"
    input_schema: dict = field(default_factory=dict)
    output_schema: dict = field(default_factory=dict)
    definition: dict = field(default_factory=dict)
    idempotency: str = "ledger"
    probe: str = ""
    compensation: str = ""
    version: int = 1
    status: str = "active"
    workflow_name: str = ""
    step_id: str = ""
    legacy_query_name: str = ""
    #: The workspace that owns it: its connection is looked up there.
    workspace_id: Optional[str] = None

    @property
    def writes(self) -> bool:
        return self.effect in ("write", "external")

    def to_dict(self) -> dict:
        return {"ref": self.ref, "connection": self.connection, "name": self.name,
                "source": self.source, "effect": self.effect, "input_schema": self.input_schema,
                "output_schema": self.output_schema, "definition": self.definition,
                "idempotency": self.idempotency, "probe": self.probe,
                "compensation": self.compensation, "version": self.version, "status": self.status,
                "workflow_name": self.workflow_name, "step_id": self.step_id,
                "legacy_query_name": self.legacy_query_name}


def _loads(raw: Optional[str], default: Any) -> Any:
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def op_name_for_query(query_name: str) -> str:
    from app.db_connections.queries import PREFIX

    name = str(query_name or "").split("@", 1)[0]
    return name[len(PREFIX):] if name.startswith(PREFIX) else name


def ref_for_query(connection: str, query_name: str) -> str:
    return f"{connection}.{op_name_for_query(query_name)}"


def _engine_of(db, connection: str, workspace_id: Optional[str]) -> str:
    from app.db_connections.models import DatabaseConnection

    row = scoping.row_beside(db.query(DatabaseConnection).filter(DatabaseConnection.name == connection).all(),
                             workspace_id)
    return (row.engine if row else "") or "postgresql"


def _statement_facts(sql: str, engine: str) -> tuple[str, str]:
    """(effect, idempotency) for saved SQL: a write is ``natural`` when every
    statement is (design rule E2, checked on the parse tree), else ``ledger``."""
    from app.gateway.adapters import sql_guard

    try:
        infos = sql_guard.inspect(sql, engine, allow_write_set=True, max_statements=10_000)
    except sql_guard.GuardError:
        # Refused at run time with the reason; here only the class is needed.
        return "write", "ledger"
    if sql_guard.kind_of(infos) == "read":
        return "read", "natural"
    return "write", ("natural" if all(i.natural for i in infos if i.kind == "write") else "ledger")


def _snapshot(db, row: GatewayOperation) -> None:
    """Keep ``row`` as it is now, at its current version, before it changes."""
    exists = (db.query(GatewayOperationVersion.id)
              .filter(GatewayOperationVersion.workspace_id == row.workspace_id,
                      GatewayOperationVersion.ref == row.ref,
                      GatewayOperationVersion.version == (row.version or 1)).first())
    if exists is None:
        db.add(GatewayOperationVersion(
            id=uuid.uuid4().hex, workspace_id=row.workspace_id, ref=row.ref, version=row.version or 1,
            effect=row.effect, input_schema=row.input_schema or "{}", output_schema=row.output_schema or "{}",
            definition=row.definition or "{}", idempotency=row.idempotency or "ledger", probe=row.probe))


def at_version(op: "OperationInfo", version: int) -> Optional["OperationInfo"]:
    """``op`` as it was at ``version`` (the current one, or a snapshot); None when
    that version was never kept."""
    if int(version) == int(op.version):
        return op
    if SessionLocal is None:
        return None
    db = SessionLocal()
    try:
        snap = (db.query(GatewayOperationVersion)
                .filter(GatewayOperationVersion.ref == op.ref, GatewayOperationVersion.version == int(version))
                .first())
        if snap is None:
            return None
        from dataclasses import replace

        return replace(op, effect=snap.effect, input_schema=_loads(snap.input_schema, {}),
                       output_schema=_loads(snap.output_schema, {}), definition=_loads(snap.definition, {}),
                       idempotency=snap.idempotency or "ledger", probe=snap.probe or "", version=snap.version)
    finally:
        db.close()


def _info(row: GatewayOperation) -> OperationInfo:
    return OperationInfo(
        ref=row.ref, connection=row.connection, name=row.name, source=row.source,
        effect=row.effect, input_schema=_loads(row.input_schema, {}),
        output_schema=_loads(row.output_schema, {}), definition=_loads(row.definition, {}),
        idempotency=row.idempotency or "ledger", probe=row.probe or "",
        compensation=row.compensation or "", version=row.version or 1,
        status=row.status or "active", workflow_name=row.workflow_name or "",
        step_id=row.step_id or "", legacy_query_name=row.legacy_query_name or "",
        workspace_id=row.workspace_id)


def sync_legacy_row(db, query) -> bool:
    """Create or update the operation mirroring the ``DatabaseQuery`` row ``query``.
    Gateway-only fields — a probe, an idempotency class set to ``none`` or
    ``keyed`` by hand, a disabled status — survive. Returns whether it changed."""
    ref = ref_for_query(query.connection_name, query.name)
    row = (db.query(GatewayOperation)
           .filter(GatewayOperation.workspace_id == query.workspace_id,
                   GatewayOperation.legacy_query_name == query.name).first())
    engine = _engine_of(db, query.connection_name, query.workspace_id)
    effect, idempotency = _statement_facts(query.sql, engine)
    if query.mode == "write":
        effect = "write"
    definition = {"sql": query.sql, "param_map": _loads(query.param_map, {}),
                  "output_path": query.output_path or "", "returns": query.returns or "many",
                  "max_rows": query.max_rows, "mode": query.mode}
    wanted = {"ref": ref, "connection": query.connection_name, "name": op_name_for_query(query.name),
              "effect": effect, "input_schema": query.input_schema or "{}",
              "output_schema": query.output_schema or "{}",
              "definition": json.dumps(definition, sort_keys=True),
              "version": query.version or 1, "workflow_name": query.workflow_name,
              "step_id": query.capability_id}
    if row is None:
        db.add(GatewayOperation(id=uuid.uuid4().hex, workspace_id=query.workspace_id, source="statement",
                                idempotency=idempotency if effect == "write" else "natural",
                                status="active", legacy_query_name=query.name, **wanted))
        return True
    changed = False
    if row.version != wanted["version"]:
        _snapshot(db, row)
    for key, value in wanted.items():
        if getattr(row, key) != value:
            setattr(row, key, value)
            changed = True
    if effect == "write":
        if row.idempotency not in ("none", "keyed") and row.idempotency != idempotency:
            row.idempotency = idempotency
            changed = True
    elif row.idempotency != "natural":
        row.idempotency = "natural"
        changed = True
    if row.status == "missing":
        row.status = "active"
        changed = True
    return changed


def builtin(connection: str, name: str) -> Optional[OperationInfo]:
    spec = SQL_BUILTINS.get(name)
    if spec is None:
        return None
    effect, idempotency, description = spec
    return OperationInfo(ref=f"{connection}.{name}", connection=connection, name=name,
                         source="builtin", effect=effect, idempotency=idempotency,
                         input_schema=_BUILTIN_INPUT[name],
                         definition={"builtin": name, "description": description})


def _adapter_builtin(connection: str, name: str) -> Optional[OperationInfo]:
    """A built-in of a non-SQL connection (web ``fetch``, files ``read`` …), or None."""
    from app.gateway import adapters, connections

    db = SessionLocal()
    try:
        row = scoping.find_named(db, GatewayConnection, connection)
        kind = row.adapter if row is not None else None
    finally:
        db.close()
    if kind in (None, "sql"):
        return None
    adapter = adapters.get(kind)
    conn = connections.get(connection)
    if adapter is None or conn is None:
        return None
    return next((op for op in adapter.builtin_operations(conn) if op.name == name), None)


def _mirrors(db, query_name: str) -> list[GatewayOperation]:
    return db.query(GatewayOperation).filter(GatewayOperation.legacy_query_name == query_name).all()


def _from_query_name(db, name: str) -> Optional[OperationInfo]:
    from app.db_connections.models import DatabaseQuery

    queries = db.query(DatabaseQuery).filter(DatabaseQuery.name == name).all()
    query = scoping.own_row(queries)
    if query is None:
        if queries:
            return None   # in several workspaces, and none is current
        row = scoping.own_row(_mirrors(db, name))
        if row is not None and row.status != "missing":
            row.status = "missing"
            db.commit()
        return None
    owner = query.workspace_id
    if sync_legacy_row(db, query):
        try:
            db.commit()
        except Exception as e:  # noqa: BLE001 — two lookups raced; read back the winner
            db.rollback()
            logger.info("Operation mirror of %s not saved: %s", name, e)
    row = scoping.row_beside(_mirrors(db, name), owner)
    return _info(row) if row is not None else None


def resolve(ref: str) -> Optional[OperationInfo]:
    """The operation ``ref`` names — a tool name (``dbq_x``) or ``CONN.op`` — or None."""
    if SessionLocal is None:
        return None
    from app.db_connections.queries import PREFIX

    ref = str(ref or "").strip().split("@", 1)[0]
    if not ref:
        return None
    db = SessionLocal()
    try:
        if ref.startswith(PREFIX) and "." not in ref:
            return _from_query_name(db, ref)
        if "." not in ref:
            return None
        connection, name = ref.split(".", 1)
        row = scoping.own_row(db.query(GatewayOperation).filter(GatewayOperation.ref == ref).all())
        if row is None:
            other = _adapter_builtin(connection, name)
            if other is not None:
                return other
        if row is None and name in SQL_BUILTINS:
            return builtin(connection, name)
        if row is None:
            # A saved query named by its ref before its mirror was made.
            op = _from_query_name(db, PREFIX + name)
            return op if op is not None and op.connection == connection else None
        if row.legacy_query_name:
            return _from_query_name(db, row.legacy_query_name)
        return _info(row)
    finally:
        db.close()


def list_operations(connection: Optional[str] = None, *, status: Optional[str] = "active",
                    effect: Optional[str] = None) -> list[OperationInfo]:
    if SessionLocal is None:
        return []
    db = SessionLocal()
    try:
        q = db.query(GatewayOperation)
        if connection:
            q = q.filter(GatewayOperation.connection == connection)
        if status:
            q = q.filter(GatewayOperation.status == status)
        if effect:
            q = q.filter(GatewayOperation.effect == effect)
        return [_info(r) for r in q.order_by(GatewayOperation.ref).all()]
    finally:
        db.close()


def update(ref: str, *, idempotency: Optional[str] = None, probe: Optional[str] = None,
           disabled: Optional[bool] = None) -> OperationInfo:
    """Change what only the gateway owns: the idempotency class, the probe, a disabled switch.
    The SQL itself is edited on the Databases page (or :func:`register_statement`)."""
    op = resolve(ref)
    if op is None or op.source == "builtin":
        raise LookupError(f"No stored operation '{ref}'.")
    if idempotency is not None and idempotency not in IDEMPOTENCY:
        raise ValueError(f"idempotency must be one of {', '.join(IDEMPOTENCY)}.")
    if probe:
        from app.gateway.adapters import sql_guard

        infos = sql_guard.inspect(probe, "postgresql")
        if sql_guard.kind_of(infos) != "read":
            raise ValueError("A probe is one read statement (SELECT) telling whether the write happened.")
    db = SessionLocal()
    try:
        row = scoping.row_beside(db.query(GatewayOperation).filter(GatewayOperation.ref == op.ref).all(),
                                 op.workspace_id)
        if idempotency is not None:
            row.idempotency = idempotency
        if probe is not None:
            row.probe = probe.strip() or None
        if disabled is True:
            row.status = "disabled"
        elif disabled is False and row.status == "disabled":
            row.status = "active"
        db.commit()
    finally:
        db.close()
    return resolve(op.ref)


def register_statement(*, connection: str, name: str, sql: str, input_schema: Optional[dict] = None,
                       output_schema: Optional[dict] = None, param_map: Optional[dict] = None,
                       output_path: str = "", returns: str = "many", max_rows: int = 500,
                       probe: str = "", workflow_name: str = "", step_id: str = "") -> OperationInfo:
    """Register (or replace) a ``user`` statement operation, guarded first.
    A write set — several writes run in one transaction — is given as one SQL
    text with the statements separated by semicolons."""
    from app.gateway import connections
    from app.gateway.adapters import sql_guard

    conn = connections.get(connection)
    if conn is None:
        raise LookupError(f"No connection '{connection}'.")
    engine = str(conn.config.get("engine") or "postgresql")
    from app.config import settings

    infos = sql_guard.inspect(sql, engine, allow_write_set=True,
                              max_statements=int(getattr(settings, "DATA_WRITE_SET_MAX_STATEMENTS", 12)))
    effect = sql_guard.kind_of(infos)
    if effect == "write" and conn.access != "read_write":
        raise ValueError(f"{conn.name} is read-only; this operation would change data.")
    idempotency = "natural" if effect == "read" or all(i.natural for i in infos) else "ledger"
    ref = f"{conn.name}.{name}"
    definition = {"sql": sql.strip(), "param_map": param_map or {}, "output_path": output_path,
                  "returns": returns if returns in ("one", "many") else "many",
                  "max_rows": int(max_rows), "mode": effect}
    db = SessionLocal()
    try:
        row = db.query(GatewayOperation).filter(GatewayOperation.ref == ref).first()
        if row is not None and row.legacy_query_name:
            raise ValueError(f"{ref} mirrors the saved query {row.legacy_query_name}; edit that instead.")
        if row is None:
            row = GatewayOperation(id=uuid.uuid4().hex, ref=ref, connection=conn.name, name=name,
                                   source="user", version=0)
            db.add(row)
        row.effect = effect
        row.input_schema = json.dumps(input_schema or {})
        row.output_schema = json.dumps(output_schema or {})
        row.definition = json.dumps(definition, sort_keys=True)
        row.idempotency = idempotency
        row.probe = probe.strip() or None
        row.version = (row.version or 0) + 1
        row.status = "active"
        row.workflow_name = workflow_name or None
        row.step_id = step_id or None
        db.commit()
    finally:
        db.close()
    return resolve(ref)


def _fingerprint(item: dict) -> str:
    import hashlib

    body = json.dumps({k: item.get(k) for k in ("effect", "input_schema", "output_schema", "definition")},
                      sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()[:24]


def _upsert(db, connection: str, item: dict, source: str) -> str:
    """Create or update one stored operation. Returns created | changed | same."""
    ref = f"{connection}.{item['name']}"
    effect = item.get("effect") if item.get("effect") in EFFECTS else "read"
    idem = item.get("idempotency") if item.get("idempotency") in IDEMPOTENCY else (
        "natural" if effect in ("none", "read") else "ledger")
    fp = _fingerprint({**item, "effect": effect})
    row = db.query(GatewayOperation).filter(GatewayOperation.ref == ref).first()
    if row is not None and row.legacy_query_name:
        raise ValueError(f"{ref} mirrors the saved query {row.legacy_query_name}.")
    if row is None:
        db.add(GatewayOperation(id=uuid.uuid4().hex, ref=ref, connection=connection, name=item["name"],
                                source=source, effect=effect, idempotency=idem,
                                input_schema=json.dumps(item.get("input_schema") or {}),
                                output_schema=json.dumps(item.get("output_schema") or {}),
                                definition=json.dumps(item.get("definition") or {}, sort_keys=True),
                                version=1, status="active", fingerprint=fp,
                                workflow_name=item.get("workflow_name"), step_id=item.get("step_id")))
        return "created"
    changed = row.fingerprint != fp or row.status != "active"
    if row.fingerprint != fp:
        _snapshot(db, row)
        row.effect = effect
        row.input_schema = json.dumps(item.get("input_schema") or {})
        row.output_schema = json.dumps(item.get("output_schema") or {})
        row.definition = json.dumps(item.get("definition") or {}, sort_keys=True)
        row.fingerprint = fp
        row.version = (row.version or 0) + 1
        # An idempotency class set by hand to none/keyed survives rediscovery.
        if row.idempotency not in ("none", "keyed") or effect in ("none", "read"):
            row.idempotency = idem
    row.status = "active"
    row.source = source
    return "changed" if changed else "same"


def register_discovered(connection: str, items: list[dict]) -> dict:
    """Store what discovery found for ``connection``. An operation that was
    discovered before and is gone now becomes ``missing``: steps using it fail
    with ``not_found`` instead of calling an endpoint that no longer exists."""
    counts = {"created": 0, "changed": 0, "same": 0, "missing": 0}
    names = {i["name"] for i in items}
    db = SessionLocal()
    try:
        for item in items:
            counts[_upsert(db, connection, item, "discovered")] += 1
        for row in db.query(GatewayOperation).filter(GatewayOperation.connection == connection,
                                                     GatewayOperation.source == "discovered").all():
            if row.name not in names and row.status == "active":
                row.status = "missing"
                counts["missing"] += 1
        db.commit()
    finally:
        db.close()
    return counts


def register_operation(connection: str, item: dict) -> OperationInfo:
    """Register (or replace) one ``user`` operation given by example: an HTTP
    request (``definition`` as the HTTP adapter reads it), a connector tool, a mail template."""
    if not item.get("name"):
        raise ValueError("An operation needs a name.")
    db = SessionLocal()
    try:
        _upsert(db, connection, item, "user")
        db.commit()
    finally:
        db.close()
    return resolve(f"{connection}.{item['name']}")
