"""
API connections and operations in a deployment package (design §12.7).

SQL connections travel in ``seed/databases.json`` (app/db_connections/portable.py).
This file carries the rest: the connections the gateway owns (http, graphql,
soap, mcp, mcp_remote, queue, ldap, files, mail, web) that the workflow's api
and action steps, and its v3 code's ports, call, with those operations. Never a
secret: each connection names its vault entry (``secret_name``), and the
package's ``.env`` supplies the value under that name (``VAULT_ENV_FALLBACK``).

An operation keeps its version on import, so a step pinned to ``op_version``
finds the same version in the package as on the platform.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Iterable

logger = logging.getLogger(__name__)

#: Connection fields that travel. ``id`` and ``workspace_id`` are the platform's own.
_CONN_FIELDS = ("name", "adapter", "label", "description", "config", "secret_name", "auth", "access",
                "environment", "policy")
_OP_FIELDS = ("name", "source", "effect", "input_schema", "output_schema", "definition", "idempotency",
              "probe", "compensation", "version", "workflow_name", "step_id")


def refs_in_definition(definition: dict) -> set[str]:
    """Operation refs a workflow definition's api and action steps call."""
    out = set()
    for step in definition.get("steps") or []:
        ref = (step.get("config") or {}).get("operation")
        if isinstance(ref, str) and "." in ref:
            out.add(ref)
    return out


def export(refs: Iterable[str]) -> dict:
    """``{"connections": [...], "operations": [...]}`` for the gateway-owned
    connections behind ``refs``. SQL operations are left to databases.json.
    Raises LookupError naming what no longer exists."""
    from app.gateway import connections, operations

    conns: dict[str, dict] = {}
    ops: list[dict] = []
    missing = []
    for ref in sorted(set(refs)):
        op = operations.resolve(ref)
        if op is None:
            missing.append(f"operation {ref}")
            continue
        conn = connections.get(op.connection)
        if conn is None:
            missing.append(f"connection {op.connection}")
            continue
        if conn.adapter not in connections.OWN_ADAPTERS:
            continue  # a SQL connection: databases.json carries it
        info = conn.to_dict()
        conns[conn.name] = {k: info.get(k) for k in _CONN_FIELDS}
        if op.source != "builtin":
            ops.append({"connection": op.connection, **{k: getattr(op, k) for k in _OP_FIELDS}})
    if missing:
        raise LookupError("The workflow uses " + ", ".join(missing) + ", which no longer exist(s).")
    return {"connections": [conns[n] for n in sorted(conns)], "operations": ops}


def secret_names(seed: dict) -> list[str]:
    """Vault entries the seed's connections read (each needs a value in the package's .env)."""
    return sorted({c["secret_name"] for c in seed.get("connections") or [] if c.get("secret_name")})


def import_seed(data: dict) -> list[str]:
    """Load a package's gateway seed (idempotent, by name). One line per connection."""
    from app.gateway import connections, operations
    from app.gateway.models import GatewayOperation
    from app.gateway.operations import _fingerprint

    lines = []
    for c in data.get("connections") or []:
        connections.save(name=c["name"], adapter=c["adapter"], config=c.get("config") or {},
                         auth=c.get("auth") or None, secret_name=c.get("secret_name") or "",
                         access=c.get("access") or "read_only", environment=c.get("environment"),
                         label=c.get("label") or "", description=c.get("description") or "",
                         policy=c.get("policy") or None, admin=True)
        lines.append(f"connection {c['name']} ({c['adapter']})")
    db = operations.SessionLocal()   # the gateway's own session (a test patches it)
    try:
        for o in data.get("operations") or []:
            ref = f"{o['connection']}.{o['name']}"
            row = db.query(GatewayOperation).filter(GatewayOperation.ref == ref).first()
            if row is None:
                row = GatewayOperation(id=uuid.uuid4().hex, ref=ref, connection=o["connection"], name=o["name"])
                db.add(row)
            row.source = o.get("source") or "discovered"
            row.effect = o.get("effect") or "read"
            row.idempotency = o.get("idempotency") or "ledger"
            row.input_schema = json.dumps(o.get("input_schema") or {})
            row.output_schema = json.dumps(o.get("output_schema") or {})
            row.definition = json.dumps(o.get("definition") or {}, sort_keys=True)
            row.probe = o.get("probe") or None
            row.compensation = o.get("compensation") or None
            row.version = int(o.get("version") or 1)
            row.status = "active"
            row.workflow_name, row.step_id = o.get("workflow_name") or None, o.get("step_id") or None
            row.fingerprint = _fingerprint({k: o.get(k) for k in ("name", "effect", "input_schema",
                                                                 "output_schema", "definition")})
        db.commit()
    finally:
        db.close()
    lines.append(f"{len(data.get('operations') or [])} operation(s)")
    return lines


__all__ = ["refs_in_definition", "export", "secret_names", "import_seed"]
