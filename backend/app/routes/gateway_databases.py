"""
SQL connection routes of the gateway — the Databases page, and the build
dialog's "Connect a database" form. Phase 7 moved them here from the legacy
``/databases`` facade: every connection is a gateway connection, and these are
its SQL-specific routes (engine, host, credentials, schema, the SQL console).

    GET    /gateway/databases                       connections, engines, query activities
    POST   /gateway/databases/test                  test an unsaved form (stores nothing)
    POST   /gateway/databases                       connect (tested first; URL → vault)   (admin)
    GET    /gateway/databases/{ref}                 one connection, with its schema snapshot
    PATCH  /gateway/databases/{ref}                 change it (blank password keeps it)    (admin)
    DELETE /gateway/databases/{ref}                 remove it and its vault entry          (admin)
    POST   /gateway/databases/{ref}/test            test again, refresh the schema
    POST   /gateway/databases/{ref}/preview         run one read-only SELECT (≤ 50 rows)
    POST   /gateway/databases/{ref}/sql             run typed SQL: a whole script          (execute)
    POST   /gateway/databases/{ref}/sql/files       run uploaded .sql files, in order      (execute)
    GET    /gateway/databases/queries               saved query activities (``?connection=``)
    PATCH  /gateway/databases/queries/{name}        edit a query activity's SQL           (admin)
    DELETE /gateway/databases/queries/{name}        remove one                            (admin)

"(admin)" routes need ``X-Vault-Token`` when ``VAULT_ADMIN_TOKEN`` is set, as
vault writes do: they write the vault. "(execute)" routes need the
``databases.execute`` permission (app/auth/permissions.py); what they may change
is still bounded by the connection's access (app/db_connections/console.py).
"""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.db_connections import console, engines, queries, scripts, store
from app.vault import guard
from app.vault import store as vault

router = APIRouter(prefix="/gateway/databases", tags=["Gateway: SQL connections"])
_admin = [Depends(guard.require_admin)]


async def _call(fn, *args, **kwargs):
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (store.DatabaseConnectionError, queries.QueryError, engines.EngineError,
            vault.VaultError) as e:
        raise HTTPException(status_code=422, detail=str(e))


class ConnectionForm(BaseModel):
    name: str = ""
    label: str = ""
    description: str = ""
    engine: str = "postgresql"
    host: str = ""
    port: Optional[int] = None
    database: str = ""
    username: str = ""
    password: str = Field(default="", max_length=1024)
    #: Instead of the parts: a whole connection URL.
    url: str = Field(default="", max_length=4096)
    schema_name: str = ""
    ssl_mode: str = ""
    options: dict = Field(default_factory=dict)
    access: str = "read_only"
    allowed_tables: list[str] = Field(default_factory=list)
    #: Save even though the test failed (reachable only from the deployed worker).
    save_untested: bool = False
    origin: str = "settings"
    origin_ref: Optional[str] = None


class ConnectionPatch(BaseModel):
    label: Optional[str] = None
    description: Optional[str] = None
    engine: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = Field(default=None, max_length=1024)
    url: Optional[str] = Field(default=None, max_length=4096)
    schema_name: Optional[str] = None
    ssl_mode: Optional[str] = None
    options: Optional[dict] = None
    access: Optional[str] = None
    allowed_tables: Optional[list[str]] = None


class Preview(BaseModel):
    sql: str = Field(..., min_length=1, max_length=20000)
    params: dict = Field(default_factory=dict)


class SqlRun(BaseModel):
    sql: str = Field(..., min_length=1, max_length=console.MAX_SQL_CHARS)
    #: Run everything, then roll it all back.
    dry_run: bool = False
    #: Needed when the script drops or empties tables.
    confirm_destructive: bool = False
    #: One transaction (undone at the first error). Off: each statement is kept as it runs.
    atomic: bool = True
    max_rows: int = Field(default=scripts.DEFAULT_RESULT_ROWS, ge=1, le=scripts.HARD_RESULT_ROWS)


class QueryPatch(BaseModel):
    sql: Optional[str] = Field(default=None, max_length=20000)
    description: Optional[str] = None
    max_rows: Optional[int] = None


