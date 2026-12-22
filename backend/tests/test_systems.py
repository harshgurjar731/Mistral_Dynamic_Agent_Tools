"""
Phase 2/3: the System Catalog, links, copies, run tokens, the gateway server
and code steps reading through ports in copy mode
(docs/GROUNDED_WORKFLOW_PLATFORM_DESIGN.md §5–§7).

Builds on the gateway fixture of test_gateway: a temporary platform database
and a SQLite "user" database.
"""

import json
import socket
import sqlite3
import threading
import time

import pytest

from app.gateway import tokens
from app.gateway.context import CallContext, Mode
from app.systems import catalog, copies, discovery, linking, rows as system_rows, sql_discovery
from tests.test_build_prereqs import vault  # noqa: F401 — fixture
from tests.test_gateway import _connect, _rows, gw  # noqa: F401 — fixtures


@pytest.fixture
def cat(gw, monkeypatch, tmp_path):  # noqa: F811
    import app.systems.models  # noqa: F401
    from app.config import settings
    from app.database import Base

    engine = gw["maker"].kw["bind"]
    Base.metadata.create_all(engine)
    for module in (catalog, discovery, linking, copies):
        monkeypatch.setattr(module, "SessionLocal", gw["maker"])
    monkeypatch.setattr(settings, "SYSTEMS_COPY_DIR", str(tmp_path / "copies"), raising=False)
    con = sqlite3.connect(gw["path"])
    con.executescript("""
        CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, customer_code TEXT NOT NULL UNIQUE,
                                contact_email TEXT, phone TEXT);
        CREATE TABLE order_lines (order_no TEXT NOT NULL, line_no INTEGER NOT NULL,
                                  customer_id INTEGER REFERENCES customers(customer_id),
                                  qty NUMERIC NOT NULL CHECK (qty > 0),
                                  line_status TEXT NOT NULL
                                      CHECK (line_status IN ('open','shipped','delivered','returned')),
                                  PRIMARY KEY (order_no, line_no));
        INSERT INTO customers VALUES (1, 'C-001', 'ana@example.com', '+44 20 7946 0000'),
                                     (2, 'C-002', 'ben@example.com', '+44 20 7946 0001');
        INSERT INTO order_lines VALUES ('SO-1', 1, 1, 5, 'shipped'), ('SO-1', 2, 1, 2, 'open'),
                                       ('SO-2', 1, 2, 1, 'delivered');
    """)
    con.commit()
    con.close()
    _connect(gw["path"], description="ERP order management: customer orders, shipments and receipts")
    yield gw


# ── Discovery and the catalog ─────────────────────────────────────────────


def test_parse_check_reads_enums_and_ranges():
    p = sql_discovery.parse_check
    assert p("line_status IN ('open','shipped')", "sqlite") == \
        {"field": "line_status", "domain": {"kind": "enum", "values": ["open", "shipped"]}} or \
        p("line_status IN ('open','shipped')", "sqlite")["domain"]["values"] == ["open", "shipped"]
    pg = p("((status)::text = ANY ((ARRAY['a'::character varying, 'b'::character varying])::text[]))",
           "postgresql")
    assert pg["domain"]["values"] == ["a", "b"]
    rng = p("(qty > (0)::numeric)", "postgresql")
    assert rng["domain"]["kind"] == "range" and rng["domain"]["min"] == 0 and rng["domain"]["min_exclusive"]


def test_discovery_stores_types_domains_relations_and_masks_samples(cat):
    out = discovery.discover("orders db")
    assert out["status"] == "ok", out
    lines = catalog.entity("ORDERS_DB", "order_lines")
    fields = {f["name"]: f for f in lines["fields"]}
    assert fields["line_no"]["type"] == "integer"
    assert fields["line_status"]["domain"]["values"] == ["open", "shipped", "delivered", "returned"]
    assert fields["qty"]["domain"]["kind"] == "range"
    assert lines["primary_key"] == ["order_no", "line_no"]
    assert any(r["to_entity"] == "customers" for r in lines["relations"])
    customers = {f["name"]: f for f in catalog.entity("ORDERS_DB", "customers")["fields"]}
    assert customers["contact_email"]["pii"] == "contact"
    sample = catalog.samples("ORDERS_DB", "customers")["rows"]
    assert sample and all("ana@example.com" != r.get("contact_email") for r in sample)
    assert {r["customer_code"] for r in sample} == {"C-001", "C-002"}       # keys untouched
    text = catalog.describe_for_prompt("ORDERS_DB", ["order_lines"])
    assert text.startswith("TABLE order_lines") and "one of open|shipped|delivered|returned" in text
    assert catalog.system("ORDERS_DB")["fingerprint"]
    assert discovery.ensure("ORDERS_DB") is None                             # fresh: no rediscovery


