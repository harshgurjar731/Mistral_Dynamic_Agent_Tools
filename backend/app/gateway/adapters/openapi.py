"""
OpenAPI 3.x → gateway operations (design §4.6.2, §6.3 "API discovery").

One operation per path and method:

* ``name``: the ``operationId`` in snake_case, else ``<method>_<path words>``;
* ``input_schema``: path, query and header parameters as top-level properties
  (by name), the JSON request body under ``body``. A parameter whose name is
  ``body`` is refused (it would hide the body);
* ``output_schema``: the first 2xx ``application/json`` response;
* ``effect``: GET/HEAD/OPTIONS read, the other methods write; ``x-effect``
  (read | write | external) overrides — a POST search endpoint is a read;
* ``idempotency``: reads, PUT and DELETE ``natural``; a write that declares an
  ``Idempotency-Key`` header ``keyed``; any other write ``ledger``;
* ``pagination``: from ``x-pagination`` when the document gives it.

Only local ``$ref``s (``#/components/…``) are followed, to a fixed depth; a
cycle becomes an open object. Swagger 2 documents are refused with a message.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Optional

_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
_READ_METHODS = ("get", "head", "options")
MAX_REF_DEPTH = 12
MAX_OPERATIONS = 500


class OpenApiError(ValueError):
    pass


def _snake(text: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(text))
    text = re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").lower()
    return re.sub(r"_+", "_", text) or "operation"


def _derived_name(method: str, path: str) -> str:
    words = [w for w in re.split(r"[/{}]+", path) if w]
    return _snake(f"{method}_{'_'.join(words) or 'root'}")


def _pointer(doc: dict, ref: str) -> Any:
    if not ref.startswith("#/"):
        raise OpenApiError(f"Only local references are followed, not {ref!r}.")
    node: Any = doc
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise OpenApiError(f"Reference {ref!r} points at nothing.")
        node = node[part]
    return node


def resolve(doc: dict, node: Any, depth: int = 0, seen: tuple = ()) -> Any:
    """``node`` with local ``$ref``s replaced by what they point at."""
    if isinstance(node, list):
        return [resolve(doc, n, depth + 1, seen) for n in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        ref = str(node["$ref"])
        if ref in seen or depth > MAX_REF_DEPTH:
            return {"type": "object"}
        return resolve(doc, copy.deepcopy(_pointer(doc, ref)), depth + 1, seen + (ref,))
    return {k: resolve(doc, v, depth + 1, seen) for k, v in node.items()}


def _schema(node: Any) -> dict:
    """An OpenAPI schema as JSON Schema: ``nullable: true`` becomes a null type."""
    if not isinstance(node, dict):
        return {}
    out = {}
    for k, v in node.items():
        if k in ("properties",) and isinstance(v, dict):
            out[k] = {pk: _schema(pv) for pk, pv in v.items()}
        elif k == "items":
            out[k] = _schema(v)
        elif k in ("allOf", "anyOf", "oneOf") and isinstance(v, list):
            out[k] = [_schema(s) for s in v]
        elif k in ("nullable", "readOnly", "writeOnly", "xml", "example", "externalDocs", "discriminator"):
            continue
        else:
            out[k] = v
    if node.get("nullable") and isinstance(out.get("type"), str):
        out["type"] = [out["type"], "null"]
    return out


def _json_content(content: Any) -> Optional[dict]:
    if not isinstance(content, dict):
        return None
    for media, body in content.items():
        if media.split(";")[0].strip() in ("application/json",) or media.endswith("+json"):
            return body if isinstance(body, dict) else {}
    return None


def operations(doc: dict) -> list[dict]:
    """The operations an OpenAPI 3 document describes."""
    if not isinstance(doc, dict):
        raise OpenApiError("The API description is not a JSON object.")
    if "swagger" in doc:
        raise OpenApiError("Swagger 2.0 documents are not read; convert it to OpenAPI 3 first.")
    if not str(doc.get("openapi") or "").startswith("3."):
        raise OpenApiError("Not an OpenAPI 3 document (no 'openapi: 3.x').")
    out: list[dict] = []
    names: set[str] = set()
    for path, item in (doc.get("paths") or {}).items():
        item = resolve(doc, item)
        if not isinstance(item, dict):
            continue
        shared = item.get("parameters") or []
        for method in _METHODS:
            op = item.get(method)
            if not isinstance(op, dict):
                continue
            if len(out) >= MAX_OPERATIONS:
                raise OpenApiError(f"The document describes more than {MAX_OPERATIONS} operations.")
            name = _snake(op.get("operationId")) if op.get("operationId") else _derived_name(method, path)
            base, n = name, 2
            while name in names:
                name, n = f"{base}_{n}", n + 1
            names.add(name)
            out.append(_operation(name, method, path, shared, op))
    return out


def _operation(name: str, method: str, path: str, shared: list, op: dict) -> dict:
    params: dict[tuple, dict] = {}
    for p in [*shared, *(op.get("parameters") or [])]:
        if isinstance(p, dict) and p.get("name") and p.get("in") in ("path", "query", "header"):
            params[(p["in"], p["name"])] = p
    props, required, defs = {}, [], []
    keyed = False
    for (where, pname), p in params.items():
        if where == "header" and pname.lower() == "idempotency-key":
            keyed = True
            continue
        if pname == "body":
            raise OpenApiError(f"{name}: a parameter called 'body' would hide the request body.")
        if pname in props:
            raise OpenApiError(f"{name}: parameter '{pname}' is given in two places.")
        schema = _schema(p.get("schema") or {"type": "string"})
        if p.get("description") and "description" not in schema:
            schema["description"] = p["description"]
        props[pname] = schema
        if p.get("required") or where == "path":
            required.append(pname)
        defs.append({"name": pname, "in": where, **({"style": p["style"]} if p.get("style") else {}),
                     **({"explode": p["explode"]} if "explode" in p else {})})
    body = None
    rb = op.get("requestBody")
    if isinstance(rb, dict):
        content = _json_content(rb.get("content"))
        if content is not None:
            props["body"] = _schema(content.get("schema") or {})
            if rb.get("required"):
                required.append("body")
            body = {"content_type": "application/json", "required": bool(rb.get("required"))}
        elif rb.get("content"):
            body = {"content_type": next(iter(rb["content"])), "required": bool(rb.get("required")),
                    "unsupported": True}
    output_schema, success = {}, []
    for code, resp in (op.get("responses") or {}).items():
        code = str(code)
        if code.startswith("2") or code == "2XX":
            success.append(code)
            content = _json_content((resp or {}).get("content"))
            if content is not None and not output_schema:
                output_schema = _schema(content.get("schema") or {})
    effect = str(op.get("x-effect") or ("read" if method in _READ_METHODS else "write"))
    if effect not in ("read", "write", "external"):
        effect = "read" if method in _READ_METHODS else "write"
    idempotency = ("natural" if effect == "read" or method in ("put", "delete")
                   else "keyed" if keyed else "ledger")
    definition = {"method": method.upper(), "path": path, "params": defs, "body": body,
                  "success_codes": success, "keyed": keyed,
                  "description": str(op.get("summary") or op.get("description") or "")[:500]}
    if isinstance(op.get("x-pagination"), dict):
        definition["pagination"] = op["x-pagination"]
    return {"name": name, "effect": effect, "idempotency": idempotency,
            "input_schema": {"type": "object", "properties": props, "required": required},
            "output_schema": output_schema, "definition": definition}
