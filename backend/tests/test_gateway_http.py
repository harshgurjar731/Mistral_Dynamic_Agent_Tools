"""
Phase 4 (docs/GROUNDED_WORKFLOW_PLATFORM_DESIGN.md §4.6, §4.8, §9.3–9.4, §19):
HTTP, web, MCP, files and mail adapters; the egress guard; recordings;
observe mode for connector calls; api and action steps.

A local FastAPI app stands in for a business system's API: it serves its own
OpenAPI document, so discovery reads a real one.
"""


import asyncio
import importlib.util
import json
import socket
import sys
import threading
import time
import types
import uuid
from typing import Optional

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import gateway
from app.gateway import audit, client, connections, credentials, idempotency, limits, operations, recordings
from app.gateway.adapters import egress
from app.gateway.context import CallContext, Mode

API_KEY = "k-secret-pets-0042"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def platform(monkeypatch, tmp_path):
    import app.db_connections.models  # noqa: F401
    import app.gateway.models  # noqa: F401
    from app.config import settings
    from app.database import Base
    from app.db_connections import queries, store

    engine = create_engine(f"sqlite:///{tmp_path / 'platform.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    for module in (store, queries, connections, operations, idempotency, audit, recordings):
        monkeypatch.setattr(module, "SessionLocal", maker)
    monkeypatch.setattr(settings, "GATEWAY_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "VAULT_ENV_FALLBACK", True, raising=False)
    monkeypatch.setenv("PETS_API_KEY", API_KEY)
    credentials.clear()
    limits.reset()
    yield maker
    credentials.clear()
    limits.reset()


def _calls(maker, **filters) -> list:
    from app.gateway.models import GatewayCall

    db = maker()
    try:
        q = db.query(GatewayCall)
        for k, v in filters.items():
            q = q.filter(getattr(GatewayCall, k) == v)
        return q.all()
    finally:
        db.close()


# ── The sandbox API ───────────────────────────────────────────────────────


def _sandbox(port_holder: dict):
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse, RedirectResponse
    from pydantic import BaseModel

    api = FastAPI(title="Pet sandbox")
    hits = {"n": 0, "orders": []}
    pets = {1: {"id": 1, "name": "Rex", "status": "available"},
            2: {"id": 2, "name": "Tibbles", "status": "sold"},
            3: {"id": 3, "name": "Nemo", "status": "available"}}

    class Pet(BaseModel):
        id: int
        name: str
        status: str

    class Order(BaseModel):
        pet_id: int
        quantity: int

    def _auth(request: Request):
        hits["n"] += 1
        if request.headers.get("x-api-key") != API_KEY:
            raise HTTPException(status_code=401, detail="bad key")

    @api.get("/pets/{pet_id}", operation_id="getPetById", response_model=Pet)
    def get_pet(pet_id: int, request: Request):
        _auth(request)
        if pet_id not in pets:
            raise HTTPException(status_code=404, detail="no such pet")
        return pets[pet_id]

    @api.get("/pets", operation_id="listPets", openapi_extra={"x-pagination": {
        "kind": "cursor", "cursor_param": "cursor", "next_path": "next_cursor", "items_path": "items"}})
    def list_pets(request: Request, cursor: Optional[str] = None):
        _auth(request)
        ids = sorted(pets)
        start = ids.index(int(cursor)) if cursor else 0
        page = ids[start:start + 2]
        nxt = ids[start + 2] if start + 2 < len(ids) else None
        return {"items": [pets[i] for i in page], "next_cursor": str(nxt) if nxt else None}

    @api.post("/orders", operation_id="placeOrder", status_code=201)
    def place_order(order: Order, request: Request):
        _auth(request)
        hits["orders"].append(order.model_dump())
        return {"order_id": len(hits["orders"]), **order.model_dump()}

    @api.get("/limited", operation_id="limited")
    def limited(request: Request):
        _auth(request)
        return JSONResponse({"error": "slow down"}, status_code=429, headers={"Retry-After": "2"})

    @api.get("/redirect-out", operation_id="redirectOut")
    def redirect_out(request: Request):
        return RedirectResponse("http://evil.example/steal", status_code=302)

    @api.get("/redirect-other", operation_id="redirectOther")
    def redirect_other(request: Request):
        return RedirectResponse(f"http://localhost:{port_holder['port']}/echo", status_code=302)

    @api.get("/echo", operation_id="echoHeaders")
    def echo(request: Request):
        return {"host": request.headers.get("host"), "has_key": "x-api-key" in request.headers,
                "has_authorization": "authorization" in request.headers}

    return api, hits


@pytest.fixture
def sandbox(platform, monkeypatch):
    uvicorn = pytest.importorskip("uvicorn")
    holder: dict = {}
    port = _free_port()
    holder["port"] = port
    app, hits = _sandbox(holder)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    # localhost is this machine on IPv4 only, so the pinned address is the server's.
    monkeypatch.setattr(egress, "resolver", lambda host, p: ["127.0.0.1"] if host in ("localhost", "127.0.0.1")
                        else ["93.184.216.34"])
    conn = connections.save(name="pets api", adapter="http",
                            config={"base_url": f"http://127.0.0.1:{port}", "openapi_url": "/openapi.json",
                                    "private_network": True, "allowed_hosts": ["localhost"]},
                            auth={"kind": "api_key", "in": "header", "name": "X-API-Key"},
                            secret_name="PETS_API_KEY", access="read_write", environment="sandbox",
                            description="Pet shop sandbox", admin=True)
    yield {"conn": conn, "hits": hits, "port": port, "maker": platform}
    srv.should_exit = True
    thread.join(timeout=5)


def _ctx(**over) -> CallContext:
    base = dict(workspace_id=None, workflow="pets", run_id=f"run-{uuid.uuid4().hex[:6]}", step_id="fetch",
                mode=Mode.LIVE, actor="workflow")
    base.update(over)
    return CallContext(**base)


# ── Discovery and calls ───────────────────────────────────────────────────


def test_openapi_discovery_makes_typed_operations(sandbox):
    found = gateway.discover("PETS_API")
    assert found["title"] == "Pet sandbox" and found["created"] >= 7
    get_pet = operations.resolve("PETS_API.get_pet_by_id")
    assert get_pet.effect == "read" and get_pet.idempotency == "natural"
    assert get_pet.input_schema["required"] == ["pet_id"]
    assert get_pet.input_schema["properties"]["pet_id"]["type"] == "integer"
    assert set(get_pet.output_schema["properties"]) == {"id", "name", "status"}   # $ref resolved
    order = operations.resolve("PETS_API.place_order")
    assert order.effect == "write" and order.idempotency == "ledger"
    assert "body" in order.input_schema["required"]
    # Rediscovery changes nothing; an endpoint that disappears becomes missing.
    assert gateway.discover("PETS_API")["same"] == found["created"]
    db = sandbox["maker"]()
    from app.gateway.models import GatewayOperation
    db.add(GatewayOperation(id="x", ref="PETS_API.gone", connection="PETS_API", name="gone",
                            source="discovered", effect="read", status="active"))
    db.commit()
    db.close()
    assert gateway.discover("PETS_API")["missing"] == 1
    assert operations.resolve("PETS_API.gone").status == "missing"


def test_calls_map_status_codes_and_keep_the_key_out_of_the_record(sandbox):
    gateway.discover("PETS_API")
    ok = gateway.invoke_sync("PETS_API.get_pet_by_id", {"pet_id": 1}, _ctx())
    assert ok["status"] == "success" and ok["data"]["name"] == "Rex", ok
    missing = gateway.invoke_sync("PETS_API.get_pet_by_id", {"pet_id": 99}, _ctx())
    assert missing["error_type"] == "not_found"
    limited = gateway.invoke_sync("PETS_API.limited", {}, _ctx())
    assert limited["error_type"] == "rate_limited" and limited["retry_after_ms"] == 2000 and limited["retryable"]
    bad_args = gateway.invoke_sync("PETS_API.get_pet_by_id", {"pet_id": "one"}, _ctx())
    assert bad_args["error_type"] == "validation_error"
    pages = gateway.invoke_sync("PETS_API.list_pets", {}, _ctx())
    assert [p["name"] for p in pages["data"]["items"]] == ["Rex", "Tibbles", "Nemo"]
    assert pages["data"]["pages"] == 2 and pages["data"]["complete"]
    for row in _calls(sandbox["maker"]):
        assert API_KEY not in json.dumps([row.args_preview, row.result_preview, row.message])


def test_wrong_key_is_an_auth_error(sandbox, monkeypatch):
    gateway.discover("PETS_API")
    monkeypatch.setenv("PETS_API_KEY", "wrong-key-000")
    credentials.clear()
    out = gateway.invoke_sync("PETS_API.get_pet_by_id", {"pet_id": 1}, _ctx())
    assert out["error_type"] == "auth_error"


def test_writes_are_ledgered_and_simulated_in_a_dry_run(sandbox):
    gateway.discover("PETS_API")
    ctx = _ctx(step_id="order")
    first = gateway.invoke_sync("PETS_API.place_order", {"body": {"pet_id": 1, "quantity": 2}}, ctx)
    again = gateway.invoke_sync("PETS_API.place_order", {"body": {"pet_id": 1, "quantity": 2}}, ctx)
    assert first["status"] == "success" and again["idempotent_replay"]
    assert len(sandbox["hits"]["orders"]) == 1
    dry = gateway.invoke_sync("PETS_API.place_order", {"body": {"pet_id": 3, "quantity": 1}},
                              _ctx(mode=Mode.SIMULATE))
    assert dry["provenance"] == "simulated" and dry["data"]["request"]["path"] == "/orders"
    assert len(sandbox["hits"]["orders"]) == 1


# ── The egress guard (SSRF) ───────────────────────────────────────────────


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.9", "172.16.3.4", "169.254.10.1",
                                "100.64.0.1", "::1", "fe80::1", "::ffff:127.0.0.1", "0.0.0.0"])
