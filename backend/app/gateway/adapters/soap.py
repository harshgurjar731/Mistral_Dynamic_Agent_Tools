"""
The SOAP adapter (design §4.6.2): a SOAP 1.1 service's operations as gateway
operations, sent over the HTTP adapter's guarded transport.

Connection ``config``: the HTTP adapter's (``base_url`` is the endpoint)
plus ``wsdl_url`` (or an inline ``wsdl`` string) for discovery and
``namespace`` (the operations' target namespace).

An operation's ``definition``::

    {"operation": "GetOrder", "soap_action": "urn:orders#GetOrder",
     "namespace": "urn:orders", "params": ["order_no"], "result": "GetOrderResult"}

The call's arguments become the operation element's children, in ``params``
order (nested objects and lists become nested elements). The answer is the
body's first element turned into a dict (attributes under ``@``, repeated
elements as lists), or its ``result`` child when one is named. A SOAP Fault is
an error envelope.

XML from the service is parsed with entity and DTD declarations refused, so a
response cannot expand entities or read local files.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from typing import Any, ClassVar, Optional
from xml.sax.saxutils import escape

from app.gateway.adapters.base import Secret
from app.gateway.adapters.http import HttpAdapter, error_for
from app.gateway.envelope import AdapterResult, Cost, Effect

SOAP_ENV = "http://schemas.xmlsoap.org/soap/envelope/"
_WSDL = "http://schemas.xmlsoap.org/wsdl/"
_WSDL_SOAP = "http://schemas.xmlsoap.org/wsdl/soap/"
_XSD = "http://www.w3.org/2001/XMLSchema"
_READ_WORDS = re.compile(r"^(get|find|list|search|query|read|lookup|check|fetch|retrieve|count)", re.I)
_NAME = re.compile(r"^[A-Za-z_][\w.-]*$")


class XmlRefused(ValueError):
    pass


def parse_xml(text: str) -> ET.Element:
    """Parse ``text``, refusing DTDs and entity declarations (no XXE, no billion laughs)."""
    if re.search(r"<!(DOCTYPE|ENTITY)", text or "", re.I):
        raise XmlRefused("The service's XML declares a DTD or entities, which is refused.")
    return ET.fromstring(text)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def element_to_value(el: ET.Element) -> Any:
    """An element as JSON: text for a leaf, a dict for children (repeats as lists)."""
    children = list(el)
    attrs = {f"@{_local(k)}": v for k, v in el.attrib.items() if not k.startswith("{http://www.w3.org/2001/XMLSchema-instance}")}
    if not children:
        text = (el.text or "").strip()
        nil = el.attrib.get("{http://www.w3.org/2001/XMLSchema-instance}nil") in ("true", "1")
        value: Any = None if nil else text
        return {**attrs, "#text": value} if attrs else value
    out: dict = dict(attrs)
    for child in children:
        key = _local(child.tag)
        value = element_to_value(child)
        if key in out:
            out[key] = out[key] if isinstance(out[key], list) else [out[key]]
            out[key].append(value)
        else:
            out[key] = value
    return out


def _render(name: str, value: Any) -> str:
    if not _NAME.match(name):
        raise ValueError(f"'{name}' cannot be an XML element name.")
    if value is None:
        return f'<{name} xsi:nil="true"/>'
    if isinstance(value, dict):
        return f"<{name}>" + "".join(_render(k, v) for k, v in value.items()) + f"</{name}>"
    if isinstance(value, list):
        return "".join(_render(name, v) for v in value)
    if isinstance(value, bool):
        value = "true" if value else "false"
    return f"<{name}>{escape(str(value))}</{name}>"


def envelope(operation: str, namespace: str, args: dict, params: Optional[list] = None) -> str:
    order = [p for p in (params or []) if p in args] + [k for k in args if k not in (params or [])]
    body = "".join(_render(k, args[k]) for k in order)
    return (f'<?xml version="1.0" encoding="utf-8"?>'
            f'<soap:Envelope xmlns:soap="{SOAP_ENV}" '
            f'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<soap:Body><{operation} xmlns="{escape(namespace)}">{body}</{operation}></soap:Body>'
            f'</soap:Envelope>')


def operations_from_wsdl(text: str) -> list[dict]:
    """One operation per SOAP binding operation, with its parameters from the
    document/literal wrapper element when the WSDL's schema declares it."""
    root = parse_xml(text)
    namespace = root.attrib.get("targetNamespace", "")
    # Wrapper elements: name → [child names].
    wrappers: dict[str, list[tuple[str, str]]] = {}
    for el in root.iter(f"{{{_XSD}}}element"):
        name = el.attrib.get("name")
        if not name:
            continue
        seq = el.find(f"{{{_XSD}}}complexType/{{{_XSD}}}sequence")
        if seq is not None:
            wrappers[name] = [(c.attrib.get("name", ""), c.attrib.get("type", "")) for c in seq
                              if c.attrib.get("name")]
    types = {"int": "integer", "integer": "integer", "long": "integer", "short": "integer",
             "decimal": "number", "double": "number", "float": "number", "boolean": "boolean"}
    out = []
    for binding in root.iter(f"{{{_WSDL}}}binding"):
        for op in binding.findall(f"{{{_WSDL}}}operation"):
            name = op.attrib.get("name") or ""
            if not name or any(o["name"] == name for o in out):
                continue
            soap_op = op.find(f"{{{_WSDL_SOAP}}}operation")
            action = soap_op.attrib.get("soapAction", "") if soap_op is not None else ""
            params = wrappers.get(name, [])
            props = {p: {"type": types.get(t.split(":")[-1], "string")} for p, t in params}
            read = bool(_READ_WORDS.match(name))
            answer = [c for c, _ in wrappers.get(f"{name}Response", [])]
            result = f"{name}Result"
            out.append({"name": name, "effect": "read" if read else "write",
                        "idempotency": "natural" if read else "ledger",
                        "input_schema": {"type": "object", "properties": props, "required": []},
                        "output_schema": {},
                        "definition": {"operation": name, "soap_action": action, "namespace": namespace,
                                       "params": [p for p, _ in params],
                                       "result": result if result in answer else ""}})
    return out


