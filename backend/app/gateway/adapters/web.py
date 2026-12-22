"""
The web adapter (design §4.6.6): read public web pages and files.

One built-in, ``fetch`` — GET one URL, effect read. Any public host may be
fetched unless the connection lists ``config.allowed_hosts``; a private,
loopback, link-local or metadata address is refused always (no
``private_network`` here: an internal system is an ``http`` connection).
Redirects are followed through the guard, at most three.
"""

from __future__ import annotations

import time
from typing import Any, ClassVar, Optional

from app.gateway.adapters import egress
from app.gateway.adapters.base import Secret, TestResult
from app.gateway.adapters.http import HttpAdapter, error_for
from app.gateway.envelope import AdapterResult, Cost

FETCH_INPUT = {"type": "object", "required": ["url"],
               "properties": {"url": {"type": "string", "description": "An http(s) URL on a public host."}}}


class WebAdapter(HttpAdapter):
    kind: ClassVar[str] = "web"
    public: ClassVar[bool] = True
    supports: ClassVar[frozenset] = frozenset()
    config_schema: ClassVar[dict] = {"type": "object", "properties": {
        "allowed_hosts": {"type": "array"}, "max_response_bytes": {"type": "integer"},
        "timeout_ms": {"type": "integer"}}}

    def builtin_operations(self, conn) -> list:
        from app.gateway.operations import OperationInfo

        return [OperationInfo(ref=f"{conn.name}.fetch", connection=conn.name, name="fetch", source="builtin",
                              effect="read", idempotency="natural", input_schema=FETCH_INPUT,
                              definition={"builtin": "fetch", "description": "GET one public web address."})]

    def execute(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str]) -> AdapterResult:
        if op.name != "fetch":
            return AdapterResult.error("not_found", f"The web adapter has no operation '{op.name}'.")
        cfg = {**(conn.config or {})}
        cfg.pop("private_network", None)
        conn_view = type("C", (), {"config": cfg, "name": conn.name, "auth": {"kind": "none"}})

        def run():
            started = time.monotonic()
            url = str(args.get("url") or "")
            timeout_s = min(float(cfg.get("timeout_ms") or 20_000), float(ctx.remaining_ms() or 1)) / 1000
            resp = self._send(conn_view, "GET", url, headers={"Accept": "text/html,application/json,text/plain,*/*"},
                              query=[], body=None, timeout_s=max(timeout_s, 0.5), has_body=False)
            if not 200 <= resp.status < 300:
                return error_for(resp.status, resp.body, resp.headers)
            data: dict[str, Any] = {"url": url, "status": resp.status,
                                    "content_type": resp.headers.get("content-type", "")}
            data["json" if not isinstance(resp.body, str) else "text"] = resp.body
            return AdapterResult(ok=True, data=data,
                                 cost=Cost(calls=1, bytes=resp.nbytes, ms=int((time.monotonic() - started) * 1000)))

        return self._guarded(run)

    def canonical_request(self, op, args: dict) -> dict:
        return {"method": "GET", "url": str(args.get("url") or "")}

    def test(self, conn, secret: Secret) -> TestResult:
        return TestResult(True, "The web adapter needs no connection test.")

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        return {"operations": []}