def test_private_addresses_are_refused(monkeypatch, ip):
    monkeypatch.setattr(egress, "resolver", lambda host, port: [ip])
    with pytest.raises(egress.EgressError):
        egress.check("https://api.example.com/x", {"base_url": "https://api.example.com"})


def test_metadata_address_is_refused_even_on_the_private_network(monkeypatch):
    monkeypatch.setattr(egress, "resolver", lambda host, port: ["169.254.169.254"])
    with pytest.raises(egress.EgressError, match="metadata"):
        egress.check("http://api.internal/x", {"base_url": "http://api.internal", "private_network": True})
    with pytest.raises(egress.EgressError, match="metadata"):
        egress.check("http://169.254.169.254/latest", {"base_url": "http://169.254.169.254", "private_network": True})


def test_one_private_answer_among_public_ones_is_refused(monkeypatch):
    monkeypatch.setattr(egress, "resolver", lambda host, port: ["93.184.216.34", "127.0.0.1"])
    with pytest.raises(egress.EgressError, match="loopback"):
        egress.check("https://api.example.com/x", {"base_url": "https://api.example.com"})


def test_hosts_schemes_and_userinfo(monkeypatch):
    monkeypatch.setattr(egress, "resolver", lambda host, port: ["93.184.216.34"])
    cfg = {"base_url": "https://api.example.com", "allowed_hosts": ["*.cdn.example.net"]}
    for url in ("https://evil.example/x", "ftp://api.example.com/x", "file:///etc/passwd",
                "https://user:pw@api.example.com/x", "https://cdn.example.net/x"):
        with pytest.raises(egress.EgressError):
            egress.check(url, cfg)
    assert egress.check("https://img.cdn.example.net/a.png", cfg).host == "img.cdn.example.net"