def test_rediscovery_reports_breaking_changes_and_keeps_corrections(cat):
    discovery.discover("ORDERS_DB")
    catalog.correct_field("ORDERS_DB", "customers", "phone", {"pii": "none"})
    con = sqlite3.connect(cat["path"])
    con.executescript("ALTER TABLE order_lines DROP COLUMN qty;")
    con.close()
    out = discovery.discover("ORDERS_DB")
    assert any(c.get("entity") == "order_lines" and c.get("class") == "breaking" for c in out["changes"]), out["changes"]
    phone = catalog.field("ORDERS_DB", "customers", "phone")
    assert phone["pii"] == "none"
    with pytest.raises(ValueError):
        catalog.correct_field("ORDERS_DB", "customers", "phone", {"pii": "very"})


def test_failed_discovery_is_recorded_not_raised(cat):
    from app.db_connections import store

    store.create({"name": "gone db", "engine": "sqlite", "database": str(cat["path"]) + ".missing/x.db",
                  "save_untested": True})
    out = discovery.discover("GONE_DB")
    assert out["status"] == "failed" and out["error"]
    assert catalog.system("GONE_DB")["discovery_status"] == "failed"


# ── Linking and access ────────────────────────────────────────────────────


def test_erp_order_management_links_without_asking(cat, tmp_path):
    from app.db_connections import store

    other = tmp_path / "people.db"
    con = sqlite3.connect(other)
    con.executescript("CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT);")
    con.close()
    store.create({"name": "people db", "label": "People", "engine": "sqlite", "database": str(other)})
    discovery.discover("ORDERS_DB")
    decision = linking.decide("ERP order management", ["shipments", "order_lines", "customers"])
    assert decision.auto and decision.connection == "ORDERS_DB", decision.to_dict()
    assert decision.candidates[0].matched_entities == ["customers", "order_lines", "shipments"]
    linking.save("ERP order management", "ORDERS_DB", confirmed_by="linker", confidence=decision.score)
    assert linking.linked(["ERP  order-management"]) == {"ERP  order-management": "ORDERS_DB"}


def test_unclear_names_are_asked_with_candidates(cat):
    decision = linking.decide("Payroll", ["payslips"])
    assert not decision.auto and decision.connection is None
    assert decision.candidates and decision.reason


def test_read_only_connection_is_a_blocker_for_writes(cat, gw):  # noqa: F811
    from app.db_connections import store

    store.create({"name": "ro db", "engine": "sqlite", "database": cat["path"], "access": "read_only"})
    problem = linking.access_problem("RO_DB", ["customer_receipts", "shipments"])
    assert problem and "read-only" in problem and "customer_receipts" in problem
    assert linking.access_problem("ORDERS_DB", ["shipments"]) is None
    assert linking.access_problem("RO_DB", []) is None


# ── Rows for scenarios ────────────────────────────────────────────────────


def test_find_rows_checks_fields_and_domains(cat):
    discovery.discover("ORDERS_DB")
    found = system_rows.find_rows("ORDERS_DB", "shipments", {"status": "in_transit"},
                                  absent=[{"entity": "receipts", "on": {"shipment_no": "shipment_no"}}])
    assert [r["shipment_no"] for r in found] == ["SH-1", "SH-2"]
    with pytest.raises(system_rows.RowsError, match="no field"):
        system_rows.find_rows("ORDERS_DB", "shipments", {"colour": "red"})
    with pytest.raises(system_rows.RowsError, match="cannot be 'shipped_late'"):
        system_rows.find_rows("ORDERS_DB", "order_lines", {"line_status": "shipped_late"})
    seen: set = set()
    masked = system_rows.find_rows("ORDERS_DB", "customers", {"customer_code": "C-001"}, masked_values=seen)
    assert masked[0]["contact_email"] != "ana@example.com"
    # The read says which values it masked; business keys are not among them.
    assert masked[0]["contact_email"] in seen and "C-001" not in seen


