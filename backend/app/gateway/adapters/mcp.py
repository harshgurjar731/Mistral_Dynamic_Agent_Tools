"""
The MCP adapter (design §4.6.3): a Mistral connector's tools as gateway
operations, for callers the gateway serves itself — agents, the console,
generated code through ports, api steps. A connector step compiled for
Mistral calls the connector through the SDK instead, observed
(:mod:`app.gateway.observe`).

Connection ``config``: ``{"connector_id", "connector_name", "credentials_name"?}``.
The connector's own credentials live with Mistral, so ``auth`` is ``none``.

Operations come from :func:`discover` (the connector's tool list), one per
tool, ``<CONNECTION>.<tool name>``. The tool's MCP annotations give the
effect: ``readOnlyHint`` read; ``destructiveHint`` write; otherwise
``external`` — something happens outside, and a dry run does not call it.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, ClassVar, Optional

from app.gateway.adapters.base import Secret, TestResult
from app.gateway.envelope import AdapterResult, Cost, Effect


def _effect(annotations: dict) -> tuple[str, str]:
    if annotations.get("readOnlyHint") is True:
        return "read", "natural"
    if annotations.get("idempotentHint") is True:
        return ("write" if annotations.get("destructiveHint") else "external"), "natural"
    return ("write" if annotations.get("destructiveHint") else "external"), "ledger"


def operations_from_tools(tools: list[dict]) -> list[dict]:
    out = []
    for tool in tools:
        name = str(tool.get("name") or "")
        if not name:
            continue
        effect, idempotency = _effect(tool.get("annotations") or {})
        out.append({"name": name, "effect": effect, "idempotency": idempotency,
                    "input_schema": {"type": "object", "properties": tool.get("parameters") or {},
                                     "required": tool.get("required") or []},
                    "output_schema": {},
                    "definition": {"tool_name": name, "description": str(tool.get("description") or "")[:500]}})
    return out


def _run(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    raise RuntimeError("The MCP adapter runs in the gateway's worker thread, not on an event loop.")


class McpAdapter:
    kind: ClassVar[str] = "mcp"
    supports: ClassVar[frozenset] = frozenset({"discover"})
    config_schema: ClassVar[dict] = {"type": "object", "required": ["connector_id"],
                                     "properties": {"connector_id": {"type": "string"},
                                                    "connector_name": {"type": "string"},
                                                    "credentials_name": {"type": "string"}}}

    def _connector(self, conn) -> str:
        return str((conn.config or {}).get("connector_id") or (conn.config or {}).get("connector_name") or "")

    def execute(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str]) -> AdapterResult:
        from app.services import connector_service

        started = time.monotonic()
        tool = str((op.definition or {}).get("tool_name") or op.name)
        try:
            raw = _run(connector_service.call_connector_tool(
                self._connector(conn), tool, args, credentials_name=(conn.config or {}).get("credentials_name")))
        except connector_service.MistralAPIError as e:
            status = int(getattr(e, "status_code", 0) or 0)
            if status in (401, 403):
                return AdapterResult.error("auth_error", f"The connector refused the call: {e.message}")
            if status == 404:
                return AdapterResult.error("not_found", f"The connector has no tool '{tool}'.")
            if status == 429:
                return AdapterResult.error("rate_limited", "The connector is rate limiting calls.")
            return AdapterResult.error("upstream_error", f"The connector call failed: {e.message}", retryable=True)
        data = connector_service.flatten_tool_result(raw)
        effects = [Effect(entity=tool, action="send", count=1)] if op.writes else []
        return AdapterResult(ok=True, data=data, effects=effects,
                             cost=Cost(calls=1, ms=int((time.monotonic() - started) * 1000)))

    def execute_many(self, conn, secret, items: list, ctx, transaction: bool) -> list:
        if transaction:
            return [AdapterResult.error("not_permitted", "Connector calls cannot run in one transaction.")
                    for _ in items]
        return [self.execute(conn, secret, op, args, ctx, None) for op, args in items]

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        return AdapterResult(ok=True, data={"simulated": True, "request": self.canonical_request(op, args)},
                             effects=[Effect(entity=op.name, action="send", count=1)])

    def probe(self, conn, secret, op, args, ctx) -> Optional[bool]:
        return None

    def check_output(self, op, data: Any) -> list[str]:
        return []

    def canonical_request(self, op, args: dict) -> dict:
        return {"tool": str((op.definition or {}).get("tool_name") or op.name), "arguments": args}

    def secret_values(self, secret: Secret) -> dict[str, str]:
        return {}

    def test(self, conn, secret: Secret) -> TestResult:
        from app.services import connector_service

        started = time.monotonic()
        try:
            tools = _run(connector_service.list_connector_tools(self._connector(conn)))
        except Exception as e:  # noqa: BLE001
            return TestResult(False, f"The connector could not be reached: {type(e).__name__}.")
        ms = int((time.monotonic() - started) * 1000)
        if not tools:
            return TestResult(False, "The connector lists no tools (is it connected?).", ms)
        return TestResult(True, f"{len(tools)} tool(s).", ms)

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        from app.services import connector_service

        tools = _run(connector_service.list_connector_tools(self._connector(conn)))
        return {"operations": operations_from_tools(tools)}

    def builtin_operations(self, conn) -> list:
        return []
