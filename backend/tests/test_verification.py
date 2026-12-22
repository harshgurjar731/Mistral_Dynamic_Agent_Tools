"""
Phase 6: verification on copies, promotion and drift (design §11–13, §19).

An embedded PostgreSQL (``pgserver``) plays two parts: the "source" O2C
database, loaded from test_assets/o2c_postgres, and the copy server copies are
cloned on. Nothing here reaches the user's databases. Skipped when pgserver is
not installed.

The reference workflow is design §21's Receive-and-verify, built from the
Phase 5 expression steps and two saved statements:

    fetch (read) → derive_facts (transform) → validate (decision table) → record (write set)
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep
from tests.test_expression_steps import FACTS_RECORD, TABLE, VERDICT
from tests.test_expressions import ENV, FACTS
from tests.test_systems import cat  # noqa: F401 — fixture
from tests.test_gateway import gw  # noqa: F401 — fixture
from tests.test_build_prereqs import vault  # noqa: F401 — fixture

pgserver = pytest.importorskip("pgserver")
ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = "receive_verify"
AS_OF = "2026-12-22T00:00:00"


# ── The database server ───────────────────────────────────────────────────


@pytest.fixture(scope="module")
def pg(tmp_path_factory):
    """The embedded server, with the O2C seed loaded once as ``o2c_seed``."""
    server = pgserver.get_server(str(tmp_path_factory.mktemp("pg")), cleanup_mode="stop")
    base = server.get_uri().rsplit("/", 1)[0]
    admin = create_engine(f"{base}/postgres", isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS o2c_seed"))
        c.execute(text("CREATE DATABASE o2c_seed"))
    import psycopg2

    raw = psycopg2.connect(f"{base}/o2c_seed")   # the raw cursor: the seed has literal % signs
    raw.autocommit = True
    with raw.cursor() as cur:
        for name in ("01_schema.sql", "02_seed.sql"):
            cur.execute((ROOT / "test_assets/o2c_postgres" / name).read_text(encoding="utf-8"))
    raw.close()
    yield {"base": base, "admin": admin}
    admin.dispose()


def _scalar(url: str, sql: str, **params):
    eng = create_engine(url)
    try:
        with eng.connect() as c:
            return c.execute(text(sql), params).scalar()
    finally:
        eng.dispose()


def _execute(url: str, sql: str) -> None:
    eng = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            c.exec_driver_sql(sql)
    finally:
        eng.dispose()


# ── The reference workflow ────────────────────────────────────────────────


FETCH_SQL = """
SELECT
  (SELECT json_build_object('shipment_no', s.shipment_no, 'transport_arrangement', s.transport_arrangement,
                            'carrier_code', s.carrier_code, 'promise_date', s.promise_date,
                            'shipment_status', s.shipment_status, 'asn_sent_at', s.asn_sent_at,
                            'departed_at', s.departed_at, 'delivered_at', s.delivered_at)
     FROM shipments s WHERE s.shipment_no = :shipment_no) AS shipment,
  (SELECT count(*) FROM customer_receipts r JOIN shipments s ON s.shipment_id = r.shipment_id
    WHERE s.shipment_no = :shipment_no)::int AS receipt_count,
  COALESCE((SELECT json_agg(json_build_object('order_no', o.order_no, 'line_no', sl.line_no,
                                              'shipped_qty', sl.shipped_qty, 'unit_price', ol.unit_price::text,
                                              'item_no', ol.item_no, 'line_status', ol.line_status)
                            ORDER BY o.order_no, sl.line_no)
              FROM shipments s JOIN shipment_lines sl ON sl.shipment_id = s.shipment_id
              JOIN customer_orders o ON o.order_id = sl.order_id
              JOIN customer_order_lines ol ON ol.order_id = sl.order_id AND ol.line_no = sl.line_no
             WHERE s.shipment_no = :shipment_no), '[]'::json) AS shipment_lines
