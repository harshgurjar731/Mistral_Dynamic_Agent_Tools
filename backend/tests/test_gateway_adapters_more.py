"""GraphQL, SOAP, remote MCP, queue and LDAP adapters (design §4.6)."""

import json
import threading
import time
import uuid

import pytest

from app import gateway
from app.gateway import client, connections, operations
from app.gateway.adapters import egress
from app.gateway.adapters import ldap as ldap_adapter
from app.gateway.adapters import queue as queue_adapter
from app.gateway.adapters import soap
from app.gateway.context import CallContext, Mode
from tests.test_gateway_http import _free_port, platform  # noqa: F401 — fixture

TOKEN = "t-secret-graph-77"


def _ctx(**over) -> CallContext:
    base = dict(workspace_id=None, workflow="w", run_id=f"run-{uuid.uuid4().hex[:6]}", step_id="s",
                mode=Mode.LIVE, actor="workflow")
    base.update(over)
    return CallContext(**base)


def _serve(app, monkeypatch) -> tuple[int, object]:
    uvicorn = pytest.importorskip("uvicorn")
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    monkeypatch.setattr(egress, "resolver", lambda host, p: ["127.0.0.1"])
    return port, srv


# ── GraphQL ───────────────────────────────────────────────────────────────


def _graphql_app(seen: list):
    from fastapi import FastAPI, Request

    api = FastAPI()
    orders = {"SO-1": {"id": "SO-1", "status": "open", "total": 12.5}}
    schema = {"queryType": {"name": "Query"}, "mutationType": {"name": "Mutation"}, "types": [
        {"kind": "OBJECT", "name": "Query", "fields": [
            {"name": "order", "description": "One order", "args": [
                {"name": "id", "type": {"kind": "NON_NULL", "name": None, "ofType": {"kind": "SCALAR", "name": "ID"}}}],
             "type": {"kind": "OBJECT", "name": "Order", "ofType": None}}]},
        {"kind": "OBJECT", "name": "Mutation", "fields": [
            {"name": "closeOrder", "description": "", "args": [
                {"name": "id", "type": {"kind": "NON_NULL", "name": None, "ofType": {"kind": "SCALAR", "name": "ID"}}}],
             "type": {"kind": "OBJECT", "name": "Order", "ofType": None}}]},
        {"kind": "OBJECT", "name": "Order", "fields": [
            {"name": "id", "args": [], "type": {"kind": "SCALAR", "name": "ID", "ofType": None}},
            {"name": "status", "args": [], "type": {"kind": "ENUM", "name": "Status", "ofType": None}},
            {"name": "total", "args": [], "type": {"kind": "SCALAR", "name": "Float", "ofType": None}}]}]}

    @api.post("/graphql")
    async def graphql(request: Request):
        body = await request.json()
        seen.append({"auth": request.headers.get("authorization"), **body})
        doc = body.get("query") or ""
        if "__schema" in doc:
            return {"data": {"__schema": schema}}
        if "__typename" in doc:
            return {"data": {"__typename": "Query"}}
        oid = (body.get("variables") or {}).get("id")
        if doc.startswith("mutation"):
            orders[oid]["status"] = "closed"
            return {"data": {"closeOrder": orders[oid]}}
        if oid not in orders:
            return {"data": {"order": None}, "errors": [{"message": f"no order {oid}",
                                                         "extensions": {"code": "BAD_USER_INPUT"}}]}
        return {"data": {"order": orders[oid]}}

    return api


