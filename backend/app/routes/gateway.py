"""
Connection gateway routes (design §16, phase 1).

    GET    /gateway/connections                    connections, mirrored from the Databases page
    GET    /gateway/connections/{name}             one connection
    PATCH  /gateway/connections/{name}             environment, policy, disabled          (admin)
    POST   /gateway/connections/{name}/test        test with the credential the gateway uses
    GET    /gateway/operations                     operations (``?connection=&effect=&status=``)
    PATCH  /gateway/operations/{ref}               idempotency class, probe, disabled     (admin)
    POST   /gateway/operations/{ref}/try           call it in simulate mode (writes rolled back)
    POST   /gateway/connections                    add an API, connector, folder or mailbox  (admin)
    DELETE /gateway/connections/{name}             remove one added here                     (admin)
    POST   /gateway/connections/{name}/discover    read its operations (OpenAPI, tool list)  (admin)
    POST   /gateway/operations                     register one operation by example         (admin)
    GET    /gateway/operations/{ref}/inferred_schema   output schema from its recordings
    GET    /gateway/recordings                     recorded calls (``?recording_set=&op_ref=``)
    DELETE /gateway/recordings/{recording_set}     drop a set (``?op_ref=``)                 (admin)
    GET    /gateway/calls                          audit records (``?run_id=&step_id=&op_ref=``)
    GET    /gateway/idempotency/{key}              one ledger entry
    DELETE /gateway/idempotency/{key}              clear an interrupted write's entry     (admin)
    GET    /gateway/workflows/{name}/migration     what moving its steps to the gateway would change
    POST   /gateway/workflows/{name}/migration     move them, saving a new version         (admin)

Engine, host, access and credentials of a SQL connection are edited through
/gateway/databases (app/routes/gateway_databases.py, the Databases page).
"""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.vault import guard

router = APIRouter(prefix="/gateway", tags=["Gateway"])
_admin = [Depends(guard.require_admin)]


async def _call(fn, *args, **kwargs):
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/connections")
async def list_connections():
    from app import gateway
    from app.gateway import connections

    items = await _call(connections.list_connections)
    return {"enabled": gateway.enabled(), "connections": [c.to_dict() for c in items]}


@router.get("/connections/{name}")
async def get_connection(name: str):
    from app.gateway import connections

    conn = await _call(connections.get, name)
    if conn is None:
        raise HTTPException(status_code=404, detail=f"No connection '{name}'.")
    return conn.to_dict()


class ConnectionPatch(BaseModel):
    environment: Optional[str] = None
    policy: Optional[dict] = None
    disabled: Optional[bool] = None


@router.patch("/connections/{name}", dependencies=_admin)
async def patch_connection(name: str, body: ConnectionPatch):
    from app.gateway import connections

    conn = await _call(connections.update, name, environment=body.environment, policy=body.policy,
                       disabled=body.disabled)
    return conn.to_dict()


@router.post("/connections/{name}/test")
async def test_connection(name: str):
    from app import gateway

    return await _call(gateway.test_connection, name)


@router.get("/operations")
async def list_operations(connection: Optional[str] = None, effect: Optional[str] = None,
                          status: Optional[str] = "active"):
    from app import gateway

    return {"operations": await _call(gateway.list_operations, connection, effect=effect, status=status or None)}


class OperationPatch(BaseModel):
    idempotency: Optional[str] = None
    probe: Optional[str] = None
    disabled: Optional[bool] = None


@router.patch("/operations/{ref}", dependencies=_admin)
async def patch_operation(ref: str, body: OperationPatch):
    from app.gateway import operations
    from app.gateway.adapters.sql_guard import GuardError

    try:
        op = await _call(operations.update, ref, idempotency=body.idempotency, probe=body.probe,
                         disabled=body.disabled)
    except GuardError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return op.to_dict()


class TryBody(BaseModel):
    args: dict = Field(default_factory=dict)


@router.post("/operations/{ref}/try")
async def try_operation(ref: str, body: TryBody):
    """Call an operation in simulate mode: reads run, writes are rolled back."""
    from dataclasses import replace

    from app import gateway
    from app.auth.context import current_actor

    ctx = replace(gateway.current(actor=f"user:{current_actor('user')}"), mode=gateway.Mode.SIMULATE,
                  run_id=None, step_id=None, workflow=None)
    return await gateway.invoke(ref, body.args, ctx)