def test_the_checked_address_is_the_one_connected_to(monkeypatch):
    monkeypatch.setattr(egress, "resolver", lambda host, port: ["93.184.216.34"])
    target = egress.check("https://api.example.com/v1/pets?x=1", {"base_url": "https://api.example.com"})
    assert target.url == "https://93.184.216.34/v1/pets?x=1"
    assert target.headers == {"Host": "api.example.com"} and target.extensions == {"sni_hostname": "api.example.com"}


def test_path_injection_is_refused():
    for value in ("../admin", "a/b", "..", "x\\y", "a\r\nb"):
        with pytest.raises(egress.EgressError):
            egress.path_value("pet_id", value)
    assert egress.path_value("q", "a b?&#") == "a%20b%3F%26%23"
    for path in ("//evil.example/x", "/a/../b", "relative"):
        with pytest.raises(egress.EgressError):
            egress.join("https://api.example.com", path)


def test_redirects_are_followed_only_to_allowed_hosts_without_credentials(sandbox):
    gateway.discover("PETS_API")
    out = gateway.invoke_sync("PETS_API.redirect_out", {}, _ctx())
    assert out["error_type"] == "not_permitted" and "evil.example" in out["message"]
    other = gateway.invoke_sync("PETS_API.redirect_other", {}, _ctx())
    assert other["status"] == "success", other
    assert other["data"]["host"].startswith("localhost") and not other["data"]["has_key"]


