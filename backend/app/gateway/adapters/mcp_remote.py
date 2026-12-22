"""
Remote MCP servers by URL (design §4.6.3): an MCP server's tools as gateway
operations, over the MCP "Streamable HTTP" transport — JSON-RPC 2.0 sent by
POST, answered as JSON or as a server-sent event stream.

Unlike the ``mcp`` adapter (a connector registered with Mistral), the server
is called directly, so every request passes the HTTP adapter's guard: the
egress check, the connection's credential (``auth``: bearer, api_key, basic,
OAuth2 client credentials), no credential carried to another host, size limits.

Connection ``config``: ``{"base_url": "https://mcp.example.com", "path": "/mcp",
"allowed_hosts"?, "private_network"?, "default_headers"?}``.

Each call opens a session (``initialize``, then ``notifications/initialized``),
keeps the ``Mcp-Session-Id`` the server gives, and sends ``tools/list`` or
``tools/call``. Tool annotations give the effect, as for connector tools.
"""

from __future__ import annotations

import json
import time
from typing import Any, ClassVar, Optional

from app.gateway.adapters import egress
from app.gateway.adapters.base import Secret, TestResult
from app.gateway.adapters.http import HttpAdapter, error_for
from app.gateway.envelope import AdapterResult, Cost, Effect

PROTOCOL_VERSION = "2025-06-18"


class McpError(Exception):
    def __init__(self, error_type: str, message: str):
        super().__init__(message)
        self.error_type = error_type
        self.message = message


def read_messages(body: Any) -> list[dict]:
    """The JSON-RPC messages of an answer: a JSON object or list, or an SSE stream."""
    if isinstance(body, dict):
        return [body]
    if isinstance(body, list):
        return [m for m in body if isinstance(m, dict)]
    out = []
    for block in str(body or "").replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip() for line in block.split("\n") if line.startswith("data:"))
        if not data:
            continue
        try:
            msg = json.loads(data)
        except ValueError:
            continue
        if isinstance(msg, dict):
            out.append(msg)
    return out


def operations_from_tools(tools: list[dict]) -> list[dict]:
    out = []
    for tool in tools:
        name = str(tool.get("name") or "")
        if not name:
            continue
        ann = tool.get("annotations") or {}
        if ann.get("readOnlyHint") is True:
            effect, idem = "read", "natural"
        else:
            effect = "write" if ann.get("destructiveHint") else "external"
            idem = "natural" if ann.get("idempotentHint") is True else "ledger"
        schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {"type": "object"}
        out.append({"name": name, "effect": effect, "idempotency": idem, "input_schema": schema,
                    "output_schema": tool.get("outputSchema") if isinstance(tool.get("outputSchema"), dict) else {},
                    "definition": {"tool_name": name, "description": str(tool.get("description") or "")[:500]}})
    return out


