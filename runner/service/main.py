"""
The runner service (design §5.3.1).

    POST /v1/execute   run one step once (run time)
    POST /v1/test      run a candidate module on a list of cases (synthesis)
    GET  /v1/health    the isolation level and whether it can run here

Callers (the backend, the Tool Service) send ``Authorization: Bearer
<RUNNER_TOKEN>``; without ``RUNNER_TOKEN`` set the service refuses to start
unless ``RUNNER_ALLOW_NO_TOKEN`` is on (development).

Run with ``uvicorn service.main:app --host 0.0.0.0 --port 9100`` from ``runner/``.
The isolation level and limits come from the environment (``execution.Options``).
"""

from __future__ import annotations

import asyncio
import hmac
import os
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from service import execution

app = FastAPI(title="Step runner", docs_url=None, redoc_url=None, openapi_url=None)

#: Invocations running at once; more wait (RUNNER_MAX_CONTAINERS, design §5.8).
_slots = asyncio.Semaphore(int(os.environ.get("RUNNER_MAX_CONTAINERS") or 32))
_QUEUE_SECONDS = float(os.environ.get("RUNNER_QUEUE_SECONDS") or 10)


class Gateway(BaseModel):
    url: str
    token: str


class ExecuteRequest(BaseModel):
    source: str
    contract: Optional[str] = None
    inputs: dict = Field(default_factory=dict)
    gateway: Optional[Gateway] = None
    grant: dict = Field(default_factory=dict)
    mode: str = "live"
    as_of: Optional[str] = None
    seed: Optional[str] = None
    deadline_ms: int = 0
    limits: dict = Field(default_factory=dict)
    trace_id: Optional[str] = None


class Case(BaseModel):
    id: str
    inputs: dict = Field(default_factory=dict)
    repeat: bool = False


class TestRequest(ExecuteRequest):
    __test__ = False
    cases: list[Case] = Field(default_factory=list)


def _authorised(request: Request) -> bool:
    token = os.environ.get("RUNNER_TOKEN") or ""
    if not token:
        return os.environ.get("RUNNER_ALLOW_NO_TOKEN", "").lower() in ("1", "true", "yes")
    header = request.headers.get("authorization") or ""
    scheme, _, given = header.partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(given.strip(), token)


def _options(limits: dict) -> execution.Options:
    options = execution.Options.from_env()
    # A step may ask for less than the service's limits, never more.
    if limits.get("timeout_seconds"):
        options.timeout_seconds = min(options.timeout_seconds, float(limits["timeout_seconds"]))
    if limits.get("memory_mb"):
        options.memory_mb = min(options.memory_mb, int(limits["memory_mb"]))
    return options


async def _run(fn, payload: dict, options: execution.Options) -> Any:
    try:
        await asyncio.wait_for(_slots.acquire(), timeout=_QUEUE_SECONDS)
    except asyncio.TimeoutError:
        return JSONResponse(status_code=429, content={
            "status": "error", "error_type": "rate_limited", "retryable": True,
            "message": "The runner is at capacity; try again shortly."})
    try:
        return await asyncio.to_thread(fn, payload, options)
    finally:
        _slots.release()


@app.post("/v1/execute")
async def execute(request: Request, body: ExecuteRequest) -> Any:
    if not _authorised(request):
        return JSONResponse(status_code=401, content={"detail": "Runner token required."})
    payload = body.model_dump()
    return await _run(execution.execute_one, payload, _options(body.limits))


@app.post("/v1/test")
async def test(request: Request, body: TestRequest) -> Any:
    if not _authorised(request):
        return JSONResponse(status_code=401, content={"detail": "Runner token required."})
    payload = body.model_dump()
    return await _run(execution.run_request, payload, _options(body.limits))


@app.get("/v1/health")
async def health() -> dict:
    options = execution.Options.from_env()
    ok, why = execution.available(options)
    return {"status": "ok" if ok else "unavailable", "isolation": options.isolation, "reason": why,
            "isolations": list(execution.ISOLATIONS), "allow_process": options.allow_process}