def test_a_connection_cannot_reach_this_machine_unless_an_admin_allows_it(platform, monkeypatch):
    monkeypatch.setattr(egress, "resolver", lambda host, port: ["127.0.0.1"])
    connections.save(name="sneaky", adapter="http", config={"base_url": "http://127.0.0.1:9", "private_network": True},
                     admin=False)
    assert "private_network" not in connections.get("SNEAKY").config
    operations.register_operation("SNEAKY", {"name": "ping", "effect": "read",
                                             "definition": {"method": "GET", "path": "/ping"}})
    out = gateway.invoke_sync("SNEAKY.ping", {}, _ctx())
    assert out["error_type"] == "not_permitted" and "loopback" in out["message"]


def test_connection_config_refuses_secrets(platform):
    with pytest.raises(ValueError, match="vault"):
        connections.save(name="leaky", adapter="http", config={"base_url": "https://a.example", "api_key": "x"})
    with pytest.raises(ValueError, match="user name or password"):
        connections.save(name="leaky", adapter="http", config={"base_url": "https://u:p@a.example"})


# ── Recordings ────────────────────────────────────────────────────────────


def test_record_then_replay_without_the_system(sandbox, monkeypatch):
    gateway.discover("PETS_API")
    rec = gateway.invoke_sync("PETS_API.get_pet_by_id", {"pet_id": 2},
                              _ctx(mode=Mode.RECORD, recording_set="pets-examples"))
    hits = sandbox["hits"]["n"]
    monkeypatch.setenv("PETS_API_KEY", "")         # replay needs no credential
    credentials.clear()
    rep = gateway.invoke_sync("PETS_API.get_pet_by_id", {"pet_id": 2},
                              _ctx(mode=Mode.REPLAY, recording_set="pets-examples"))
    assert rep["provenance"] == "replay" and rep["data"] == rec["data"]
    assert sandbox["hits"]["n"] == hits
    miss = gateway.invoke_sync("PETS_API.get_pet_by_id", {"pet_id": 3},
                               _ctx(mode=Mode.REPLAY, recording_set="pets-examples"))
    assert miss["error_type"] == "replay_miss" and miss["detail"]["request"]["path"] == "/pets/3"
    stored = recordings.list_recordings("pets-examples")
    assert len(stored) == 1 and API_KEY not in json.dumps(stored)
    assert recordings.infer_output_schema("PETS_API.get_pet_by_id")["required"] == ["id", "name", "status"]


def test_record_mode_never_writes_to_production(sandbox):
    gateway.discover("PETS_API")
    connections.save(name="pets api", adapter="http", config=sandbox["conn"].config,
                     auth=sandbox["conn"].auth, secret_name="PETS_API_KEY", access="read_write",
                     environment="production", admin=True)
    out = gateway.invoke_sync("PETS_API.place_order", {"body": {"pet_id": 1, "quantity": 1}},
                              _ctx(mode=Mode.RECORD, recording_set="s"))
    assert out["error_type"] == "not_permitted" and "production" in out["message"]
    assert sandbox["hits"]["orders"] == []


