"""
Phase 3 exit tests: the typed workflow graph (docs/GROUNDED_WORKFLOW_PLATFORM_DESIGN.md §8).

A receive-and-verify plan on the SQLite "user" database of test_systems:
"ERP order management" linked without asking, ``line_no`` typed integer
everywhere, a read-only connection reported as a blocker, ``'shipped_late'``
rejected, and the plan lowered to a definition that runs.
"""

import asyncio
import copy
import sqlite3

import pytest

from app.build_prereqs.models import PrereqItem
from app.step_makers import kind as step_kind
from app.systems import discovery, linking
from app.workflow_ir import check, lift, lower
from tests.test_build_prereqs import vault  # noqa: F401 — fixture
from tests.test_gateway import gw  # noqa: F401 — fixture
from tests.test_systems import cat  # noqa: F401 — fixture

_LINE = {"type": "object", "required": ["order_no", "line_no"],
         "properties": {"order_no": {"type": "string"}, "line_no": {"type": "string"},
                        "qty": {"type": "number"}, "line_status": {"type": "string"}}}
_CONTRACT = {
    "records": {
        "delivery_confirmations": {"origin": "run_input", "description": "What the customer confirmed.",
                                   "schema": {"type": "object", "properties": {
                                       "shipment_no": {"type": "string"},
                                       "lines": {"type": "array", "items": copy.deepcopy(_LINE)}}}},
        "shipment_context": {"origin": "fetch_context", "description": "The shipment and its lines.",
                             "schema": {"type": "object", "properties": {
                                 "shipment_no": {"type": "string"}, "status": {"type": "string"},
                                 "lines": {"type": "array", "items": copy.deepcopy(_LINE)}}}},
        "receipt_result": {"origin": "record_receipt", "description": "What was recorded.",
                           "schema": {"type": "object", "properties": {
                               "shipment_no": {"type": "string"},
                               "line_status_after": {"type": "string",
                                                     "enum": ["delivered", "returned"]}}}},
    },
    "bindings": {
        "fetch_context": {"consumes": ["delivery_confirmations"], "produces": "shipment_context"},
        "record_receipt": {"consumes": ["delivery_confirmations", "shipment_context"],
                           "produces": "receipt_result"},
    },
}
_CAPS = [
    {"id": "fetch_context", "name": "Fetch shipment context", "purpose": "Read the shipment and its lines.",
     "kind": "activity"},
    {"id": "record_receipt", "name": "Record the receipt",
     "purpose": "Record the customer receipt and update line status.", "kind": "activity",
     "depends_on": ["fetch_context"]},
]
_TOPOLOGY = {"entry_step": "fetch_context", "steps": [
    {"id": "fetch_context", "type": "tool", "next_steps": ["record_receipt"], "parallel_group": None},
    {"id": "record_receipt", "type": "tool", "next_steps": [], "parallel_group": None}]}


def _plan(**over):
    item = PrereqItem(key="erp", category="database", name="ORDERS_DB", label="ERP order management",
                      status="database", connection_name="ORDERS_DB", access="read_write",
                      used_by=["fetch_context", "record_receipt"])
    args = dict(name="Receive and verify", capabilities=copy.deepcopy(_CAPS),
                data_contract=copy.deepcopy(_CONTRACT), topology=copy.deepcopy(_TOPOLOGY),
                database_steps={"fetch_context": "ORDERS_DB", "record_receipt": "ORDERS_DB"},
                database_tables={"fetch_context": ["shipments", "order_lines"],
                                 "record_receipt": ["receipts", "order_lines"]},
                prerequisites=[item])
    args.update(over)
    return lift.from_plan(**args)


def _line_no_types(ir):
    out = []
    for port in [*ir.inputs, *ir.outputs, *(p for n in ir.nodes for p in (*n.inputs, *n.outputs))]:
        for path, _parent, name, prop in check._walk(port.type):
            if name == "line_no":
                out.append((port.name, path, prop.get("type")))
    return out