@router.get("")
async def overview():
    connections = await _call(store.list_connections)
    return {"connections": connections, "engines": engines.engines_catalogue(),
            "ssl_modes": list(engines.SSL_MODES), "vault_enabled": vault.enabled(),
            "admin_token_required": guard.required()}


@router.post("/test")
async def test_form(body: ConnectionForm):
    return await _call(store.test_form, body.model_dump())


@router.post("", status_code=201, dependencies=_admin)
async def create(body: ConnectionForm):
    data = body.model_dump()
    origin, ref = data.pop("origin"), data.pop("origin_ref")
    return await _call(store.create, data, origin=origin, origin_ref=ref)


@router.get("/queries")
async def list_queries(connection: Optional[str] = Query(default=None)):
    return {"queries": await _call(queries.list_queries, connection)}


@router.patch("/queries/{name}", dependencies=_admin)
async def update_query(name: str, body: QueryPatch):
    return await _call(queries.update, name, **body.model_dump())


@router.delete("/queries/{name}", dependencies=_admin)
async def delete_query(name: str):
    if not await _call(queries.delete, name):
        raise HTTPException(status_code=404, detail=f"No query activity '{name}'.")
    return {"deleted": name}


@router.get("/{ref}")
async def get_connection(ref: str):
    info = await _call(store.get, ref, with_schema=True)
    info["queries"] = await _call(queries.list_queries, info["name"])
    return info


@router.patch("/{ref}", dependencies=_admin)
async def update(ref: str, body: ConnectionPatch):
    return await _call(store.update, ref, body.model_dump(exclude_unset=True))


@router.delete("/{ref}", dependencies=_admin)
async def delete(ref: str, keep_secret: bool = False):
    return await _call(store.delete, ref, keep_secret=keep_secret)


@router.post("/{ref}/test")
async def test_saved(ref: str):
    return await _call(store.test_saved, ref)


def _preview(ref: str, sql: str, params: dict) -> dict:
    info = store.get(ref)
    url = store.url_for(info["name"], consumer="settings:database-preview", actor="user")
    if not url:
        raise store.DatabaseConnectionError(f"{info['secret_name']} is not in the vault.")
    # Always read-only, whatever the connection's access: a preview never changes data.
    return engines.run(url, sql, params, allow_write=False, max_rows=50)


@router.post("/{ref}/preview")
async def preview(ref: str, body: Preview):
    return await _call(_preview, ref, body.sql, body.params)


@router.post("/{ref}/sql")
async def run_sql(ref: str, body: SqlRun):
    return await _call(console.run, ref, [("console", body.sql)], dry_run=body.dry_run,
                       confirm_destructive=body.confirm_destructive, atomic=body.atomic,
                       max_rows=body.max_rows)


@router.post("/{ref}/sql/files")
async def run_sql_files(ref: str, files: list[UploadFile] = File(...),
                        dry_run: bool = Form(False), confirm_destructive: bool = Form(False),
                        atomic: bool = Form(True),
                        max_rows: int = Form(scripts.DEFAULT_RESULT_ROWS)):
    """Uploaded files run in the order sent, as one run (one transaction by default)."""
    sources: list[tuple[str, str]] = []
    size = 0
    for f in files:
        data = await f.read()
        size += len(data)
        if size > console.MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=(
                f"The files come to more than {console.MAX_UPLOAD_BYTES // (1024 * 1024)} MB; "
                "upload them in several runs."))
        try:
            sources.append((f.filename or "upload.sql", console.decode_upload(f.filename or "", data)))
        except store.DatabaseConnectionError as e:
            raise HTTPException(status_code=422, detail=str(e))
    if not sources:
        raise HTTPException(status_code=422, detail="Choose at least one .sql file.")
    max_rows = max(1, min(int(max_rows), scripts.HARD_RESULT_ROWS))
    return await _call(console.run, ref, sources, dry_run=dry_run,
                       confirm_destructive=confirm_destructive, atomic=atomic, max_rows=max_rows)