def test_schema_inference():
    schema = recordings.infer_schema([{"a": 1, "b": "x", "c": [1, 2]}, {"a": 2.5, "c": []}])
    assert schema["required"] == ["a", "c"]
    assert schema["properties"]["a"]["type"] == "number" and schema["properties"]["c"]["items"]["type"] == "integer"


# ── api and action steps (the exit test) ─────────────────────────────────

ORDER_IN = {"type": "object", "required": ["pet_id"], "properties": {"pet_id": {"type": "integer"},
                                                                    "customer": {"type": "string"}}}
PET_OUT = {"type": "object", "required": ["pet_name", "available"],
           "properties": {"pet_name": {"type": "string"}, "available": {"type": "boolean"}}}
API_ANSWER = {"operation": "PETS_API.get_pet_by_id", "request": {"pet_id": "order.pet_id"},
              "response": {"pet_name": "response.name", "available": "response.status == 'available'"}}


def _answers(*answers):
    calls = []

    async def decide(client, *, route, system, user, phase):
        calls.append(user)
        return json.dumps(answers[len(calls) - 1])
    return decide, calls


def test_api_step_is_made_and_verified_with_recordings(sandbox, monkeypatch):
    from app.step_makers import api

    gateway.discover("PETS_API")
    wrong = {**API_ANSWER, "request": {"petId": "order.pet_id"}}
    decide, calls = _answers(wrong, API_ANSWER)
    monkeypatch.setattr("app.core.decision.decide", decide)
    ops = [o for o in operations.list_operations("PETS_API")]
    made = asyncio.run(api.make(None, name="Look up the pet", purpose="Find the ordered pet and whether it is for sale",
                                inputs={"order": ORDER_IN}, output_schema=PET_OUT, operations=ops))
    assert "config" in made, made
    assert len(calls) == 2 and "has no input 'petId'" in calls[1]
    config = made["config"]
    assert api.check(config) == []
    examples = [{"input": {"order": {"pet_id": 1}}, "output": {"pet_name": "Rex", "available": True}},
                {"input": {"order": {"pet_id": 2}}, "output": {"pet_name": "Tibbles", "available": False}}]
    recorded = asyncio.run(api.verify(config, examples, recording_set="verify-pets", record=True))
    assert recorded["ok"], recorded
    hits = sandbox["hits"]["n"]
    replayed = asyncio.run(api.verify(config, examples, recording_set="verify-pets", record=False))
    assert replayed["ok"] and sandbox["hits"]["n"] == hits
    assert [r["output"] for r in replayed["results"]] == [r["output"] for r in recorded["results"]]
    # A changed expectation is caught on replay, field by field.
    wrong_example = [{"input": {"order": {"pet_id": 1}}, "output": {"pet_name": "Rex", "available": False}}]
    assert asyncio.run(api.verify(config, wrong_example, recording_set="verify-pets",
                                  record=False))["results"][0]["wrong_fields"] == ["available"]


def test_api_step_runs_in_the_engine_and_validates(sandbox):
    from app.services.workflow_engine.models import StepType, WorkflowStep
    from app.services.workflow_engine.step_runners import run_tool_step
    from app.services.workflow_engine.validation import _validate_tool_step

    gateway.discover("PETS_API")
    step = WorkflowStep(id="look_up", type=StepType.TOOL, config={
        **API_ANSWER, "arguments": {"order": "{{order}}"}, "input_schemas": {"order": ORDER_IN},
        "output_schema": PET_OUT, "output_record": "pet", "step_kind": "api"})
    assert list(_validate_tool_step(step)) == []
    result = asyncio.run(run_tool_step(step, {"order": {"pet_id": 3, "customer": "Ana"}}))
    assert result.status == "completed", result.error
    assert result.output == {"pet": {"pet_name": "Nemo", "available": True}}
    failing = asyncio.run(run_tool_step(step, {"order": {"pet_id": 99}}))
    assert failing.status == "failed" and "not_found" in failing.error
    broken = step.model_copy(deep=True)
    broken.config["response"] = {"pet_name": "response.nam", "available": "response.status == 'available'"}
    assert [i.code for i in _validate_tool_step(broken)] == ["api.invalid"]


