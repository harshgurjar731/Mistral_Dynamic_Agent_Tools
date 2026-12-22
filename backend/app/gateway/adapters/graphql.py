"""
The GraphQL adapter (design §4.6.2): a GraphQL API's queries and mutations as
gateway operations, sent over the HTTP adapter's guarded transport (egress
checks, credentials, redirects, size limits).

Connection ``config``: the HTTP adapter's (``base_url``, ``allowed_hosts``,
``private_network``, ``default_headers``…) plus ``path`` (default
``/graphql``).

An operation's ``definition``::

    {"document": "query get_order($id: ID!) { order(id: $id) { id status } }",
     "operation_name": "get_order", "root": "order", "kind": "query" | "mutation"}

The call's arguments are the document's variables. The answer is
``data[root]`` (or ``data`` without a root). A GraphQL ``errors`` list is an
error envelope even when the HTTP status is 200.

Discovery (:meth:`discover`) reads the schema by introspection and makes one
operation per ``Query`` field (read) and ``Mutation`` field (write, ledger),
selecting the return type's scalar fields.
"""

from __future__ import annotations

import time
from typing import ClassVar, Optional

from app.gateway.adapters.base import Secret
from app.gateway.adapters.http import HttpAdapter, error_for
from app.gateway.envelope import AdapterResult, Cost, Effect

INTROSPECTION = """query introspect {
  __schema {
    queryType { name } mutationType { name }
    types { kind name fields { name description
      args { name type { kind name ofType { kind name ofType { kind name ofType { kind name } } } } }
      type { kind name ofType { kind name ofType { kind name ofType { kind name } } } } } }
  }
}"""

_SCALARS = {"Int": "integer", "Float": "number", "Boolean": "boolean", "String": "string", "ID": "string"}


def _unwrap(t: dict) -> tuple[str, str, bool, bool]:
    """(kind, name, required, is_list) of a GraphQL type reference."""
    required = is_list = False
    while t and t.get("kind") in ("NON_NULL", "LIST"):
        if t["kind"] == "NON_NULL" and not is_list:
            required = True
        if t["kind"] == "LIST":
            is_list = True
        t = t.get("ofType") or {}
    return str(t.get("kind") or ""), str(t.get("name") or ""), required, is_list


def _type_text(t: dict) -> str:
    if not t:
        return "String"
    if t.get("kind") == "NON_NULL":
        return _type_text(t.get("ofType") or {}) + "!"
    if t.get("kind") == "LIST":
        return "[" + _type_text(t.get("ofType") or {}) + "]"
    return str(t.get("name") or "String")


def _json_type(t: dict, types: dict) -> dict:
    kind, name, _, is_list = _unwrap(t)
    if kind == "ENUM":
        base: dict = {"type": "string"}
    elif kind == "SCALAR":
        base = {"type": _SCALARS.get(name, "string")}
    else:
        base = {"type": "object"}
    return {"type": "array", "items": base} if is_list else base


def operations_from_schema(schema: dict, *, max_fields: int = 30) -> list[dict]:
    """Operations for the ``Query`` and ``Mutation`` fields of an introspected schema."""
    types = {t.get("name"): t for t in schema.get("types") or [] if isinstance(t, dict)}
    out = []
    for kind, root_name in (("query", (schema.get("queryType") or {}).get("name")),
                            ("mutation", (schema.get("mutationType") or {}).get("name"))):
        root = types.get(root_name) if root_name else None
        for f in (root or {}).get("fields") or []:
            name = str(f.get("name") or "")
            if not name or name.startswith("__"):
                continue
            args = f.get("args") or []
            props, required = {}, []
            for a in args:
                props[a["name"]] = _json_type(a.get("type") or {}, types)
                if (a.get("type") or {}).get("kind") == "NON_NULL":
                    required.append(a["name"])
            rkind, rname, _, _ = _unwrap(f.get("type") or {})
            selection = ""
            if rkind in ("OBJECT", "INTERFACE"):
                scalars = [x["name"] for x in (types.get(rname) or {}).get("fields") or []
                           if _unwrap(x.get("type") or {})[0] in ("SCALAR", "ENUM") and not x.get("args")]
                selection = " { " + " ".join(scalars[:max_fields] or ["__typename"]) + " }"
            variables = ", ".join(f"${a['name']}: {_type_text(a.get('type') or {})}" for a in args)
            call_args = ", ".join(f"{a['name']}: ${a['name']}" for a in args)
            document = (f"{kind} {name}{'(' + variables + ')' if variables else ''} "
                        f"{{ {name}{'(' + call_args + ')' if call_args else ''}{selection} }}")
            out.append({"name": name, "effect": "read" if kind == "query" else "write",
                        "idempotency": "natural" if kind == "query" else "ledger",
                        "input_schema": {"type": "object", "properties": props, "required": required},
                        "output_schema": {},
                        "definition": {"document": document, "operation_name": name, "root": name,
                                       "kind": kind, "description": str(f.get("description") or "")[:500]}})
    return out