# ── Copies ────────────────────────────────────────────────────────────────


def test_copies_are_masked_isolated_and_dropped(cat):
    made = copies.provision(["ORDERS_DB"])
    assert made["copies"][0]["status"] == "ready", made
    row = copies.get(made["copy_set"], "ORDERS_DB")
    assert _rows(row.target, "SELECT contact_email FROM customers")[0][0] != "ana@example.com"
    assert _rows(cat["path"], "SELECT contact_email FROM customers")[0][0] == "ana@example.com"
    from app.gateway import connections

    secret, why = copies.credential(made["copy_set"], connections.get("ORDERS_DB"))
    assert secret is not None and row.target in secret.reveal() and repr(secret).startswith("<secret")
    assert copies.credential("nope", connections.get("ORDERS_DB"))[0] is None
    assert copies.drop(made["copy_set"]) == 1
    import os

    assert not os.path.exists(row.target)
    assert copies.credential(made["copy_set"], connections.get("ORDERS_DB"))[0] is None


def test_expired_copies_are_purged(cat, monkeypatch):
    from datetime import datetime, timedelta

    made = copies.provision(["ORDERS_DB"])
    db = cat["maker"]()
    from app.systems.models import CopyRecord

    rec = db.query(CopyRecord).filter(CopyRecord.copy_set == made["copy_set"]).first()
    rec.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    db.close()
    assert copies.purge_expired() == 1


# ── Run tokens ────────────────────────────────────────────────────────────


def _ctx(**over):
    base = dict(workspace_id=None, workflow="receive_verify", run_id="run-9", step_id="check",
                mode=Mode.COPY, actor="verification", copy_id=None)
    base.update(over)
    return CallContext(**base)


def test_tokens_round_trip_and_refuse_tampering_and_expiry():
    token = tokens.for_call(_ctx(copy_id="cs_1"), {"ORDERS_DB.query": "read"}, ttl_seconds=60)
    claims = tokens.verify(token)
    ctx, grant = tokens.context_from_claims(claims)
    assert ctx.mode == Mode.COPY and ctx.copy_id == "cs_1" and grant.operations == ["ORDERS_DB.query"]
    head, body, sig = token.split(".")
    forged = json.loads(tokens._unb64(body))
    forged["grant"] = {"ORDERS_DB.execute": "write"}
    tampered = ".".join([head, tokens._b64(json.dumps(forged).encode()), sig])
    with pytest.raises(tokens.TokenError):
        tokens.verify(tampered)
    old = tokens.mint({"ws": None}, ttl_seconds=1)
    with pytest.raises(tokens.TokenError):
        tokens.verify(old, now=time.time() + tokens.GRACE_SECONDS + 5)


# ── The gateway server and copy mode ──────────────────────────────────────


def _server_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.gateway import server

    app = FastAPI()
    app.include_router(server.router, prefix="/gateway")
    return TestClient(app)


def test_server_needs_a_token_and_holds_the_grant(cat):
    client = _server_client()
    assert client.post("/gateway/v1/invoke", json={"ref": "ORDERS_DB.query"}).status_code == 401
    token = tokens.for_call(_ctx(mode=Mode.LIVE), {"ORDERS_DB.query": "read"}, ttl_seconds=60)
    headers = {"Authorization": f"Bearer {token}"}
    ok = client.post("/gateway/v1/invoke", headers=headers,
                     json={"ref": "ORDERS_DB.query", "args": {"sql": "SELECT count(*) AS n FROM shipments"}}).json()
    assert ok["status"] == "success", ok
    denied = client.post("/gateway/v1/invoke", headers=headers, json={
        "ref": "ORDERS_DB.execute", "args": {"sql": "DELETE FROM shipments"}}).json()
    assert denied["status"] == "error" and denied["error_type"] == "not_permitted"
    assert client.post("/gateway/v1/invoke_many", headers=headers,
                       json={"calls": [], "transaction": True}).status_code == 400