def test_action_step_needs_a_writing_operation_and_an_item_key(sandbox):
    from app.step_makers import action

    gateway.discover("PETS_API")
    base = {"operation": "PETS_API.place_order",
            "request": {"body": "{'pet_id': order.pet_id, 'quantity': 1}"},
            "input_schemas": {"order": ORDER_IN}, "step_kind": "action"}
    assert any("item_key" in p for p in action.check(base))
    assert action.check({**base, "item_key": "order.pet_id"}) == []
    reading = {**base, "operation": "PETS_API.get_pet_by_id", "request": {"pet_id": "order.pet_id"},
               "item_key": "order.pet_id"}
    assert any("only reads" in p for p in action.check(reading))


# ── Observe mode: connector calls in a compiled workflow (the exit test) ──


class _Any:
    """Stands in for the Workflows SDK: every decorator passes its function through."""

    def __call__(self, *args, **kwargs):
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return args[0]
        return self

    def __getattr__(self, name):
        return _Any()


def _sdk_stub(monkeypatch):
    for name in ("mistralai.workflows", "mistralai.workflows.plugins", "mistralai.workflows.plugins.mistralai",
                 "mistralai.workflows.plugins.mistralai.connectors"):
        mod = types.ModuleType(name)
        mod.__getattr__ = lambda attr: _Any()          # PEP 562
        monkeypatch.setitem(sys.modules, name, mod)