def test_kind_rules_are_deterministic():
    assert step_kind.select(capability_kind="activity", database="O2C_DB").kind == "data"
    assert step_kind.select(capability_kind="activity", unlinked_system="ERP").kind == "blocked"
    assert step_kind.select(capability_kind="agent", step_type="human_review").kind == "human_review"
    assert step_kind.select(capability_kind="agent").kind == "agent"
    assert step_kind.select(capability_kind="activity").kind == "code"


def test_lift_builds_nodes_edges_systems_and_effects(cat):
    ir = _plan()
    assert [n.kind for n in ir.nodes] == ["data", "data"]
    assert [p.name for p in ir.inputs] == ["delivery_confirmations"]
    assert [p.name for p in ir.outputs] == ["receipt_result"]
    record = ir.node("record_receipt")
    assert record.config["writes"] and record.uses == ["ORDERS_DB.execute"]
    assert ir.systems[0].access_needed == "read_write"
    assert ir.systems[0].business_system == "ERP order management"
    assert ir.node("fetch_context").uses == ["ORDERS_DB.query"]


def test_line_no_is_typed_integer_everywhere(cat):
    discovery.discover("ORDERS_DB")
    ir, diags = check.compile_ir(_plan())
    types = _line_no_types(ir)
    assert types and all(t == "integer" for _, _, t in types), types
    assert {name for name, _, _ in types} == {"delivery_confirmations", "shipment_context"}
    assert any(d.code == "C2" and "line_no typed integer" in d.message for d in diags)
    status = next(p for _, _, n, p in check._walk(ir.node("fetch_context").outputs[0].type)
                  if n == "line_status")
    assert status["enum"] == ["open", "shipped", "delivered", "returned"]
    assert not check.blockers(diags), [d.message for d in check.blockers(diags)]


def test_read_only_access_is_a_blocker(cat):
    from app.db_connections import store

    store.update("ORDERS_DB", {"access": "read_only"})
    discovery.discover("ORDERS_DB")
    _, diags = check.compile_ir(_plan())
    e1 = [d for d in diags if d.code == "E1"]
    assert e1 and e1[0].severity == "blocker" and "read-only" in e1[0].message
    assert "ERP order management" in e1[0].message and "record_receipt" in e1[0].message


def test_shipped_late_is_rejected(cat):
    discovery.discover("ORDERS_DB")
    sql = {"record_receipt": "UPDATE order_lines SET line_status = 'shipped_late' WHERE order_no = :o"}
    _, diags = check.compile_ir(_plan(sql=sql))
    c4 = [d for d in diags if d.code == "C4"]
    assert c4 and "'shipped_late'" in c4[0].message and "one of open|shipped|delivered|returned" in c4[0].message
    contract = copy.deepcopy(_CONTRACT)
    contract["records"]["shipment_context"]["schema"]["properties"]["lines"]["items"]["properties"][
        "line_status"] = {"type": "string", "enum": ["open", "shipped_late"]}
    _, diags = check.compile_ir(_plan(data_contract=contract))
    assert any(d.code == "C4" and "'shipped_late'" in d.message for d in diags)