def test_graphql_discovery_and_calls(platform, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GRAPH_TOKEN", TOKEN)
    seen: list = []
    port, srv = _serve(_graphql_app(seen), monkeypatch)
    try:
        connections.save(name="orders graph", adapter="graphql", config={
            "base_url": f"http://127.0.0.1:{port}", "private_network": True},
            auth={"kind": "bearer"}, secret_name="GRAPH_TOKEN", access="read_write", environment="sandbox",
            admin=True)
        found = gateway.discover("ORDERS_GRAPH")
        assert set(found["operations"]) == {"ORDERS_GRAPH.order", "ORDERS_GRAPH.closeOrder"}
        order = operations.resolve("ORDERS_GRAPH.order")
        assert order.effect == "read" and order.input_schema["required"] == ["id"]
        assert "order(id: $id) { id status total }" in order.definition["document"]
        assert operations.resolve("ORDERS_GRAPH.closeOrder").effect == "write"

        env = client.invoke_sync("ORDERS_GRAPH.order", {"id": "SO-1"}, _ctx())
        assert env["status"] == "success" and env["data"] == {"id": "SO-1", "status": "open", "total": 12.5}
        assert seen[-1]["auth"] == f"Bearer {TOKEN}" and seen[-1]["variables"] == {"id": "SO-1"}
        bad = client.invoke_sync("ORDERS_GRAPH.order", {"id": "SO-9"}, _ctx())
        assert bad["error_type"] == "validation_error" and "no order SO-9" in bad["message"]
        assert TOKEN not in json.dumps(bad)
    finally:
        srv.should_exit = True


def test_graphql_schema_to_operations_without_a_server():
    from app.gateway.adapters.graphql import operations_from_schema

    schema = {"queryType": {"name": "Q"}, "types": [{"kind": "OBJECT", "name": "Q", "fields": [
        {"name": "ping", "args": [], "type": {"kind": "SCALAR", "name": "String"}}]}]}
    [op] = operations_from_schema(schema)
    assert op["definition"]["document"] == "query ping { ping }" and op["effect"] == "read"


# ── SOAP ──────────────────────────────────────────────────────────────────

WSDL = """<?xml version="1.0"?>
<definitions xmlns="http://schemas.xmlsoap.org/wsdl/" xmlns:soap="http://schemas.xmlsoap.org/wsdl/soap/"
  xmlns:xsd="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:orders">
  <types><xsd:schema>
    <xsd:element name="GetOrder"><xsd:complexType><xsd:sequence>
      <xsd:element name="order_no" type="xsd:string"/><xsd:element name="lines" type="xsd:int"/>
    </xsd:sequence></xsd:complexType></xsd:element>
    <xsd:element name="GetOrderResponse"><xsd:complexType><xsd:sequence>
      <xsd:element name="GetOrderResult" type="xsd:string"/></xsd:sequence></xsd:complexType></xsd:element>
    <xsd:element name="CancelOrder"><xsd:complexType><xsd:sequence>
      <xsd:element name="order_no" type="xsd:string"/></xsd:sequence></xsd:complexType></xsd:element>
  </xsd:schema></types>
  <binding name="B" type="tns:P">
    <operation name="GetOrder"><soap:operation soapAction="urn:orders#GetOrder"/></operation>
    <operation name="CancelOrder"><soap:operation soapAction="urn:orders#CancelOrder"/></operation>
  </binding>
</definitions>"""


def _soap_app(seen: list):
    from fastapi import FastAPI, Request
    from fastapi.responses import Response

    api = FastAPI()

    @api.get("/svc.wsdl")
    def wsdl():
        return Response(WSDL, media_type="text/xml")

    @api.post("/svc")
    async def call(request: Request):
        body = (await request.body()).decode()
        seen.append({"action": request.headers.get("soapaction"), "body": body})
        if "SO-404" in body:
            return Response('<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
                            "<soap:Body><soap:Fault><faultcode>soap:Client</faultcode>"
                            "<faultstring>Unknown order</faultstring></soap:Fault></soap:Body></soap:Envelope>",
                            status_code=500, media_type="text/xml")
        return Response('<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
                        '<soap:Body><GetOrderResponse xmlns="urn:orders"><GetOrderResult>'
                        "<status>open</status><line>1</line><line>2</line></GetOrderResult>"
                        "</GetOrderResponse></soap:Body></soap:Envelope>", media_type="text/xml")

    return api


def test_soap_discovery_and_calls(platform, monkeypatch):  # noqa: F811
    seen: list = []
    port, srv = _serve(_soap_app(seen), monkeypatch)
    try:
        connections.save(name="orders soap", adapter="soap", config={
            "base_url": f"http://127.0.0.1:{port}/svc", "wsdl_url": f"http://127.0.0.1:{port}/svc.wsdl",
            "private_network": True}, access="read_write", environment="sandbox", admin=True)
        found = gateway.discover("ORDERS_SOAP")
        assert set(found["operations"]) == {"ORDERS_SOAP.GetOrder", "ORDERS_SOAP.CancelOrder"}
        get = operations.resolve("ORDERS_SOAP.GetOrder")
        assert get.effect == "read" and get.input_schema["properties"]["lines"] == {"type": "integer"}
        assert get.definition["result"] == "GetOrderResult"
        assert operations.resolve("ORDERS_SOAP.CancelOrder").effect == "write"

        env = client.invoke_sync("ORDERS_SOAP.GetOrder", {"order_no": "SO-1 & <x>", "lines": 2}, _ctx())
        assert env["status"] == "success", env
        assert env["data"] == {"status": "open", "line": ["1", "2"]}
        assert seen[-1]["action"] == '"urn:orders#GetOrder"'
        assert "<order_no>SO-1 &amp; &lt;x&gt;</order_no><lines>2</lines>" in seen[-1]["body"]
        fault = client.invoke_sync("ORDERS_SOAP.GetOrder", {"order_no": "SO-404"}, _ctx())
        assert fault["error_type"] == "validation_error" and "Unknown order" in fault["message"]
    finally:
        srv.should_exit = True


def test_soap_refuses_entities():
    with pytest.raises(soap.XmlRefused):
        soap.parse_xml('<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>')
    with pytest.raises(ValueError):
        soap.envelope("Op", "urn:x", {"bad name": 1})


# ── Remote MCP ────────────────────────────────────────────────────────────


def _mcp_app(seen: list):
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, Response

    api = FastAPI()

    @api.post("/mcp")
    async def mcp(request: Request):
        msg = await request.json()
        seen.append({"method": msg.get("method"), "session": request.headers.get("mcp-session-id"),
                     "auth": request.headers.get("authorization")})
        if msg.get("method") == "initialize":
            return JSONResponse({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18"}},
                                headers={"Mcp-Session-Id": "sess-1"})
        if "id" not in msg:
            return Response(status_code=202)
        if msg["method"] == "tools/list":
            result = {"tools": [
                {"name": "lookup_customer", "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                                                            "required": ["id"]},
                 "annotations": {"readOnlyHint": True}},
                {"name": "send_notice", "inputSchema": {"type": "object"}, "annotations": {}}]}
        else:
            args = msg["params"]["arguments"]
            result = {"content": [{"type": "text", "text": json.dumps({"id": args.get("id"), "tier": "gold"})}]}
        # Answered as a server-sent event stream.
        text = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result})}\n\n"
        return Response(text, media_type="text/event-stream")

    return api