class SoapAdapter(HttpAdapter):
    kind: ClassVar[str] = "soap"
    supports: ClassVar[frozenset] = frozenset({"discover"})
    config_schema: ClassVar[dict] = {
        "type": "object", "required": ["base_url"],
        "properties": {**HttpAdapter.config_schema["properties"], "wsdl_url": {"type": "string"},
                       "wsdl": {"type": "string"}, "namespace": {"type": "string"}}}

    def build(self, conn, op, args: dict) -> dict:
        d = op.definition or {}
        cfg = conn.config or {}
        operation = str(d.get("operation") or op.name)
        if not _NAME.match(operation):
            raise ValueError(f"'{operation}' cannot be a SOAP operation name.")
        namespace = str(d.get("namespace") or cfg.get("namespace") or "")
        headers = {str(k): str(v) for k, v in (cfg.get("default_headers") or {}).items()}
        headers["Content-Type"] = "text/xml; charset=utf-8"
        headers["SOAPAction"] = f'"{d.get("soap_action") or ""}"'
        return {"method": "POST", "path": str(d.get("path") or ""), "query": [], "headers": headers,
                "body": envelope(operation, namespace, dict(args or {}), d.get("params")), "has_body": True}

    def _call(self, conn, secret, op, args, ctx, key, extra_query=None, url=None):
        """To the endpoint itself (``base_url``), or ``base_url`` + the operation's ``path``."""
        if url is None:
            from app.gateway.adapters import egress

            base = str((conn.config or {}).get("base_url") or "")
            path = str((op.definition or {}).get("path") or "")
            url = egress.join(base, path) if path else base
        return super()._call(conn, secret, op, args, ctx, key, extra_query, url=url)

    def _execute(self, conn, secret, op, args, ctx, key) -> AdapterResult:
        started = time.monotonic()
        try:
            resp, _ = self._call(conn, secret, op, args, ctx, key)
        except ValueError as e:
            return AdapterResult.error("validation_error", str(e))
        text = resp.body if isinstance(resp.body, str) else ""
        try:
            root = parse_xml(text) if text.strip().startswith("<") else None
        except (XmlRefused, ET.ParseError) as e:
            return AdapterResult.error("upstream_error", f"The service's answer is not usable XML: {e}")
        body = root.find(f"{{{SOAP_ENV}}}Body") if root is not None else None
        fault = body.find(f"{{{SOAP_ENV}}}Fault") if body is not None else None
        if fault is not None:
            code = (fault.findtext("faultcode") or "").lower()
            message = (fault.findtext("faultstring") or "SOAP fault")[:300]
            if "client" in code:
                return AdapterResult.error("validation_error", f"The service rejected the request: {message}")
            return AdapterResult.error("upstream_error", f"The service failed: {message}", retryable=True)
        if not 200 <= resp.status < 300:
            return error_for(resp.status, resp.body, resp.headers)
        if body is None or not list(body):
            return AdapterResult.error("upstream_error", "The service answered without a SOAP body.")
        value = element_to_value(list(body)[0])
        result = (op.definition or {}).get("result")
        if result and isinstance(value, dict) and result in value:
            value = value[result]
        effects = [Effect(entity=str((op.definition or {}).get("operation") or op.name), action="send", count=1)] \
            if op.writes else []
        return AdapterResult(ok=True, data=value, effects=effects,
                             cost=Cost(calls=1, bytes=resp.nbytes, ms=int((time.monotonic() - started) * 1000)))

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        return AdapterResult(ok=True, data={"simulated": True, "request": self.canonical_request(op, args)},
                             effects=[Effect(entity=str((op.definition or {}).get("operation") or op.name),
                                             action="send", count=1)])

    def canonical_request(self, op, args: dict) -> dict:
        d = op.definition or {}
        return {"operation": d.get("operation") or op.name, "soap_action": d.get("soap_action") or "",
                "args": args}

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        cfg = conn.config or {}
        text = cfg.get("wsdl")
        if not isinstance(text, str) or not text.strip():
            location = str(cfg.get("wsdl_url") or "")
            if not location:
                raise ValueError(f"Connection {conn.name} has no wsdl_url or inline wsdl.")
            from app.gateway.adapters import egress

            url = location if "://" in location else egress.join(str(cfg.get("base_url") or ""), location)

            class _Op:
                name, writes, output_schema = "wsdl", False, {}
                definition = {"method": "GET", "path": "/"}

            class _Ctx:
                @staticmethod
                def remaining_ms() -> int:
                    return 20_000

            got: dict = {}

            def fetch():
                # A plain GET: this adapter's own requests are SOAP envelopes.
                resp, _ = HttpAdapter()._call(conn, secret, _Op, {}, _Ctx, None, url=url)
                if resp.status != 200:
                    return error_for(resp.status, resp.body, resp.headers)
                got["text"] = resp.body if isinstance(resp.body, str) else ""
                return AdapterResult(ok=True)

            outcome = self._guarded(fetch)
            if not outcome.ok:
                raise ValueError(f"The WSDL could not be read: {outcome.message}")
            text = got["text"]
        return {"title": f"SOAP service at {cfg.get('base_url')}", "operations": operations_from_wsdl(text)}

    def _test(self, conn, secret, op, ctx) -> AdapterResult:
        cfg = conn.config or {}
        if cfg.get("wsdl_url") or cfg.get("wsdl"):
            try:
                ops = self.discover(conn, secret)["operations"]
            except Exception as e:  # noqa: BLE001
                return AdapterResult.error("upstream_error", str(e)[:300])
            return AdapterResult(ok=True) if ops else AdapterResult.error("not_found", "The WSDL lists no operations.")
        return AdapterResult(ok=True)


__all__ = ["SoapAdapter", "operations_from_wsdl", "envelope", "parse_xml", "element_to_value"]