class GraphqlAdapter(HttpAdapter):
    kind: ClassVar[str] = "graphql"
    supports: ClassVar[frozenset] = frozenset({"discover"})
    config_schema: ClassVar[dict] = {
        "type": "object", "required": ["base_url"],
        "properties": {**HttpAdapter.config_schema["properties"], "path": {"type": "string"}}}

    def _path(self, conn) -> str:
        return str((conn.config or {}).get("path") or "/graphql")

    def build(self, conn, op, args: dict) -> dict:
        d = op.definition or {}
        headers = {str(k): str(v) for k, v in ((conn.config or {}).get("default_headers") or {}).items()}
        body = {"query": str(d.get("document") or ""), "variables": dict(args or {})}
        if d.get("operation_name"):
            body["operationName"] = str(d["operation_name"])
        return {"method": "POST", "path": self._path(conn), "query": [], "headers": headers,
                "body": body, "has_body": True}

    def _execute(self, conn, secret, op, args, ctx, key) -> AdapterResult:
        started = time.monotonic()
        resp, _ = self._call(conn, secret, op, args, ctx, key)
        if not 200 <= resp.status < 300 and not (isinstance(resp.body, dict) and resp.body.get("errors")):
            return error_for(resp.status, resp.body, resp.headers)
        body = resp.body if isinstance(resp.body, dict) else {}
        errors = body.get("errors") or []
        if errors:
            text = "; ".join(str((e or {}).get("message") or e)[:200] for e in errors[:3])
            codes = {str(((e or {}).get("extensions") or {}).get("code") or "") for e in errors}
            if codes & {"UNAUTHENTICATED", "FORBIDDEN"}:
                return AdapterResult.error("auth_error", f"The API refused the call: {text}")
            if codes & {"GRAPHQL_VALIDATION_FAILED", "BAD_USER_INPUT", "GRAPHQL_PARSE_FAILED"}:
                return AdapterResult.error("validation_error", f"The API rejected the request: {text}")
            return AdapterResult.error("upstream_error", f"The API answered with errors: {text}",
                                       retryable=not body.get("data"))
        data = body.get("data")
        root = (op.definition or {}).get("root")
        if root and isinstance(data, dict):
            data = data.get(root)
        effects = [Effect(entity=str((op.definition or {}).get("root") or op.name), action="update", count=1)] \
            if op.writes else []
        return AdapterResult(ok=True, data=data, effects=effects,
                             cost=Cost(calls=1, bytes=resp.nbytes, ms=int((time.monotonic() - started) * 1000)))

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        return AdapterResult(ok=True, data={"simulated": True, "request": self.canonical_request(op, args)},
                             effects=[Effect(entity=str((op.definition or {}).get("root") or op.name),
                                             action="update", count=1)])

    def canonical_request(self, op, args: dict) -> dict:
        d = op.definition or {}
        return {"document": " ".join(str(d.get("document") or "").split()), "variables": args}

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        class _Op:
            name, writes, output_schema = "introspect", False, {}
            definition = {"document": INTROSPECTION, "operation_name": "introspect"}

        class _Ctx:
            @staticmethod
            def remaining_ms() -> int:
                return 30_000

        result = self._guarded(lambda: self._execute(conn, secret, _Op, {}, _Ctx, None))
        if not result.ok:
            raise RuntimeError(result.message or result.error_type)
        schema = (result.data or {}).get("__schema") if isinstance(result.data, dict) else None
        if not isinstance(schema, dict):
            raise RuntimeError("The API answered the introspection query without a schema.")
        return {"title": f"GraphQL API at {conn.config.get('base_url')}",
                "operations": operations_from_schema(schema)}

    def _test(self, conn, secret, op, ctx) -> AdapterResult:
        class _Op:
            name, writes, output_schema = "typename", False, {}
            definition = {"document": "query ping { __typename }", "operation_name": "ping"}

        return self._execute(conn, secret, _Op, {}, ctx, None)


__all__ = ["GraphqlAdapter", "operations_from_schema", "INTROSPECTION"]
