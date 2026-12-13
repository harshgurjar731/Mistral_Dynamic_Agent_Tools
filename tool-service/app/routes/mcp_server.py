"""
5.8 — the Tool Service as an MCP server, so Mistral can run its tools itself.

Registered in a Mistral workspace as a custom connector (the backend does that:
``app/services/tool_service_connector.py``), it lets a served agent call these
tools server-side, through ``tools=[{"type": "connector", ...}]``, instead of
handing every call back to the backend's function-call loop. That loop stays
the fallback: agents that run locally, and tools this server does not list,
keep working exactly as before.

Protocol: MCP over streamable HTTP, answered as plain JSON (no SSE stream is
needed for request / response tools): ``initialize``, ``ping``, ``tools/list``,
``tools/call`` and the ``notifications/*`` a client sends.

Off unless ``MCP_SERVER_TOKEN`` is set; every request must then carry
``Authorization: Bearer <token>``. Listed: the active, approved agent tools
(``purpose == "tool"``) that need no secrets — a connector call carries no
vault, and activities are workflow steps, not agent tools.
"""

from __future__ import annotations

import hmac
import json
import logging
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(tags=["MCP server"])

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "tool-service", "version": "1.0.0"}


def _token() -> str:
    return str(getattr(settings, "MCP_SERVER_TOKEN", "") or "")


def _authorised(request: Request) -> bool:
    token = _token()
    header = request.headers.get("authorization", "")
    given = header[7:] if header.lower().startswith("bearer ") else ""
    return bool(token) and hmac.compare_digest(given.encode(), token.encode())


def _session():
    from app.database import SessionLocal

    return SessionLocal()


def listed_tools(db) -> list[dict]:
    """MCP tool descriptors for what this server will run."""
    from app.models import ToolRecord
    from app.synthesis import registry

    rows = (db.query(ToolRecord)
            .filter(ToolRecord.purpose == "tool", ToolRecord.status == "approved")
            .order_by(ToolRecord.name, ToolRecord.version_no.desc()).all())
    out: dict[str, dict] = {}
    for row in rows:
        if row.name in out:
            continue
        record = registry.resolve(db, row.name)
        if record is None or record.status != "approved":
            continue
        try:
            if registry.spec_of(record).secrets:
                continue  # needs credentials the connector cannot pass
        except Exception:  # noqa: BLE001 — an unreadable spec is not listed
            continue
        try:
            function = json.loads(record.schema_json).get("function", {})
        except ValueError:
            function = {}
        out[row.name] = {
            "name": row.name,
            "description": function.get("description") or row.name,
            "inputSchema": registry.input_schema_of(record) or {"type": "object", "properties": {}},
        }
    return list(out.values())


def _result(rpc_id: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def _error(rpc_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


def call_tool(db, name: str, arguments: dict) -> dict:
    """``tools/call``: run the tool; a failure is a tool result with isError."""
    from app.services.execution_service import _is_failure, execute_tool

    if name not in {t["name"] for t in listed_tools(db)}:
        return {"content": [{"type": "text", "text": f"Tool '{name}' is not available here."}],
                "isError": True}
    outcome = execute_tool(db, name, arguments or {})
    if "error" in outcome:
        return {"content": [{"type": "text", "text": str(outcome["error"])}], "isError": True}
    result = outcome.get("result")
    text = result if isinstance(result, str) else json.dumps(result, default=str)
    body: dict = {"content": [{"type": "text", "text": text}], "isError": _is_failure(result)}
    if isinstance(result, dict):
        body["structuredContent"] = result
    return body


def handle(message: dict, db) -> Optional[dict]:
    """One JSON-RPC message; None for a notification."""
    rpc_id = message.get("id")
    method = message.get("method") or ""
    params = message.get("params") or {}
    if rpc_id is None or method.startswith("notifications/"):
        return None
    if method == "initialize":
        return _result(rpc_id, {"protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                                "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": SERVER_INFO})
    if method == "ping":
        return _result(rpc_id, {})
    if method == "tools/list":
        return _result(rpc_id, {"tools": listed_tools(db)})
    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            return _result(rpc_id, call_tool(db, name, arguments))
        except Exception as e:  # noqa: BLE001 — reported to the caller, not raised
            logger.exception("MCP tools/call %s failed", name)
            return _result(rpc_id, {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}],
                                    "isError": True})
    return _error(rpc_id, -32601, f"Method not found: {method}")


@router.post("/mcp-server")
async def mcp_server(request: Request):
    if not _token():
        return JSONResponse({"detail": "MCP server is off (MCP_SERVER_TOKEN is not set)"}, 404)
    if not _authorised(request):
        return JSONResponse({"detail": "Unauthorized"}, 401,
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = await request.json()
    except ValueError:
        return JSONResponse(_error(None, -32700, "Parse error"), 400)

    import asyncio

    def run() -> Any:
        db = _session()
        try:
            if isinstance(payload, list):
                answers = [a for a in (handle(m, db) for m in payload if isinstance(m, dict)) if a]
                return answers or None
            return handle(payload, db) if isinstance(payload, dict) else _error(None, -32600,
                                                                                  "Invalid request")
        finally:
            db.close()

    answer = await asyncio.to_thread(run)
    if answer is None:
        return Response(status_code=202)
    return JSONResponse(answer)


@router.get("/mcp-server")
async def mcp_server_stream():
    """No server-initiated stream: request / response only."""
    return Response(status_code=405, headers={"Allow": "POST"})