def tool_result(result: dict) -> Any:
    """A ``tools/call`` result as data: the structured content, else the text
    (parsed as JSON when it is JSON)."""
    if isinstance(result.get("structuredContent"), (dict, list)):
        return result["structuredContent"]
    texts = [c.get("text") for c in result.get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
    if len(texts) == 1:
        try:
            return json.loads(texts[0])
        except (TypeError, ValueError):
            return texts[0]
    return {"content": result.get("content") or []}


class McpRemoteAdapter(HttpAdapter):
    kind: ClassVar[str] = "mcp_remote"
    supports: ClassVar[frozenset] = frozenset({"discover"})
    config_schema: ClassVar[dict] = {
        "type": "object", "required": ["base_url"],
        "properties": {**HttpAdapter.config_schema["properties"], "path": {"type": "string"}}}

    # ── JSON-RPC over the guarded transport ─────────────────────────────

    def _url(self, conn) -> str:
        cfg = conn.config or {}
        path = str(cfg.get("path") or "")
        return egress.join(str(cfg.get("base_url") or ""), path) if path else str(cfg.get("base_url") or "")

    def _post(self, conn, secret: Secret, message: dict, session: Optional[str], timeout_s: float):
        headers = {str(k): str(v) for k, v in ((conn.config or {}).get("default_headers") or {}).items()}
        headers.update({"Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": PROTOCOL_VERSION})
        if session:
            headers["Mcp-Session-Id"] = session
        query: list = []
        base = dict(headers)
        self._auth(conn, secret, headers, query)
        return self._send(conn, "POST", self._url(conn), headers=headers, query=query, body=message,
                          timeout_s=timeout_s, has_body=True, secret_headers=frozenset(set(headers) - set(base)))

    def _rpc(self, conn, secret: Secret, method: str, params: dict, timeout_s: float) -> dict:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                           "clientInfo": {"name": "workflow-gateway", "version": "1"}}}
        resp = self._post(conn, secret, init, None, timeout_s)
        if not 200 <= resp.status < 300:
            failed = error_for(resp.status, resp.body, resp.headers)
            raise McpError(failed.error_type, failed.message)
        session = resp.headers.get("mcp-session-id")
        self._post(conn, secret, {"jsonrpc": "2.0", "method": "notifications/initialized"}, session, timeout_s)
        resp = self._post(conn, secret, {"jsonrpc": "2.0", "id": 2, "method": method, "params": params},
                          session, timeout_s)
        if not 200 <= resp.status < 300:
            failed = error_for(resp.status, resp.body, resp.headers)
            raise McpError(failed.error_type, failed.message)
        answer = next((m for m in read_messages(resp.body) if m.get("id") == 2), None)
        if answer is None:
            raise McpError("upstream_error", "The MCP server sent no answer to the request.")
        if answer.get("error"):
            err = answer["error"] or {}
            code = int(err.get("code") or 0)
            kind = "validation_error" if code in (-32602, -32600) else \
                "not_found" if code == -32601 else "upstream_error"
            raise McpError(kind, f"The MCP server answered with an error: {str(err.get('message') or err)[:300]}")
        return answer.get("result") or {}

    def _rpc_result(self, fn) -> AdapterResult:
        try:
            return self._guarded(fn)
        except McpError as e:
            return AdapterResult.error(e.error_type, e.message, retryable=e.error_type == "upstream_error")

    # ── The adapter protocol ────────────────────────────────────────────

    def _execute(self, conn, secret, op, args, ctx, key) -> AdapterResult:
        started = time.monotonic()
        tool = str((op.definition or {}).get("tool_name") or op.name)
        timeout_s = max(min(float((conn.config or {}).get("timeout_ms") or 30_000),
                            float(ctx.remaining_ms() or 1)) / 1000, 0.5)
        result = self._rpc(conn, secret, "tools/call", {"name": tool, "arguments": dict(args or {})}, timeout_s)
        if result.get("isError"):
            return AdapterResult.error("upstream_error", f"The tool {tool} failed: "
                                       + json.dumps(tool_result(result), default=str)[:300])
        effects = [Effect(entity=tool, action="send", count=1)] if op.writes else []
        return AdapterResult(ok=True, data=tool_result(result), effects=effects,
                             cost=Cost(calls=1, ms=int((time.monotonic() - started) * 1000)))

    def execute(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str]) -> AdapterResult:
        return self._rpc_result(lambda: self._execute(conn, secret, op, args, ctx, key))

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        return AdapterResult(ok=True, data={"simulated": True, "request": self.canonical_request(op, args)},
                             effects=[Effect(entity=op.name, action="send", count=1)])

    def canonical_request(self, op, args: dict) -> dict:
        return {"tool": str((op.definition or {}).get("tool_name") or op.name), "arguments": args}

    def tools(self, conn, secret: Secret) -> list[dict]:
        tools: list = []
        cursor: Optional[str] = None
        for _ in range(20):
            result = self._rpc(conn, secret, "tools/list", {"cursor": cursor} if cursor else {}, 20.0)
            tools += [t for t in result.get("tools") or [] if isinstance(t, dict)]
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        got: dict = {}

        def fetch():
            got["tools"] = self.tools(conn, secret)
            return AdapterResult(ok=True)

        outcome = self._rpc_result(fetch)
        if not outcome.ok:
            raise ValueError(f"The MCP server's tools could not be read: {outcome.message}")
        return {"title": f"MCP server at {conn.config.get('base_url')}",
                "operations": operations_from_tools(got["tools"])}

    def test(self, conn, secret: Secret) -> TestResult:
        started = time.monotonic()
        got: dict = {}

        def fetch():
            got["tools"] = self.tools(conn, secret)
            return AdapterResult(ok=True)

        outcome = self._rpc_result(fetch)
        ms = int((time.monotonic() - started) * 1000)
        if not outcome.ok:
            return TestResult(False, outcome.message, ms)
        return TestResult(True, f"{len(got['tools'])} tool(s).", ms)


__all__ = ["McpRemoteAdapter", "read_messages", "operations_from_tools", "tool_result"]