def test_connector_call_in_a_compiled_workflow_is_observed(platform, monkeypatch, tmp_path):
    from app.services.mistral_workflows_compiler import _fn_name, compile_workflow_to_python
    from tests.test_mistral2_phase3 import _definition

    _sdk_stub(monkeypatch)
    wf = f"wf_obs_{uuid.uuid4().hex[:6]}"
    definition = _definition(wf, connector=True)
    code = compile_workflow_to_python(definition)
    assert "observed_connector_call(step_def, arguments" in code
    path = tmp_path / f"{wf}.py"
    path.write_text(code, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(wf, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    step = next(s for s in definition.steps if s.type.value == "connector")

    class FakeClient:
        def __init__(self):
            self.calls = []

        async def call_tool(self, *, tool_name, arguments):
            self.calls.append((tool_name, arguments))
            return {"content": [{"type": "text", "text": "issue #12 created"}]}

    fake = FakeClient()
    activity = getattr(module, _fn_name(definition.name, step.id))
    result = asyncio.run(activity({"title": "Printer jam"}, _client=fake))
    assert fake.calls == [("create_issue", {"title": "Printer jam"})] and "issue #12" in str(result)
    rows = _calls(platform, op_ref="GITHUB.create_issue")
    assert len(rows) == 1 and rows[0].mode == "observe" and rows[0].status == "success"
    assert rows[0].decision == "allowed" and rows[0].effect == "external"


def test_observe_refuses_a_disabled_connector_connection(platform, monkeypatch):
    from app.gateway import observe
    from app.services.workflow_engine.models import StepType, WorkflowStep

    connections.save(name="github", adapter="mcp", config={"connector_id": "c-1", "connector_name": "github"})
    connections.update("GITHUB", disabled=True)
    step = WorkflowStep(id="file", type=StepType.CONNECTOR, config={"connector_name": "github", "tool_name": "create_issue"})
    called = []

    async def call():
        called.append(1)
        return {}

    with pytest.raises(PermissionError, match="disabled"):
        asyncio.run(observe.connector_call(step, {"title": "x"}, call))
    assert called == []
    rows = _calls(platform, op_ref="GITHUB.create_issue")
    assert len(rows) == 1 and rows[0].decision == "denied" and rows[0].mode == "observe"


def test_mcp_tool_annotations_give_the_effect():
    from app.gateway.adapters.mcp import operations_from_tools

    ops = {o["name"]: o for o in operations_from_tools([
        {"name": "search", "annotations": {"readOnlyHint": True}},
        {"name": "delete_issue", "annotations": {"destructiveHint": True}},
        {"name": "post_message", "annotations": {}}])}
    assert ops["search"]["effect"] == "read" and ops["delete_issue"]["effect"] == "write"
    assert ops["post_message"]["effect"] == "external" and ops["post_message"]["idempotency"] == "ledger"


# ── Files, mail, web ──────────────────────────────────────────────────────


def test_files_stay_inside_their_folder(platform, tmp_path):
    root = tmp_path / "drop"
    root.mkdir()
    (root / "in.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    connections.save(name="drop", adapter="files", config={"root": str(root)}, access="read_write", admin=True)
    read = gateway.invoke_sync("DROP.read", {"path": "in.csv"}, _ctx())
    assert read["data"]["content"].startswith("a,b")
    for bad in ("../secret.txt", "/etc/passwd", "C:/Windows/win.ini", "sub/../../secret.txt"):
        out = gateway.invoke_sync("DROP.read", {"path": bad}, _ctx(step_id=f"r-{bad}"))
        assert out["error_type"] == "not_permitted", (bad, out)
    wrote = gateway.invoke_sync("DROP.write", {"path": "out/result.txt", "content": "done"}, _ctx(step_id="w"))
    assert wrote["status"] == "success" and (root / "out" / "result.txt").read_text() == "done"
    listed = gateway.invoke_sync("DROP.list", {"pattern": "*.csv"}, _ctx(step_id="l"))
    assert [f["path"] for f in listed["data"]["files"]] == ["in.csv"]
    weird = gateway.invoke_sync("DROP.max", {}, _ctx(step_id="m"))
    assert weird["error_type"] == "not_found"


def test_mail_is_rendered_in_a_dry_run_and_recipients_are_limited(platform):
    connections.save(name="mailer", adapter="mail", config={"host": "smtp.example.com", "from": "wf@example.com",
                                                            "allowed_recipient_domains": ["example.com"]},
                     access="read_write")
    dry = gateway.invoke_sync("MAILER.send", {"to": ["ops@example.com"], "subject": "Claim", "body": "Damaged"},
                              _ctx(mode=Mode.SIMULATE))
    assert dry["data"]["message"]["to"] == "ops@example.com" and dry["provenance"] == "simulated"
    outside = gateway.invoke_sync("MAILER.send", {"to": ["x@other.org"], "subject": "s", "body": "b"},
                                  _ctx(mode=Mode.SIMULATE, step_id="m2"))
    assert outside["error_type"] == "not_permitted"
    injected = gateway.invoke_sync("MAILER.send", {"to": ["ops@example.com"], "subject": "a\r\nBcc: x@y", "body": "b"},
                                   _ctx(mode=Mode.SIMULATE, step_id="m3"))
    assert injected["error_type"] == "validation_error"


def test_web_fetch_reaches_public_hosts_only(platform, monkeypatch):
    connections.save(name="web", adapter="web", config={})
    monkeypatch.setattr(egress, "resolver", lambda host, port: ["10.1.2.3"])
    out = gateway.invoke_sync("WEB.fetch", {"url": "http://intranet.corp/payroll"}, _ctx())
    assert out["error_type"] == "not_permitted" and "private" in out["message"]


def test_api_steps_are_bound_as_tool_steps(monkeypatch):
    from types import SimpleNamespace

    from app.layers.workflow import api_step_layer, topology_layer

    assert api_step_layer.wants_action("Raise a carrier claim for damaged items")
    assert api_step_layer.wants_action("Send the customer a delivery notice")
    assert not api_step_layer.wants_action("Look up the shipment's tracking events")
    monkeypatch.setattr(api_step_layer, "step_config",
                        lambda spec, cap_id, made: {**made["config"], "arguments": {"order": "{{order}}"}})
    ctx = SimpleNamespace(workflow_spec=None, metadata={
        "api_steps": {"look_up": {"config": API_ANSWER, "kind": "api"}}, "expression_steps": {}})
    topology = {"steps": [{"id": "look_up", "type": "tool", "config": {"tool_name": "generated_lookup"}}]}
    assert topology_layer._expression_steps(ctx, topology) == ["look_up"]
    step = topology["steps"][0]
    assert step["type"] == "tool" and step["config"]["operation"] == "PETS_API.get_pet_by_id"
    assert "tool_name" not in step["config"] and topology["keep_config"] == ["look_up"]