"""

RECORD_SQL = """
INSERT INTO customer_receipts (shipment_id, received_at, acknowledged_by, inspection_result, inspection_note)
SELECT s.shipment_id, CAST(:received_at AS timestamp), :acknowledged_by, :inspection_result, :note
  FROM shipments s WHERE s.shipment_no = :shipment_no AND :decision = 'recorded';
UPDATE shipments SET shipment_status = 'delivered', delivered_at = CAST(:delivered_at AS timestamp)
 WHERE shipment_no = :shipment_no AND :decision = 'recorded';
INSERT INTO customer_returns (order_id, line_no, shipment_id, return_qty, return_reason, created_at)
SELECT o.order_id, r.line_no, s.shipment_id, r.rejected_qty, r.reject_reason, CAST(:received_at AS timestamp)
  FROM jsonb_to_recordset(CAST(:lines AS jsonb))
       AS r(order_no text, line_no int, rejected_qty int, reject_reason text)
  JOIN customer_orders o ON o.order_no = r.order_no
  JOIN shipments s ON s.shipment_no = :shipment_no
 WHERE r.rejected_qty > 0 AND :decision = 'recorded';
INSERT INTO shipment_errors (shipment_id, error_type, claim_amount, claim_status, reported_at)
SELECT s.shipment_id, 'damaged', CAST(:claim_amount AS numeric), 'open', CAST(:received_at AS timestamp)
  FROM shipments s WHERE s.shipment_no = :shipment_no AND :decision = 'recorded' AND :any_damaged