def test_copy_mode_writes_reach_the_copy_only(cat):
    made = copies.provision(["ORDERS_DB"])
    copy_set = made["copy_set"]
    token = tokens.for_call(_ctx(copy_id=copy_set), {"ORDERS_DB.execute": "write"}, ttl_seconds=60)
    out = _server_client().post("/gateway/v1/invoke", headers={"Authorization": f"Bearer {token}"}, json={
        "ref": "ORDERS_DB.execute",
        "args": {"sql": "UPDATE shipments SET status = 'delivered' WHERE shipment_no = :s",
                 "params": {"s": "SH-1"}}}).json()
    assert out["status"] == "success", out
    assert out.get("provenance") in (None, "copy") or out["provenance"] == "copy"
    target = copies.get(copy_set, "ORDERS_DB").target
    assert _rows(target, "SELECT status FROM shipments WHERE shipment_no='SH-1'") == [("delivered",)]
    assert _rows(cat["path"], "SELECT status FROM shipments WHERE shipment_no='SH-1'") == [("in_transit",)]
    no_copy = tokens.for_call(_ctx(copy_id="cs_missing"), {"ORDERS_DB.execute": "write"}, ttl_seconds=60)
    refused = _server_client().post("/gateway/v1/invoke", headers={"Authorization": f"Bearer {no_copy}"},
                                    json={"ref": "ORDERS_DB.execute",
                                          "args": {"sql": "DELETE FROM shipments"}}).json()
    assert refused["error_type"] == "copy_unavailable"
    copies.drop(copy_set)


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def live_gateway(cat, monkeypatch):
    uvicorn = pytest.importorskip("uvicorn")
    from fastapi import FastAPI

    from app.config import settings
    from app.gateway import server

    app = FastAPI()
    app.include_router(server.router, prefix="/gateway")
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    monkeypatch.setattr(settings, "GATEWAY_RUNNER_URL", f"http://127.0.0.1:{port}/gateway", raising=False)
    yield cat
    srv.should_exit = True
    thread.join(timeout=5)


_READ_SHIPMENT = '''
from ports import Ports


def run(inputs: dict, ports: Ports) -> dict:
    found = ports.db.call("ORDERS_DB.query", {
        "sql": "SELECT shipment_no, status FROM shipments WHERE shipment_no = :s",
        "params": {"s": inputs["shipment_no"]}})
    if not found.ok:
        return found.error_envelope()
    rows = found.data.get("rows") or []
    return {"status": "success", "data": {"shipment": rows[0] if rows else None,
                                          "as_of": ports.clock.now().isoformat()}}
'''


def test_code_step_reads_a_shipment_through_ports_in_copy_mode(live_gateway):
    from app import runner_client

    made = copies.provision(["ORDERS_DB"])
    ctx = _ctx(copy_id=made["copy_set"])
    gateway = runner_client.step_gateway(ctx, {"ORDERS_DB.query": "read"}, ttl_seconds=120,
                                         as_of="2026-12-11T08:00:00")
    out = runner_client.execute(_READ_SHIPMENT, {"shipment_no": "SH-2"}, contract="v3", gateway=gateway,
                                grant={"ORDERS_DB.query": "read"}, mode="copy",
                                as_of="2026-12-11T08:00:00", timeout_seconds=30)
    env = out["envelope"]
    assert env["status"] == "success", out
    assert env["data"]["shipment"] == {"shipment_no": "SH-2", "status": "in_transit"}
    assert env["data"]["as_of"].startswith("2026-12-11T08:00")
    assert out["provenance"] == "copy"
    copies.drop(made["copy_set"])


_OPEN_SOCKET = '''
import socket


def run(inputs: dict, ports) -> dict:
    s = socket.create_connection(("127.0.0.1", 5432), timeout=2)
    return {"status": "success", "data": {}}
'''


def test_code_step_that_opens_a_socket_fails(live_gateway):
    from app import runner_client

    out = runner_client.execute(_OPEN_SOCKET, {}, contract="v3", gateway=None, grant={}, mode="copy",
                                timeout_seconds=30)
    assert out["envelope"]["status"] == "error", out


_READ_LINES = '''
from ports import Ports


def run(inputs: dict, ports: Ports) -> dict:
    found = ports.db.call("ORDERS_DB.query", {
        "sql": "SELECT order_no, line_no, line_status FROM order_lines WHERE order_no = :o ORDER BY line_no",
        "params": {"o": inputs["order_no"]}})
    if not found.ok:
        return found.error_envelope()
    rows = found.data.get("rows") or []
    return {"status": "success", "data": {"lines": rows, "open": sum(1 for r in rows if r["line_status"] == "open")}}
'''