def test_remote_mcp_server_by_url(platform, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MCP_TOKEN", TOKEN)
    seen: list = []
    port, srv = _serve(_mcp_app(seen), monkeypatch)
    try:
        connections.save(name="crm mcp", adapter="mcp_remote", config={
            "base_url": f"http://127.0.0.1:{port}", "path": "/mcp", "private_network": True},
            auth={"kind": "bearer"}, secret_name="MCP_TOKEN", access="read_write", environment="sandbox", admin=True)
        found = gateway.discover("CRM_MCP")
        assert set(found["operations"]) == {"CRM_MCP.lookup_customer", "CRM_MCP.send_notice"}
        assert operations.resolve("CRM_MCP.lookup_customer").effect == "read"
        assert operations.resolve("CRM_MCP.send_notice").effect == "external"
        env = client.invoke_sync("CRM_MCP.lookup_customer", {"id": "C-7"}, _ctx())
        assert env["status"] == "success" and env["data"] == {"id": "C-7", "tier": "gold"}
        calls = [s for s in seen if s["method"] == "tools/call"]
        assert calls[-1]["session"] == "sess-1" and calls[-1]["auth"] == f"Bearer {TOKEN}"
        # A dry run of an external tool sends nothing.
        before = len(seen)
        sim = client.invoke_sync("CRM_MCP.send_notice", {}, _ctx(mode=Mode.SIMULATE))
        assert sim["status"] == "success" and len(seen) == before
    finally:
        srv.should_exit = True


# ── Queue ─────────────────────────────────────────────────────────────────


class _FakeBroker(queue_adapter.Broker):
    queues: dict = {}

    def publish(self, queue, body, message_id):
        self.queues.setdefault(queue, []).append((message_id, body))

    def receive(self, queue, max_messages):
        items = self.queues.get(queue, [])
        out, self.queues[queue] = items[:max_messages], items[max_messages:]
        return [b for _, b in out]

    def ping(self):
        pass


def test_queue_publish_and_receive(platform, monkeypatch):  # noqa: F811
    _FakeBroker.queues = {}
    monkeypatch.setattr(queue_adapter, "clients", lambda conn, secret: _FakeBroker())
    monkeypatch.setenv("BUS_URL", "redis://:pw-secret-1@bus:6379/0")
    connections.save(name="bus", adapter="queue", config={"broker": "redis", "queues": ["orders.confirmed"]},
                     auth={"kind": "secret"}, secret_name="BUS_URL", access="read_write", environment="sandbox")
    run = _ctx()      # a retry of the same step in the same run
    sent = client.invoke_sync("BUS.publish", {"queue": "orders.confirmed", "message": {"order": "SO-1"}},
                              run, idempotency_key="k1")
    assert sent["status"] == "success", sent
    again = client.invoke_sync("BUS.publish", {"queue": "orders.confirmed", "message": {"order": "SO-1"}},
                               run, idempotency_key="k1")
    assert again["status"] == "success" and len(_FakeBroker.queues["orders.confirmed"]) == 1, "sent once"
    other = client.invoke_sync("BUS.publish", {"queue": "payroll", "message": "x"}, _ctx())
    assert other["error_type"] == "validation_error", "the operation's schema lists only the connection's queues"
    got = client.invoke_sync("BUS.receive", {"queue": "orders.confirmed"}, _ctx())
    assert got["data"]["messages"] == [{"order": "SO-1"}]
    sim = client.invoke_sync("BUS.publish", {"queue": "orders.confirmed", "message": "y"}, _ctx(mode=Mode.SIMULATE))
    assert sim["status"] == "success" and _FakeBroker.queues["orders.confirmed"] == []


def test_a_missing_broker_library_is_a_configuration_error():
    from types import SimpleNamespace

    adapter = queue_adapter.QueueAdapter()
    conn = SimpleNamespace(name="bus", config={"broker": "amqp", "queues": ["q"]})

    def missing(conn, secret):
        raise ImportError("pika")

    original = queue_adapter.clients
    queue_adapter.clients = missing
    try:
        op = SimpleNamespace(name="publish")
        result = adapter.execute(conn, None, op, {"queue": "q", "message": "m"}, None, None)
        assert result.error_type == "configuration_error" and "pika" in result.message
    finally:
        queue_adapter.clients = original


# ── LDAP ──────────────────────────────────────────────────────────────────


class _FakeDirectory(ldap_adapter.Directory):
    searches: list = []

    def search(self, base, filter_text, attributes, limit):
        self.searches.append((base, filter_text, tuple(attributes)))
        return [{"dn": "cn=Ann,ou=people,dc=ex,dc=com", "cn": "Ann", "mail": "ann@ex.com"}]

    def close(self):
        pass


def test_ldap_search_escapes_input_and_stays_under_the_base(platform, monkeypatch):  # noqa: F811
    _FakeDirectory.searches = []
    monkeypatch.setattr(ldap_adapter, "clients", lambda conn, secret: _FakeDirectory())
    monkeypatch.setenv("DIR_BIND", "cn=svc,dc=ex,dc=com:pw-secret-2")
    connections.save(name="directory", adapter="ldap", config={
        "server": "ldaps://dc1", "base_dn": "dc=ex,dc=com", "attributes": ["cn", "mail"]},
        auth={"kind": "basic"}, secret_name="DIR_BIND", access="read_only", environment="production")
    env = client.invoke_sync("DIRECTORY.search", {"filter": {"mail": "*)(uid=*"}}, _ctx())
    assert env["status"] == "success", env
    assert _FakeDirectory.searches[-1][1] == "(mail=\\2a\\29\\28uid=\\2a)"
    assert env["data"]["entries"][0]["cn"] == "Ann"
    outside = client.invoke_sync("DIRECTORY.get", {"dn": "cn=root,dc=other,dc=org"}, _ctx())
    assert outside["error_type"] == "not_permitted"
    assert ldap_adapter.build_filter({"objectClass": "person", "ou": ["a", "b"]}) == \
        "(&(objectClass=person)(|(ou=a)(ou=b)))"