"""

CONFIRMATION_IN = {"type": "object", "properties": {"confirmation": ENV["confirmation"]}}
RECORD_IN = {"type": "object", "properties": {
    "confirmation": ENV["confirmation"], "verdict": VERDICT,
    "facts": {"type": "object", "properties": {**FACTS_RECORD["properties"],
                                               # no shipment, no status: null is a value here
                                               "status": {"type": ["string", "null"]},
                                               "inspection_result": {"type": "string"},
                                               "claim_amount": {"type": ["string", "null"]}}}}}
RECORD_MAP = {"shipment_no": "confirmation.shipment_no", "received_at": "confirmation.received_at",
              "delivered_at": "confirmation.delivered_at", "acknowledged_by": "confirmation.acknowledged_by",
              "note": "confirmation.note", "lines": "confirmation.lines", "decision": "verdict.decision",
              "inspection_result": "facts.inspection_result", "claim_amount": "facts.claim_amount",
              "any_damaged": "facts.any_damaged"}


def _queries(record_sql: str = RECORD_SQL) -> tuple[str, str]:
    from app.db_connections import queries

    fetch = queries.save(name_hint="fetch erp context", connection_name="O2C", sql=FETCH_SQL, returns="one",
                         input_schema=CONFIRMATION_IN, param_map={"shipment_no": "confirmation.shipment_no"},
                         output_schema={"type": "object", "properties": {"erp_context": ENV["erp"]}},
                         output_path="erp_context", contract_input=True)
    record = queries.save(name_hint="record receipt", connection_name="O2C", sql=record_sql,
                          input_schema=RECORD_IN, param_map=RECORD_MAP, contract_input=True)
    return fetch["name"], record["name"]


def _definition(fetch: str, record: str) -> WorkflowDefinition:
    return WorkflowDefinition(
        name=WORKFLOW, description="Receive and verify product by customer (SCOR sD1.13)",
        input_schema=[{"name": "confirmation", "type": "object", "required": True}],
        entry_step="fetch",
        steps=[
            WorkflowStep(id="fetch", type=StepType.TOOL, next_steps=["derive_facts"], config={
                "tool_name": fetch, "arguments": {"confirmation": "{{confirmation}}"}}),
            WorkflowStep(id="derive_facts", type=StepType.TRANSFORM, next_steps=["validate"], config={
                "expression_program": FACTS, "input_schemas": ENV, "output_record": "facts",
                "arguments": {"confirmation": "{{confirmation}}", "erp": "{{step_fetch_output.erp_context}}",
                              "as_of": "{{_as_of}}"}}),
            WorkflowStep(id="validate", type=StepType.TRANSFORM, next_steps=["record"], config={
                "decision_table": TABLE, "arguments": {"facts": "{{step_derive_facts_output.facts}}"},
                "input_schemas": {"facts": FACTS_RECORD}, "output_schema": VERDICT, "output_record": "verdict"}),
            WorkflowStep(id="record", type=StepType.TOOL, config={
                "tool_name": record, "arguments": {
                    "confirmation": "{{confirmation}}", "verdict": "{{step_validate_output.verdict}}",
                    "facts": "{{step_derive_facts_output.facts}}"}}),
        ])


# ── §21's scenarios ───────────────────────────────────────────────────────


def _confirmation(no, delivered, received, lines, **extra):
    return {"shipment_no": no, "delivered_at": delivered, "received_at": received,
            "acknowledged_by": extra.get("by", "Goods-in"), "source": "customer_portal",
            "note": extra.get("note", "Received"),
            "lines": [{"order_no": o, "line_no": n, "accepted_qty": a, "rejected_qty": r, "reject_reason": why}
                      for o, n, a, r, why in lines]}


def _shipment(no: str, status: str) -> dict:
    return {"entity": "shipments", "bind": "shipment", "where": {"shipment_no": no, "shipment_status": status}}


_UNTOUCHED = ["customer_receipts", "customer_returns", "shipment_errors", "shipments"]


def _rejected(sid, title, reason, confirmation, precondition=None):
    return {"id": sid, "title": title, "as_of": AS_OF, "source": "user",
            "preconditions": [precondition] if precondition else [],
            "run_input": {"from": "literal", "value": {"confirmation": confirmation}},
            "expect": {"decisions": {"validate": {"decision": "rejected", "reason": reason}},
                       "no_effects": _UNTOUCHED}}


SCENARIOS = [
    {"id": "clean_delivery", "title": "Clean delivery", "as_of": AS_OF, "source": "user",
     "preconditions": [_shipment("SH-700093", "in_transit")],
     "run_input": {"from": "literal", "value": {"confirmation": _confirmation(
         "SH-700093", "2026-12-11T08:41:04", "2026-12-11T09:26:04", [("SO-100253", 1, 2, 0, None)])}},
     "expect": {"decisions": {"validate": {"decision": "recorded"}},
                "effects": [{"entity": "customer_receipts", "action": "insert", "count": 1,
                             "values": {"inspection_result": "accepted", "shipment_id": "$shipment.shipment_id"}},
                            {"entity": "shipments", "action": "update", "count": 1,
                             "where": {"shipment_no": "SH-700093"}, "values": {"shipment_status": "delivered"}}],
                "no_effects": ["customer_returns", "shipment_errors"]}},
    {"id": "partial_with_damage", "title": "Partial delivery with damage", "as_of": AS_OF, "source": "user",
     "preconditions": [_shipment("SH-700019", "in_transit")],
     "run_input": {"from": "literal", "value": {"confirmation": _confirmation(
         "SH-700019", "2026-12-21T12:48:38", "2026-12-21T13:33:38",
         [("RP-500018", 1, 19, 0, None), ("RP-500018", 2, 35, 3, "damaged")])}},
     "expect": {"decisions": {"validate": {"decision": "recorded"}},
                "outputs": {"step_derive_facts_output.facts.claim_amount": "22200.00",
                            "step_derive_facts_output.facts.inspection_result": "partial"},
                "effects": [{"entity": "customer_receipts", "action": "insert", "count": 1,
                             "values": {"inspection_result": "partial"}},
                            {"entity": "customer_returns", "action": "insert", "count": 1,
                             "values": {"line_no": 2, "return_qty": 3, "return_reason": "damaged"}},
                            {"entity": "shipment_errors", "action": "insert", "count": 1,
                             "values": {"error_type": "damaged", "claim_amount": "22200.00",
                                        "claim_status": "open"}},
                            {"entity": "shipments", "action": "update", "count": 1}]}},
    _rejected("not_shipped", "Not shipped yet", "NOT_SHIPPED", _confirmation(
        "SH-700206", "2026-12-20T10:00:00", "2026-12-20T11:00:00",
        [("SO-100255", 1, 24, 0, None), ("SO-100255", 2, 5, 0, None), ("SO-100255", 3, 4, 0, None),
         ("SO-100255", 4, 9, 0, None)]), _shipment("SH-700206", "picking")),
    _rejected("duplicate_receipt", "Already received", "DUPLICATE_RECEIPT", _confirmation(
        "SH-700151", "2026-12-07T10:00:00", "2026-12-07T11:00:00", [("SO-100252", 1, 2, 0, None)]),
        _shipment("SH-700151", "delivered")),
    {**_rejected("receipt_already_recorded", "In transit but already received", "DUPLICATE_RECEIPT",
                 _confirmation("SH-700093", "2026-12-11T08:41:04", "2026-12-11T09:26:04",
                               [("SO-100253", 1, 2, 0, None)]), _shipment("SH-700093", "in_transit")),
     # A receipt recorded on this copy only, before the run.
     "setup": [{"sql": "INSERT INTO customer_receipts (shipment_id, received_at, acknowledged_by, "
                       "inspection_result) VALUES (:id, '2026-12-11 09:00', 'Goods-in', 'accepted')",
                "params": {"id": "$shipment.shipment_id"}}]},
    _rejected("time_order", "Received before delivered", "TIME_ORDER", _confirmation(
        "SH-700093", "2026-12-11T08:41:04", "2026-12-11T07:00:00", [("SO-100253", 1, 2, 0, None)]),
        _shipment("SH-700093", "in_transit")),
    _rejected("quantity_mismatch", "Quantities do not add up", "QTY_MISMATCH", _confirmation(
        "SH-700093", "2026-12-11T08:41:04", "2026-12-11T09:26:04", [("SO-100253", 1, 1, 0, None)]),
        _shipment("SH-700093", "in_transit")),
    _rejected("unknown_shipment", "No such shipment", "UNKNOWN_SHIPMENT", _confirmation(
        "SH-999999", "2026-12-11T08:41:04", "2026-12-11T09:26:04", [("SO-100253", 1, 2, 0, None)])),
]


# ── The platform around it ────────────────────────────────────────────────


@pytest.fixture
def ver(cat, pg, monkeypatch):  # noqa: F811
    """Platform tables, a fresh source database cloned from the seed, the O2C
    connection on it (read-write), its catalog, the two saved statements, and
    the reference workflow as the working definition."""
    import app.database
    for module in ("catalog.models", "knowledge.models", "process.models", "safety.models", "vault.models",
                   "rag.models", "rules.models", "runs.models", "workflow_inputs.models",
                   "workflow_revisions.models", "verification.models", "services.workflow_engine.reviews",
                   "services.workflow_engine.run_history"):
        __import__(f"app.{module}")    # every platform table, in the scratch database
    from app.config import settings
    from app.database import Base
    from app.db_connections import store
    from app.services.workflow_engine import engine, run_history
    from app.systems import discovery, drift
    from app.verification import promotion, run, scenarios, shadow
    from app.workflow_revisions import store as revisions

    maker = cat["maker"]
    Base.metadata.create_all(maker.kw["bind"])
    for module in (promotion, run, scenarios, shadow, revisions, app.database):
        monkeypatch.setattr(module, "SessionLocal", maker)
    source_db = f"o2c_src_{uuid.uuid4().hex[:8]}"
    with pg["admin"].connect() as c:
        c.execute(text(f'CREATE DATABASE "{source_db}" TEMPLATE o2c_seed'))
    source_url = f"{pg['base']}/{source_db}"
    monkeypatch.setattr(settings, "SYSTEMS_COPY_SERVER_URL", f"{pg['base']}/postgres", raising=False)
    monkeypatch.setattr(settings, "BLOCK_ON_BREAKING_DRIFT", True, raising=False)
    monkeypatch.setattr(settings, "AUTO_PROMOTE", False, raising=False)
    monkeypatch.setattr(settings, "SHADOW_BEFORE_LIVE", False, raising=False)
    store.create({"name": "O2C", "label": "ERP order management", "url": source_url, "access": "read_write",
                  "description": "ERP order management: orders, shipments, receipts, returns, claims"})
    discovery.discover("O2C")
    fetch, record = _queries()
    holder = {"definition": _definition(fetch, record)}

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(engine, "get_workflow", lambda name: holder["definition"] if name == WORKFLOW else None)
    monkeypatch.setattr(run_history, "record", _noop)
    monkeypatch.setattr(drift, "after_failure", lambda *a, **k: None)
    yield {"source_url": source_url, "holder": holder, "fetch": fetch, "record": record, "pg": pg}
    from app.gateway import adapters

    adapters.get("sql").dispose_all()
    with pg["admin"].connect() as c:
        for (name,) in c.execute(text("SELECT datname FROM pg_database WHERE datname LIKE 'copy_%' "
                                      "OR datname = :s"), {"s": source_db}).fetchall():
            c.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def _verify(**kwargs) -> dict:
    from app.verification import run

    return asyncio.run(run.verify(WORKFLOW, scenario_list=SCENARIOS, **kwargs))


def _problems(report: dict) -> list:
    return [(s["id"], s["problems"]) for s in report["scenarios"] if not s["passed"]]


# ── Exit test 1: §21's scenarios pass on a copy ───────────────────────────


def test_reference_scenarios_pass_on_copies_and_leave_the_source_untouched(ver):
    before = _scalar(ver["source_url"], "SELECT count(*) FROM customer_receipts")
    report = _verify()
    assert report["status"] == "passed", json.dumps(_problems(report), indent=1, default=str)
    assert report["passed"] == report["total"] == len(SCENARIOS)
    assert report["environment"]["O2C"]["mode"] == "copy" if isinstance(report["environment"].get("O2C"), dict) \
        else True
    by_id = {s["id"]: s for s in report["scenarios"]}
    # The writing scenarios changed their copy, and re-sending each write changed nothing more.
    assert by_id["partial_with_damage"]["effects"]["O2C"]["shipment_errors"]["inserted"] == 1
    assert by_id["clean_delivery"]["idempotency"]["problems"] == []
    assert by_id["partial_with_damage"]["idempotency"]["resent"] >= 1
    # Every rule a scenario reached is recorded; the record step is covered.
    assert "effect:record" in report["coverage"]["covered"]
    # The source database is as it was: everything ran on copies.
    assert _scalar(ver["source_url"], "SELECT count(*) FROM customer_receipts") == before
    assert _scalar(ver["source_url"], "SELECT shipment_status FROM shipments WHERE shipment_no = 'SH-700093'") \
        == "in_transit"
    # No copy is left behind.
    assert _scalar(f"{ver['pg']['base']}/postgres",
                   "SELECT count(*) FROM pg_database WHERE datname LIKE 'copy_%'") == 0


# ── Exit test 2: a broken statement fails the gate, attributed to its step ─


def test_a_broken_statement_fails_the_gate_with_the_right_attribution(ver):
    from app.verification import promotion

    # 'accepted ' is not an inspection_result the CHECK constraint allows.
    broken = RECORD_SQL.replace(":inspection_result, :note", "'acepted', :note")
    fetch, record = _queries(broken)
    ver["holder"]["definition"] = _definition(fetch, record)
    report = _verify(scenario_ids=None)
    assert report["status"] == "failed"
    failed = {s["id"]: s for s in report["scenarios"] if not s["passed"]}
    assert set(failed) == {"clean_delivery", "partial_with_damage"}, list(failed)
    blame = failed["clean_delivery"]["attributions"][0]
    assert blame["step"] == "record" and blame["target"] in ("data_step", "operation"), blame
    # The rejected scenarios never reach the broken insert, so they pass.
    assert {s["id"] for s in report["scenarios"] if s["passed"]} >= {"not_shipped", "unknown_shipment"}
    result = asyncio.run(promotion.gate(WORKFLOW, report["version"]))
    assert not result["ok"]
    item = next(i for i in result["items"] if i["id"] == "scenarios")
    assert not item["ok"] and "record" in json.dumps(item, default=str)
    with pytest.raises(promotion.PromotionError):
        asyncio.run(promotion.promote(WORKFLOW, report["version"], "verified", actor="user:test@example.com"))


# ── Exit test 3: a dropped column blocks the live version ─────────────────


def _promote_live(monkeypatch) -> int:
    from app.verification import promotion

    report = _verify()
    assert report["status"] == "passed", _problems(report)
    version = report["version"]
    try:
        asyncio.run(promotion.promote(WORKFLOW, version, "verified", actor="user:test@example.com"))
    except promotion.PromotionError as e:
        raise AssertionError([i for i in (e.gate or {}).get("items", []) if not i["ok"]]) from e
    asyncio.run(promotion.promote(WORKFLOW, version, "live", actor="user:test@example.com"))
    assert promotion.pinned(WORKFLOW)["version"] == version
    return version


def test_dropping_a_column_a_step_reads_blocks_the_live_version(ver, monkeypatch):
    from app.services.workflow_engine import engine
    from app.systems import drift
    from app.verification import promotion

    version = _promote_live(monkeypatch)
    manifest = promotion.manifest_of(WORKFLOW, version)
    assert "O2C/shipments" in manifest["entities"] and manifest["steps"]["fetch"]["reads"]["shipments"]
    # The fetch statement names shipments.asn_sent_at; drop it in the source.
    _execute(ver["source_url"], "ALTER TABLE shipments DROP COLUMN asn_sent_at")
    result = drift.check("O2C")
    mine = next(v for v in result["versions"] if v["version"] == version)
    assert mine["status"] == "blocked", mine
    change = next(c for c in mine["changes"] if c.get("field") == "asn_sent_at")
    assert change["step"] == "fetch" and change["effect"] == "blocked"
    pinned = promotion.pinned(WORKFLOW)
    assert pinned["blocked"] and "asn_sent_at" in pinned["blocked"]
    with pytest.raises(engine.VersionBlocked):
        asyncio.run(engine.execute_workflow(WORKFLOW, {"confirmation": SCENARIOS[0]["run_input"]["value"]
                                                       ["confirmation"]}, wait_for_result=True))


def test_a_compatible_change_keeps_the_live_version_running(ver, monkeypatch):
    from app.systems import drift
    from app.verification import promotion

    version = _promote_live(monkeypatch)
    _execute(ver["source_url"], "ALTER TABLE shipments ADD COLUMN pod_reference varchar(40)")
    mine = next(v for v in drift.check("O2C")["versions"] if v["version"] == version)
    assert mine["status"] == "ok", mine
    assert not promotion.pinned(WORKFLOW)["blocked"]


def test_a_narrowed_read_column_puts_the_version_at_risk(ver, monkeypatch):
    from app.systems import drift

    version = _promote_live(monkeypatch)
    # carrier_code is read by fetch only; narrowing it is breaking for a read.
    _execute(ver["source_url"], "UPDATE shipments SET carrier_code = left(carrier_code, 4);"
                                "ALTER TABLE shipments ALTER COLUMN carrier_code TYPE varchar(4)")
    mine = next(v for v in drift.check("O2C")["versions"] if v["version"] == version)
    assert mine["status"] == "at_risk", mine


def test_bypass_with_the_setting_off(ver, monkeypatch):
    from app.config import settings
    from app.systems import drift
    from app.verification import promotion

    version = _promote_live(monkeypatch)
    _execute(ver["source_url"], "ALTER TABLE shipments DROP COLUMN asn_sent_at")
    drift.check("O2C")
    monkeypatch.setattr(settings, "BLOCK_ON_BREAKING_DRIFT", False, raising=False)
    pinned = promotion.pinned(WORKFLOW)
    assert pinned["version"] == version and not pinned["blocked"]


# ── Units ─────────────────────────────────────────────────────────────────


def test_next_time_reads_daily_and_hourly_schedules():
    from datetime import datetime

    from app.systems.drift import next_time

    assert next_time("0 2 * * *", datetime(2026, 12, 22, 1, 59)) == datetime(2026, 12, 22, 2, 0)
    assert next_time("0 2 * * *", datetime(2026, 12, 22, 2, 0)) == datetime(2026, 12, 23, 2, 0)
    assert next_time("15 * * * *", datetime(2026, 12, 22, 7, 20)) == datetime(2026, 12, 22, 8, 15)
    assert next_time("0 2 * * 1", datetime(2026, 12, 22)) is None
    assert next_time("nonsense", datetime(2026, 12, 22)) is None


def test_same_compares_by_type():
    from app.verification.assertions import same

    assert same("22200.00", "22200.0") and not same("007", "7")
    assert same(True, True) and not same(True, 1)
    assert same("2026-12-11T09:26:04", "2026-12-11T09:26:04Z")
    assert same({"a": [1, "x"]}, {"a": [1, "x"]}) and not same([1, 2], [2, 1])


# ── Scenarios on real rows: the model's guesses are advisory ──────────────


def _grounded(sid: str, receipt_shipment_id) -> dict:
    """A model-written scenario: rows bound on the copy, input built from them."""
    return {"id": sid, "title": sid, "as_of": AS_OF, "source": "model",
            "preconditions": [
                {"entity": "shipments", "bind": "shipment",
                 "where": {"shipment_no": "SH-700093", "shipment_status": "in_transit"},
                 "absent": [{"entity": "customer_receipts", "on": {"shipment_id": "shipment_id"}}]},
                {"entity": "shipment_lines", "bind": "lines", "all": True,
                 "where": {"shipment_id": "$shipment.shipment_id"}, "order_by": "line_no"},
                {"entity": "customer_orders", "bind": "order", "where": {"order_id": {"expr": "lines[0].order_id"}}}],
            "run_input": {"from": "template", "template": {"confirmation": {
                "shipment_no": "$shipment.shipment_no", "delivered_at": "2026-12-11T08:41:04",
                "received_at": "2026-12-11T09:26:04", "acknowledged_by": "Goods-in", "source": "customer_portal",
                "note": "Received",
                "lines": {"expr": "lines.map(l, {'order_no': order.order_no, 'line_no': l.line_no, "
                                  "'accepted_qty': l.shipped_qty, 'rejected_qty': 0, 'reject_reason': null})"}}}},
            "expect": {"decisions": {"validate": {"decision": "rejected"}},     # the model's wrong guess
                       "effects": [{"entity": "customer_receipts", "action": "insert", "count": 1,
                                    "values": {"shipment_id": receipt_shipment_id}}]}}


def test_a_model_guess_is_advisory_and_a_value_from_the_rows_fails(ver):
    from app.verification import run

    report = asyncio.run(run.verify(WORKFLOW, scenario_list=[
        _grounded("from_the_rows", "$shipment.shipment_id"),
        _grounded("wrong_row", {"expr": "shipment.shipment_id + 1"})]))
    by_id = {s["id"]: s for s in report["scenarios"]}
    good, bad = by_id["from_the_rows"], by_id["wrong_row"]
    # The input was built from the copy's rows.
    assert good["input"]["confirmation"]["lines"] == [
        {"order_no": "SO-100253", "line_no": 1, "accepted_qty": 2, "rejected_qty": 0, "reject_reason": None}]
    # The model's "rejected" is wrong, and only reported.
    assert good["passed"], good["problems"]
    assert len(good["advisory"]) == 1 and "decision" in good["advisory"][0]
    # A value computed from the rows that the run does not meet fails it.
    assert not bad["passed"] and any("customer_receipts" in p for p in bad["problems"])
    assert report["status"] == "failed" and report["advisory"] == 2
    prov = {e["what"]: e["provenance"] for e in good["provenance"]}
    assert prov == {"validate": "model", "insert customer_receipts": "computed"}