def test_same_artifact_same_result_in_runner_local_engine_and_package(live_gateway, tmp_path, monkeypatch):
    """I5: one v3 module, three ways it runs — the runner as synthesis calls it,
    the local engine's tool path (bundled_tools.run_ported) and the runner
    files a deployment package carries — gives the same envelope."""
    import shutil

    from app import runner_client
    from app.config import settings
    from app.services import bundled_tools, workflow_packager

    grant = {"ORDERS_DB.query": "read"}
    ctx = _ctx(mode=Mode.LIVE)
    direct = runner_client.execute(_READ_LINES, {"order_no": "SO-1"}, contract="v3",
                                   gateway=runner_client.step_gateway(ctx, grant, ttl_seconds=120),
                                   grant=grant, mode="live", timeout_seconds=30)["envelope"]
    assert direct["status"] == "success", direct
    assert direct["data"] == {"lines": [{"order_no": "SO-1", "line_no": 1, "line_status": "shipped"},
                                        {"order_no": "SO-1", "line_no": 2, "line_status": "open"}], "open": 1}

    entry = {"version_no": 1, "contract": "v3", "ports": [{"ref": "ORDERS_DB.query", "effect": "read"}],
             "schema": {"function": {"name": "read_lines", "parameters": {
                 "type": "object", "properties": {"order_no": {"type": "string"}}, "required": ["order_no"]}}},
             "output_schema": {"type": "object", "properties": {"lines": {"type": "array"},
                                                                 "open": {"type": "integer"}}}}
    local = bundled_tools.run_ported("read_lines", entry, {"order_no": "SO-1"}, _READ_LINES)
    assert local["result"] == direct and local["provenance"] == "live"

    package = tmp_path / "package"
    for src, dest in workflow_packager._runner_files():
        target = package / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, target)
    monkeypatch.setattr(settings, "RUNNER_HOME", str(package / "backend" / "runner"), raising=False)
    monkeypatch.setattr(runner_client, "_module", None)
    packaged = bundled_tools.run_ported("read_lines", entry, {"order_no": "SO-1"}, _READ_LINES)
    assert packaged["result"] == direct


def test_v3_requirements_get_ports_trusted_examples_and_a_copy_token(cat, monkeypatch):
    from app.config import settings
    from app.core.specs import CodeNeed, CodeRequirement
    from app.layers.codegen import v3

    monkeypatch.setattr(settings, "CODE_CONTRACT", "v3", raising=False)
    discovery.discover("ORDERS_DB")
    ports = v3.ports_for("ORDERS_DB", writes=True)
    assert [p["ref"] for p in ports] == ["ORDERS_DB.query", "ORDERS_DB.execute"]
    assert "TABLE order_lines" in ports[0]["description"]
    fixed = {"input": {"order_no": "SO-1"}, "output": {"open": 1}}
    need = CodeNeed(purpose="activity", examples=[fixed], ports=ports)
    req = CodeRequirement(name="count_open", secrets=["ERP_DB_CONNECTION_STRING"],
                          http_fixtures=[{"url": "x"}],
                          examples=[dict(fixed), {"input": {"order_no": "SO-9"}, "output": {"open": 4}}])
    v3.apply(req, need)
    assert req.contract == "v3" and req.kind == "ported" and not req.secrets and not req.http_fixtures
    assert [e["provenance"] for e in req.examples] == ["approved", "model"]
    gateway, copy_set = v3.test_gateway(req)
    assert gateway["mode"] == "copy" and copy_set
    claims = tokens.verify(gateway["token"])
    assert claims["copy"] == copy_set and claims["grant"] == {"ORDERS_DB.execute": "write",
                                                               "ORDERS_DB.query": "read"}
    req.test_gateway = gateway
    sent = req.as_request(with_gateway=True)
    assert sent["contract"] == "v3" and sent["test_gateway"]["token"] and sent["secrets"] == []
    assert "test_gateway" not in req.as_request()
    assert "test_gateway" not in CodeRequirement.from_dict({**sent, "test_gateway": gateway}).as_request(
        with_gateway=True)
    v3.release(copy_set)
    assert copies.get(copy_set, "ORDERS_DB").status == "dropped"
