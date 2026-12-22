"""
Contract v3 on the backend side (design §5, §10).

With ``CODE_CONTRACT = "v3"`` generated code is ``run(inputs, ports)``: it never
holds a credential and reaches systems only through the gateway.

* :func:`ports_for` — the operations a code step may call: for a step that
  works on a linked database (a data step that fell back to code, or one the
  planner kept as code), the connection's ``query`` and, when it is
  read-write and the step writes, ``execute``;
* :func:`apply` — turns an authored requirement into v3: contract, ports,
  kind ``ported``/``pure``, no secrets or fixtures, and each example tagged
  with where its output came from — a fixed example from the approved runs is
  ``approved`` (held as an expected value), the author's own ``model`` (only
  its shape is checked: I4);
* :func:`test_gateway` — a run token for the build's tests on a masked copy of
  each connection (``copy`` mode), or a dry run (``simulate``, writes rolled
  back) when a copy cannot be made; :func:`release` drops the copies.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

#: Test tokens live as long as a build can (generation, repairs, reference check).
TEST_TOKEN_SECONDS = 3600


def enabled() -> bool:
    from app.config import settings

    return str(getattr(settings, "CODE_CONTRACT", "v3") or "v3").lower() == "v3"


def ports_for(connection: Optional[str], *, writes: bool = False) -> list[dict]:
    if not connection:
        return []
    from app.gateway import connections

    conn = connections.get(connection)
    if conn is None:
        return []
    ports = [{"ref": f"{conn.name}.query", "effect": "read", "port": "db",
              "description": f"Run one SELECT on {conn.name} ({conn.label or conn.name}); "
                             "args {sql, params, max_rows}; returns {rows, columns, truncated}."}]
    if writes and conn.access == "read_write":
        ports.append({"ref": f"{conn.name}.execute", "effect": "write", "port": "db",
                      "description": f"Run one INSERT/UPDATE/DELETE on {conn.name}; args {{sql, params}}; "
                                     "pass item_key when writing several items."})
    try:
        from app.systems import catalog

        described = catalog.describe_for_prompt(conn.name, budget_chars=3000)
        if described:
            ports[0]["description"] += "\nTables:\n" + described
    except Exception:  # noqa: BLE001 — the description is a help, not a requirement
        pass
    return ports


def _key(example: dict) -> str:
    return json.dumps(example.get("input"), sort_keys=True, default=str)


def apply(req, need) -> None:
    """Make ``req`` (a CodeRequirement just authored for ``need``) a v3 requirement."""
    if not enabled():
        return
    req.contract = "v3"
    req.ports = [dict(p) for p in getattr(need, "ports", None) or []]
    req.kind = "ported" if req.ports else "pure"
    req.secrets = []
    req.http_fixtures = []
    if req.ports:
        req.api_details = "Systems are reached only through ports: " + ", ".join(p["ref"] for p in req.ports)
    fixed = {_key(e) for e in getattr(need, "examples", None) or [] if isinstance(e, dict)}
    for example in req.examples or []:
        if isinstance(example, dict) and not example.get("provenance"):
            example["provenance"] = "approved" if _key(example) in fixed else "model"
    if any(p.get("effect") == "write" for p in req.ports):
        req.side_effects = "writes through ports (tested on a copy)"


def test_gateway(req) -> tuple[dict, Optional[str]]:
    """``({"url", "token", "mode", "as_of"}, copy_set)`` for testing ``req``; ``({}, None)`` without ports."""
    if req.contract != "v3" or not req.ports:
        return {}, None
    from app import runner_client
    from app.auth.context import current_workspace_id
    from app.gateway.context import CallContext, Mode

    connections = sorted({p["ref"].split(".", 1)[0] for p in req.ports})
    copy_set = None
    mode = Mode.SIMULATE
    try:
        from app.systems import copies

        made = copies.provision(connections)
        if made["copies"] and all(c["status"] == "ready" for c in made["copies"]):
            copy_set, mode = made["copy_set"], Mode.COPY
        else:
            copies.drop(made["copy_set"])
            logger.info("No copy for %s (%s): testing in simulate mode", req.name,
                        "; ".join(str(c.get("error")) for c in made["copies"] if c.get("error")))
    except Exception as e:  # noqa: BLE001 — a dry run still tests the code
        logger.info("Copies unavailable for %s: %s", req.name, e)
    as_of = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    ctx = CallContext(workspace_id=current_workspace_id(), workflow=None, run_id=f"synth-{uuid.uuid4().hex[:12]}",
                      step_id=req.name or "code", mode=mode, actor="verification", copy_id=copy_set)
    grant = {p["ref"]: p.get("effect") or "read" for p in req.ports}
    gateway = runner_client.step_gateway(ctx, grant, ttl_seconds=TEST_TOKEN_SECONDS, as_of=as_of)
    return {**gateway, "mode": mode.value, "as_of": as_of}, copy_set


def release(copy_set: Optional[str]) -> None:
    if not copy_set:
        return
    try:
        from app.systems import copies

        copies.drop(copy_set)
    except Exception as e:  # noqa: BLE001 — expired copies are purged at start-up
        logger.info("Copy set %s not dropped: %s", copy_set, e)