@router.get("/calls")
async def list_calls(run_id: Optional[str] = None, step_id: Optional[str] = None,
                     op_ref: Optional[str] = None, limit: int = Query(200, ge=1, le=1000)):
    from app.gateway import audit

    return {"calls": await _call(audit.list_calls, run_id=run_id, step_id=step_id, op_ref=op_ref,
                                 limit=limit)}


@router.get("/idempotency/{key}")
async def get_ledger_entry(key: str):
    from app.gateway import idempotency

    entry = await _call(idempotency.get, key)
    if entry is None:
        raise HTTPException(status_code=404, detail="No ledger entry with this key.")
    return entry


@router.delete("/idempotency/{key}", dependencies=_admin)
async def clear_ledger_entry(key: str):
    from app.gateway import idempotency

    if not await _call(idempotency.forget, key):
        raise HTTPException(status_code=404, detail="No ledger entry with this key.")
    return {"cleared": key}


class ConnectionBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    adapter: str
    config: dict = Field(default_factory=dict)
    auth: dict = Field(default_factory=lambda: {"kind": "none"})
    secret_name: str = ""
    access: str = "read_only"
    environment: Optional[str] = None
    label: str = ""
    description: str = ""
    policy: dict = Field(default_factory=dict)


@router.post("/connections", dependencies=_admin)
async def save_connection(body: ConnectionBody):
    from app.gateway import connections

    # Only administrators reach this route, so private_network and a files root are theirs to set.
    conn = await _call(connections.save, admin=True, **body.model_dump())
    return conn.to_dict()


@router.delete("/connections/{name}", dependencies=_admin)
async def delete_connection(name: str):
    from app.gateway import connections

    await _call(connections.delete, name)
    return {"deleted": name}


@router.post("/connections/{name}/discover", dependencies=_admin)
async def discover_connection(name: str):
    from app import gateway
    from app.gateway.adapters.openapi import OpenApiError

    try:
        return await _call(gateway.discover, name)
    except OpenApiError as e:
        raise HTTPException(status_code=422, detail=str(e))


class OperationBody(BaseModel):
    connection: str
    name: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_\-]+$")
    effect: str = "read"
    idempotency: Optional[str] = None
    input_schema: dict = Field(default_factory=dict)
    output_schema: dict = Field(default_factory=dict)
    definition: dict = Field(default_factory=dict)


@router.post("/operations", dependencies=_admin)
async def register_operation(body: OperationBody):
    from app.gateway import connections, operations

    conn = await _call(connections.get, body.connection)
    if conn is None:
        raise HTTPException(status_code=404, detail=f"No connection '{body.connection}'.")
    if conn.adapter == "sql":
        raise HTTPException(status_code=422, detail="Database operations are saved queries or registered statements.")
    item = body.model_dump(exclude={"connection"}, exclude_none=True)
    op = await _call(operations.register_operation, conn.name, item)
    return op.to_dict()


@router.get("/operations/{ref}/inferred_schema")
async def inferred_schema(ref: str, recording_set: Optional[str] = None):
    from app.gateway import recordings

    return {"ref": ref, "schema": await _call(recordings.infer_output_schema, ref, recording_set)}


@router.get("/recordings")
async def list_recordings(recording_set: Optional[str] = None, op_ref: Optional[str] = None):
    from app.gateway import recordings

    return {"recordings": await _call(recordings.list_recordings, recording_set, op_ref)}


@router.delete("/recordings/{recording_set}", dependencies=_admin)
async def delete_recordings(recording_set: str, op_ref: Optional[str] = None):
    from app.gateway import recordings

    return {"deleted": await _call(recordings.delete, recording_set, op_ref)}


# ── Moving connector steps onto gateway operations ─────────────────────────


@router.get("/workflows/{name}/migration")
async def migration_plan(name: str):
    """Connector steps that would become api or action steps, those that cannot
    and why, and legacy HTTP activities with the operations that could replace them."""
    from app.gateway import migrate_steps
    from app.services.workflow_engine import engine

    current = await asyncio.to_thread(engine.get_workflow, name)
    if current is None:
        raise HTTPException(status_code=404, detail=f"No workflow {name}.")
    result = await _call(migrate_steps.plan, current.model_dump(mode="json"))
    result.pop("definition", None)
    return result


@router.post("/workflows/{name}/migration", dependencies=_admin)
async def migrate_workflow(name: str, create_connections: bool = True):
    from app.gateway import migrate_steps

    return await _call(migrate_steps.apply, name, create_connections=create_connections)