def _load_plan(path, rows: dict, tables=("uoms", "materials", "terms")):
    """One step that writes several tables which share a ``description`` column."""
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE uoms (uom VARCHAR(3) PRIMARY KEY, description VARCHAR(40) NOT NULL,
                           state VARCHAR(10) CHECK (state IN ('on','off')));
        CREATE TABLE materials (material VARCHAR(18) PRIMARY KEY, description VARCHAR(120) NOT NULL,
                                state VARCHAR(10) CHECK (state IN ('new','released')));
        CREATE TABLE terms (code VARCHAR(4) PRIMARY KEY, description TEXT NOT NULL);
    """)
    con.commit()
    con.close()
    discovery.discover("ORDERS_DB")
    contract = {"records": {"row_sets": {"origin": "run_input", "schema": {
        "type": "object", "properties": copy.deepcopy(rows)}}},
        "bindings": {"write_rows": {"consumes": ["row_sets"], "produces": None}}}
    ir, diags = check.compile_ir(lift.from_plan(
        name="Load master data", data_contract=contract, database_steps={"write_rows": "ORDERS_DB"},
        database_tables={"write_rows": list(tables)},
        capabilities=[{"id": "write_rows", "name": "Write rows", "purpose": "Write the rows.", "kind": "activity"}]))
    return {path: prop for path, _, _, prop in check._walk(ir.inputs[0].type)}, diags


def _rows(*columns):
    return {"type": "array", "items": {"type": "object", "properties": {c: {"type": "string"} for c in columns}}}


def test_each_table_keeps_its_own_column_limits(cat):
    """``uoms.description`` (40) used to limit every ``description`` the step wrote."""
    props, diags = _load_plan(cat["path"], {"master": {"type": "object", "properties": {
        "uoms": _rows("uom", "description", "state"), "materials": _rows("material", "description", "state"),
        "terms": _rows("code", "description")}}})
    assert props["master.uoms[].description"]["maxLength"] == 40
    assert props["master.materials[].description"]["maxLength"] == 120
    assert "maxLength" not in props["master.terms[].description"]
    assert props["master.materials[].description"]["x-catalog"] == "ORDERS_DB/materials.description"
    # The same mix-up gave one table's allowed values to another.
    assert props["master.uoms[].state"]["enum"] == ["on", "off"]
    assert props["master.materials[].state"]["enum"] == ["new", "released"]
    assert not [d for d in diags if d.code == "C4"]


@pytest.mark.parametrize("tables, limit", [(("uoms", "materials"), 120), (("materials", "uoms"), 120),
                                           (("uoms",), 40), (("uoms", "materials", "terms"), None)])
def test_a_column_of_an_unnamed_table_gets_the_widest_limit(cat, tables, limit):
    """Rows that do not say which table they are for: a value any of them holds must pass."""
    props, _ = _load_plan(cat["path"], {"items": _rows("description")}, tables)
    assert props["items[].description"].get("maxLength") == limit


def test_unfed_input_cycle_and_parallel_writers_are_reported(cat):
    contract = copy.deepcopy(_CONTRACT)
    contract["bindings"]["fetch_context"]["consumes"].append("missing_record")
    contract["records"]["missing_record"] = {"origin": "nobody", "schema": {}}
    topology = copy.deepcopy(_TOPOLOGY)
    topology["steps"][1]["next_steps"] = ["fetch_context"]
    for s in topology["steps"]:
        s["parallel_group"] = "g"
    sql = {"fetch_context": "UPDATE order_lines SET line_status = 'shipped' WHERE order_no = :o",
           "record_receipt": "UPDATE order_lines SET line_status = 'delivered' WHERE order_no = :o"}
    _, diags = check.compile_ir(_plan(data_contract=contract, topology=topology, sql=sql))
    codes = {d.code for d in diags}
    assert {"C1", "C5", "E4"} <= codes, [(d.code, d.message) for d in diags]


def test_unlinked_system_blocks_lowering(cat):
    item = PrereqItem(key="erp", category="database", name="ERP", label="ERP", status="pending",
                      used_by=["fetch_context"])
    ir = _plan(prerequisites=[item], database_steps={"record_receipt": "ORDERS_DB"})
    assert ir.node("fetch_context").kind == "blocked"
    with pytest.raises(lower.LoweringError):
        lower.lower(ir)


def test_linker_settles_the_database_item_without_asking(cat, monkeypatch):
    from app.build_prereqs import resolve
    from app.config import settings

    monkeypatch.setattr(settings, "IR_COMPILER", True, raising=False)
    item = PrereqItem(key="erp", category="database", name="erp_order_management", label="ERP order management",
                      tables=["shipments", "order_lines", "customers"], access="read_write")
    resolve.auto_resolve_integrations([item], step_connectors={})
    assert item.status == "database" and item.connection_name == "ORDERS_DB" and item.auto
    assert linking.linked(["ERP order management"]) == {"ERP order management": "ORDERS_DB"}


def test_lowered_plan_validates_and_runs(cat, monkeypatch):
    from app.db_connections import queries
    from app.services.workflow_engine import engine, run_history
    from app.services.workflow_engine.models import WorkflowDefinition
    from app.services.workflow_engine.validation import validate_workflow

    discovery.discover("ORDERS_DB")
    contract = {
        "records": {
            "shipment_request": {"origin": "run_input", "schema": {
                "type": "object", "properties": {"shipment_no": {"type": "string"}}}},
            "shipment": {"origin": "fetch_shipment", "schema": {
                "type": "object", "properties": {"shipment_no": {"type": "string"},
                                                 "status": {"type": "string"}}}}},
        "bindings": {"fetch_shipment": {"consumes": ["shipment_request"], "produces": "shipment"}}}
    ir = lift.from_plan(name="Fetch shipment", capabilities=[
        {"id": "fetch_shipment", "name": "Fetch shipment", "purpose": "Read one shipment.", "kind": "activity"}],
        data_contract=contract, database_steps={"fetch_shipment": "ORDERS_DB"},
        database_tables={"fetch_shipment": ["shipments"]})
    ir, diags = check.compile_ir(ir)
    assert not check.blockers(diags)
    saved = queries.save(name_hint="fetch shipment", connection_name="ORDERS_DB",
                         sql="SELECT shipment_no, status FROM shipments WHERE shipment_no = :shipment_no",
                         returns="one", input_schema={"type": "object", "properties": {
                             "shipment_request": ir.inputs[0].type}},
                         param_map={"shipment_no": "shipment_request.shipment_no"},
                         output_schema={"type": "object", "properties": {"shipment": ir.outputs[0].type}},
                         output_path="shipment", contract_input=True)
    lowered = lower.lower(ir, bindings={"fetch_shipment": {"tool_name": saved["name"]}})
    definition = WorkflowDefinition(**lowered)
    report = validate_workflow(definition)
    assert not [i for i in report.issues if i.severity == "error"], report.issues
    step = definition.steps[0]
    assert step.config["arguments"] == {"shipment_request": "{{shipment_request}}"}
    assert step.config["param_types"]["shipment_request"]["properties"]["shipment_no"]["type"] == "string"

    async def _noop(run):
        return None

    monkeypatch.setattr(engine, "get_workflow", lambda name: definition)
    monkeypatch.setattr(run_history, "record", _noop)
    run = asyncio.run(engine.execute_workflow(definition.name, {"shipment_request": {"shipment_no": "SH-2"}},
                                              wait_for_result=True))
    assert run.status.value == "COMPLETED", (run.result, [r.model_dump() for r in run.step_results])
    out = run.step_results[0].output
    out = out if isinstance(out, dict) else __import__("json").loads(out)
    assert "in_transit" in __import__("json").dumps(out)


def test_condition_branches_and_parallel_groups_are_followed_when_checking_reachability():
    """Found building Receive-and-verify on the dev server: a condition's branches
    (in the topology's config) and a parallel group's members are reached; a step
    nothing leads to is still reported."""
    from types import SimpleNamespace

    caps = [SimpleNamespace(id=i, name=i, purpose=i, kind="activity", inputs=[], outputs=[], depends_on=[],
                            connector_id=None)
            for i in ("fetch", "review", "write", "notice", "orphan", "join")]
    topology = {"entry_step": "fetch", "steps": [
        {"id": "fetch", "type": "tool", "next_steps": ["branch"]},
        {"id": "branch", "type": "condition", "next_steps": [],
         "config": {"true_step": "review", "false_step": "write"}},
        {"id": "review", "type": "tool", "next_steps": ["write"]},
        {"id": "write", "type": "tool", "next_steps": ["join"], "parallel_group": "g"},
        {"id": "notice", "type": "tool", "next_steps": ["join"], "parallel_group": "g"},
        {"id": "orphan", "type": "tool", "next_steps": ["join"], "parallel_group": "alone"},
        {"id": "join", "type": "tool", "next_steps": []},
    ]}
    ir = lift.from_plan(name="wf", capabilities=caps, data_contract=None, topology=topology)
    _, diags = check.compile_ir(ir)
    unreached = sorted(d.node for d in diags if d.code == "C5" and "never reached" in d.message)
    assert unreached == ["orphan"]


# ── E4: what a write step writes (the Receive-and-verify build's false stop) ──

_O2C_TABLES = ["shipments", "shipment_lines", "customer_orders", "customer_order_lines", "customer_receipts",
               "customer_returns", "shipment_errors", "process_events", "carriers"]


def _writer(step_id: str, purpose: str = ""):
    from app.workflow_ir.model import Node

    return Node(id=step_id, kind="data", label=step_id, purpose=purpose,
                config={"entities": list(_O2C_TABLES), "writes": True})


def test_before_its_sql_a_step_writes_the_tables_it_names():
    effects = lift.write_effects(_writer("write_customer_receipts"), "INVOICEDB")
    assert [(e.entity, e.inferred) for e in effects] == [("customer_receipts", True)]
    effects = lift.write_effects(_writer("update_order_lines_status", "Update the customer order lines' status"),
                                 "INVOICEDB")
    assert [e.entity for e in effects] == ["customer_order_lines"]
    # Naming none of them, it may write any planned table.
    assert len(lift.write_effects(_writer("record_everything"), "INVOICEDB")) == len(_O2C_TABLES)


def test_with_its_sql_a_step_writes_exactly_the_sql_tables():
    sql = ("INSERT INTO customer_returns (shipment_id, return_qty) VALUES (:s, :q);\n"
           "UPDATE shipments SET shipment_status = 'delivered' WHERE shipment_id = :s")
    effects = lift.write_effects(_writer("write_customer_receipts"), "INVOICEDB", sql)
    assert [(e.entity, e.action, e.inferred) for e in effects] == [
        ("customer_returns", "insert", False), ("shipments", "update", False)]


def test_parallel_writers_stop_the_build_only_when_their_sql_clashes(cat):
    from app.workflow_ir.model import EffectDecl

    ir = _plan()
    a, b = ir.node("fetch_context"), ir.node("record_receipt")
    for node in (a, b):
        node.parallel_group = "transaction_writes"
    # Guessed tables (every planned table for each step): a warning, not a stop.
    a.effects = [EffectDecl(connection="ORDERS_DB", entity=t, inferred=True) for t in ("receipts", "order_lines")]
    b.effects = [EffectDecl(connection="ORDERS_DB", entity=t, inferred=True) for t in ("receipts", "order_lines")]
    _, diags = check.compile_ir(ir)
    e4 = [d for d in diags if d.code == "E4"]
    assert len(e4) == 1 and e4[0].severity == "warning", [(d.severity, d.message) for d in e4]
    assert "ORDERS_DB/order_lines" in e4[0].message and "ORDERS_DB/receipts" in e4[0].message
    # Different tables known from the SQL: no finding at all.
    a.effects = [EffectDecl(connection="ORDERS_DB", entity="receipts")]
    b.effects = [EffectDecl(connection="ORDERS_DB", entity="order_lines")]
    _, diags = check.compile_ir(ir)
    assert not [d for d in diags if d.code == "E4"]
    # The same table known from both steps' SQL: the build stops.
    b.effects = [EffectDecl(connection="ORDERS_DB", entity="receipts")]
    _, diags = check.compile_ir(ir)
    assert [d.severity for d in diags if d.code == "E4"] == ["error"]


def test_a_step_nothing_leads_to_is_placed_after_what_it_depends_on(cat):
    ir = _plan()
    # The plan draws no path to record_receipt; it depends on fetch_context.
    topology = copy.deepcopy(_TOPOLOGY)
    for s in topology["steps"]:
        s["next_steps"] = []
    ir = _plan(topology=topology)
    ir.entry = "fetch_context"
    ir.edges.append(lift.Edge(source="fetch_context", target="fetch_context", order_only=True))
    ir.node("record_receipt").depends_on = ["fetch_context"]
    _, diags = check.compile_ir(ir)
    c5 = [(d.severity, d.node) for d in diags if d.code == "C5" and d.node == "record_receipt"]
    assert c5 == [("info", "record_receipt")], [(d.code, d.severity, d.message) for d in diags]
    # Depending on nothing that runs, it never runs: a warning.
    ir.node("record_receipt").depends_on = []
    _, diags = check.compile_ir(ir)
    assert [(d.severity, d.node) for d in diags if d.code == "C5" and d.node == "record_receipt"] == [
        ("warning", "record_receipt")]
