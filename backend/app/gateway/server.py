"""
The gateway's HTTP endpoint for code in the runner (design §4.7.1).

    POST /v1/invoke        one call
    POST /v1/invoke_many   several calls in order
    GET  /v1/health        readiness, for the runner

Every request carries ``Authorization: Bearer <run token>`` (``tokens.py``).
The call context — workspace, workflow, run, step, mode, copy, grant — comes
from the token's claims only; the body names the operation, its arguments, an
``item_key`` for a write repeated per item, and may shorten the deadline. A
client-supplied ``idempotency_key`` counts only for the ``planner`` and
``verification`` actors (the client enforces that).

Two ways to serve it:

* mounted on the backend at ``/gateway`` (``GATEWAY_SERVER_MOUNT``, on by
  default) — the runner is given ``<backend>/gateway`` as its gateway URL. The
  path is outside ``/api``, so the session middleware does not apply; the run
  token is the only credential.
* standalone, on the runner network only: ``uvicorn app.gateway.server:app
  --host 0.0.0.0 --port 8100`` (``GATEWAY_RUNNER_BIND``). This is the hosted
  layout: the runner network reaches nothing else.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.gateway import tokens
from app.gateway.envelope import error

logger = logging.getLogger(__name__)

router = APIRouter()

#: Calls one ``invoke_many`` request may carry.
MAX_BATCH = 50


class InvokeRequest(BaseModel):
    call_id: Optional[str] = None
    ref: str
    args: dict = Field(default_factory=dict)
    idempotency_key: Optional[str] = None
    item_key: Optional[str] = None
    deadline_ms: Optional[int] = None


class InvokeManyRequest(BaseModel):
    calls: list[InvokeRequest]
    transaction: bool = False


def _claims(request: Request) -> tuple[Optional[dict], Optional[JSONResponse]]:
    header = request.headers.get("authorization") or ""
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None, JSONResponse(status_code=401, content=error(
            "auth_error", "The gateway needs a run token (Authorization: Bearer …)."))
    try:
        return tokens.verify(token.strip()), None
    except tokens.TokenError as e:
        return None, JSONResponse(status_code=401, content=error("auth_error", str(e)))


async def _one(claims: dict, body: InvokeRequest) -> dict:
    from app.auth.context import use_workspace
    from app.gateway import client

    try:
        ctx, grant = tokens.context_from_claims(claims, deadline_ms=body.deadline_ms)
    except tokens.TokenError as e:
        return error("auth_error", str(e))
    with use_workspace(ctx.workspace_id):
        return await client.invoke(body.ref, body.args, ctx, idempotency_key=body.idempotency_key,
                                   item_key=body.item_key, grant=grant)


@router.post("/v1/invoke")
async def invoke(request: Request, body: InvokeRequest) -> Any:
    claims, refusal = _claims(request)
    if refusal is not None:
        return refusal
    return await _one(claims, body)


@router.post("/v1/invoke_many")
async def invoke_many(request: Request, body: InvokeManyRequest) -> Any:
    claims, refusal = _claims(request)
    if refusal is not None:
        return refusal
    if len(body.calls) > MAX_BATCH:
        return JSONResponse(status_code=400, content=error(
            "limit_exceeded", f"At most {MAX_BATCH} calls per request; this one has {len(body.calls)}."))
    if body.transaction:
        # A transaction across operations needs one database session held over
        # several calls; until then, a step that must write several tables
        # atomically uses one write-set operation (design §9.2.4).
        return JSONResponse(status_code=400, content=error(
            "validation_error", "transaction: true is not supported yet — use one write-set operation "
                                "for writes that must succeed or fail together."))
    out = []
    for call in body.calls:
        out.append(await _one(claims, call))
    return {"envelopes": out}


@router.get("/v1/health")
async def health() -> dict:
    from app import gateway

    return {"status": "ok", "gateway_enabled": gateway.enabled()}


def create_app() -> FastAPI:
    """The standalone server: only these three endpoints."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # pragma: no cover — process start-up
        from app.db_setup import prepare_database

        prepare_database()
        yield

    standalone = FastAPI(title="Connection gateway", docs_url=None, redoc_url=None, openapi_url=None,
                         lifespan=lifespan)
    standalone.include_router(router)
    return standalone


def __getattr__(name: str):
    # ``uvicorn app.gateway.server:app`` builds the standalone app on demand,
    # so importing the router (the backend mounts it) does not create one.
    if name == "app":
        return create_app()
    raise AttributeError(name)
