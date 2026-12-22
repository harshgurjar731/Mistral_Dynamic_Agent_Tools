"""Database steps are held to the data contract, and test scenarios use the database.

* the SQL a database step runs is checked by the database itself — reads with
  real key values, the returned row against the output record (nested lists
  included); writes in a transaction that is rolled back;
* the schema is re-read when its snapshot is stale, and the tables a step names
  are listed first;
* scenario design sees values that exist, a scenario with an invented key is
  sent back, and the run form's example becomes a scenario that works;
* an activity built for another plan's record is never reused, and a list's
  items are compared at plan time — the ``order_id`` / ``line_id`` error.
"""

import asyncio
import json
import sqlite3

import pytest

from app.build_prereqs import apply
from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, WorkflowSpec
from app.db_connections import engines, queries, scenario_data, store

from tests.test_build_prereqs import vault  # noqa: F401 — fixture
from tests.test_gateway import gw  # noqa: F401 — fixture
from tests.test_integrations_and_databases import dbs  # noqa: F401 — fixture

LINE = {"type": "object", "properties": {
    "line_id": {"type": "integer", "description": "Line number"},
    "item_id": {"type": "string", "description": "Item"},
    "qty": {"type": "integer", "description": "Ordered quantity"}},
    "required": ["line_id", "item_id", "qty"]}
ORDER = {"type": "object", "properties": {
    "order_id": {"type": "integer", "description": "Order key"},
    "order_no": {"type": "string", "description": "Order number"},
    "as_of_date": {"type": "string", "description": "Date of the check"},
    "lines": {"type": "array", "items": LINE, "description": "Order lines"}},
    "required": ["order_id", "order_no", "as_of_date", "lines"]}
REQUEST = {"type": "object", "properties": {"order_no": {"type": "string", "description": "Order number"}},
           "required": ["order_no"]}
OUTPUT = {"type": "object", "properties": {"order_data": ORDER}, "required": ["order_data"]}
INPUT = {"type": "object", "properties": {"order_request": REQUEST}, "required": ["order_request"]}

_LINES = ("(SELECT json_group_array(json_object({keys})) FROM customer_order_lines l "
          "WHERE l.order_id = o.order_id)")
GOOD_SQL = ("SELECT o.order_id AS order_id, o.order_no AS order_no, date('now') AS as_of_date, "
            + _LINES.format(keys="'line_id', l.line_no, 'item_id', l.item_no, 'qty', l.ordered_qty")
            + " AS lines FROM customer_orders o WHERE o.order_no = :order_no")
#: Table column names where the record has its own (the reported failure).
TABLE_NAMES_SQL = ("SELECT o.order_no, o.order_status, "
                   + _LINES.format(keys="'line_no', l.line_no, 'item_id', l.item_no, 'qty', l.ordered_qty")
                   + " AS lines FROM customer_orders o WHERE o.order_no = :order_no")
#: Top level right, nested list items still in the table's names.
NESTED_SQL = GOOD_SQL.replace("'line_id', l.line_no", "'line_no', l.line_no")


@pytest.fixture
def o2c(dbs, tmp_path):  # noqa: F811
    path = tmp_path / "o2c.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE customer_orders (order_id INTEGER PRIMARY KEY, order_no TEXT NOT NULL,
                                      order_status TEXT NOT NULL);
        CREATE TABLE customer_order_lines (order_id INTEGER NOT NULL, line_no INTEGER NOT NULL,
                                           item_no TEXT NOT NULL, ordered_qty INTEGER NOT NULL);
        INSERT INTO customer_orders VALUES (1, 'SO-260901', 'received'), (2, 'SO-260902', 'received');
        INSERT INTO customer_order_lines VALUES (1, 1, 'GEN-1', 2), (1, 2, 'GEN-2', 1), (2, 1, 'GEN-3', 5);
    """)
    con.commit()
    con.close()
    store.create({"name": "O2C_DB", "engine": "sqlite", "database": str(path), "access": "read_write"})
    return str(path)


def _url():
    return store.url_for("O2C_DB", consumer="test")


def _draft(sql):
    return {"sql": sql, "connection_name": "O2C_DB", "returns": "one", "output_path": "order_data",
            "output_schema": OUTPUT, "param_map": {"order_no": "order_request.order_no"}}


# ── The database checks the statement (fix 2) ──────────────────────────────


def test_a_trial_is_rolled_back_and_errors_are_told_apart(o2c):
    result = engines.trial(_url(), "UPDATE customer_orders SET order_status = 'x'")
    assert result["rows_affected"] == 2 and result["rolled_back"]
    rows = engines.run(_url(), "SELECT DISTINCT order_status FROM customer_orders")["rows"]
    assert rows == [{"order_status": "received"}], "nothing a trial does is kept"
    assert engines.schema_error("Database error: no such column: statuz")
    assert not engines.schema_error("Database error: NOT NULL constraint failed: customer_orders.order_no")


def test_a_write_is_tried_and_only_a_faulty_statement_is_refused(o2c):
    from app.layers.workflow.database_layer import _check_statement

    tables = store.table_columns("O2C_DB")
    wrong = {**_draft("UPDATE customer_orders SET statuz = :s WHERE order_no = :order_no"),
             "output_path": ""}
    problems, tested = _check_statement(wrong, "write", _url(), "", tables)
    assert problems and "statuz" in problems[0] and not tested
    # NULL placeholders break a NOT NULL constraint: the statement itself resolved.
    insert = {**_draft("INSERT INTO customer_orders (order_no, order_status) VALUES (:order_no, :s)"),
              "output_path": ""}
    assert _check_statement(insert, "write", _url(), "", tables) == ([], False)
    count = engines.run(_url(), "SELECT count(*) AS n FROM customer_orders")["rows"][0]["n"]
    assert count == 2


# ── The returned row is the contract's record (the reported failure) ──────


def test_real_key_values_are_found_and_the_row_is_checked_against_the_record(o2c):
    tables = store.table_columns("O2C_DB")
    assert queries.param_columns(GOOD_SQL, tables) == {"order_no": ("customer_orders", "order_no")}
    found = queries.sample_inputs(_draft(GOOD_SQL), _url(), tables=tables)
    assert {f["params"]["order_no"] for f in found} == {"SO-260901", "SO-260902"}
    assert queries.output_problems(_draft(GOOD_SQL), found[0]["data"]) == []

    # Table names instead of the record's: caught from the column names alone.
    columns = engines.trial(_url(), TABLE_NAMES_SQL, {"order_no": None})["columns"]
    problems = queries.column_problems(_draft(TABLE_NAMES_SQL), columns)
    assert problems and "order_id" in problems[0] and "as_of_date" in problems[0]
    # Right at the top, wrong inside the list: caught on a real row.
    nested = queries.sample_inputs(_draft(NESTED_SQL), _url(), tables=tables, want=1)
    problems = queries.output_problems(_draft(NESTED_SQL), nested[0]["data"])
    assert any("line_id" in p for p in problems)


def test_a_saved_query_that_returns_another_shape_fails_at_its_own_step(o2c):
    q = queries.save(name_hint="Load order", connection_name="O2C_DB", sql=NESTED_SQL,
                     input_schema=INPUT, output_schema=OUTPUT, returns="one",
                     param_map={"order_no": "order_request.order_no"}, output_path="order_data",
                     contract_input=True)
    out = json.loads(queries.execute(q["name"], {"order_request": {"order_no": "SO-260901"}}))
    assert out["status"] == "error" and out["error_type"] == "output_contract_error"
    assert q["name"] in out["message"] and "line_id" in out["message"]
    good = queries.save(name_hint="Load order", connection_name="O2C_DB", sql=GOOD_SQL,
                        input_schema=INPUT, output_schema=OUTPUT, returns="one",
                        param_map={"order_no": "order_request.order_no"}, output_path="order_data",
                        contract_input=True)
    out = json.loads(queries.execute(good["name"], {"order_request": {"order_no": "SO-260902"}}))
    assert out["status"] == "success" and out["data"]["order_data"]["order_no"] == "SO-260902"


def test_the_query_writer_is_sent_back_until_the_row_fits_the_record(o2c, monkeypatch):
    from app.layers.workflow.database_layer import DatabaseQueryLayer

    answers = iter([{"sql": sql, "returns": "one", "output_path": "order_data",
                     "param_map": {"order_no": "order_request.order_no"}, "description": "The order"}
                    for sql in (TABLE_NAMES_SQL, NESTED_SQL, GOOD_SQL)])
    seen = []

    async def decide(client, **kw):
        seen.append(kw["user"])
        return json.dumps(next(answers))
    monkeypatch.setattr("app.core.decision.decide", decide)

    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal="g", workflow_name="o2c", capabilities=[
        CapabilitySpec(id="load_order", name="Load order", purpose="Read the order to check",
                       kind="activity")], inventory={"activities": []})
    ctx.workflow_spec.data_contract = {
        "records": {"order_request": {"origin": "run_input", "schema": REQUEST},
                    "order_data": {"origin": "load_order", "schema": ORDER}},
        "bindings": {"load_order": {"consumes": ["order_request"], "produces": "order_data"}}}
    ctx.metadata[apply.DATABASE_STEPS_KEY] = {"load_order": "O2C_DB"}
    ctx.metadata[apply.DATABASE_TABLES_KEY] = {"load_order": ["customer_order_lines"]}

    async def nxt(c):
        return c
    ctx = asyncio.run(DatabaseQueryLayer().process(ctx, nxt))
    # The step's named table comes first; every required field is listed by path.
    schema_part = seen[0].split("SCHEMA:\n", 1)[1]
    assert schema_part.startswith("TABLE customer_order_lines")
    assert "- order_data.lines[].line_id" in seen[0]
    assert "order_id" in seen[1].split("PROBLEM:", 1)[1]
    assert "line_id" in seen[2].split("PROBLEM:", 1)[1]
    name = ctx.metadata["activity_bindings"]["load_order"]
    assert queries.get(name)["sql"] == GOOD_SQL


# ── A stale schema is re-read (fix 4) ──────────────────────────────────────


def test_a_stale_schema_snapshot_is_re_read(o2c):
    con = sqlite3.connect(o2c)
    con.execute("CREATE TABLE shipments (shipment_id INTEGER PRIMARY KEY, order_id INTEGER)")
    con.commit()
    con.close()
    assert store.ensure_fresh("O2C_DB", max_age_minutes=60)["refreshed"] is False
    assert "shipments" not in store.table_columns("O2C_DB")
    assert store.ensure_fresh("O2C_DB", max_age_minutes=0)["refreshed"] is True
    assert store.table_columns("O2C_DB")["shipments"] == ["shipment_id", "order_id"]
    assert store.ensure_fresh("NO_SUCH_DB")["refreshed"] is False      # never raises


# ── Scenarios use the database (fix 1) ─────────────────────────────────────


def _workflow(query_name):
    from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep

    return WorkflowDefinition(name="o2c", entry_step="load_order", steps=[
        WorkflowStep(id="load_order", type=StepType.TOOL, next_steps=[],
                     config={"tool_name": query_name,
                             "arguments": {"order_request": "{{order_request}}"}})],
        input_schema=[{"name": "order_request", "type": "object", "required": True, "schema": REQUEST,
                       "example": {"order_no": "SO-999999"}}])


def _good_query():
    return queries.save(name_hint="Load order", connection_name="O2C_DB", sql=GOOD_SQL,
                        input_schema=INPUT, output_schema=OUTPUT, returns="one",
                        param_map={"order_no": "order_request.order_no"}, output_path="order_data",
                        contract_input=True)


def test_scenarios_are_shown_values_that_exist_and_invented_keys_are_caught(o2c):
    definition = _workflow(_good_query()["name"])
    data = scenario_data.context_for(definition)
    q = data["queries"][0]
    assert q["sources"] == {"order_no": "order_request.order_no"}
    assert {"order_request.order_no": "SO-260901"} in [c["input"] for c in q["candidates"]]
    text = scenario_data.block(data)
    assert "SO-260901" in text and "TABLE customer_orders" in text and "never an invented" in text
    invented = {"name": "New order", "input": {"order_request": {"order_no": "SO-261211"}}}
    real = {"name": "Known order", "input": {"order_request": {"order_no": "SO-260902"}}}
    problems = scenario_data.scenario_problems([invented, real], data)
    assert len(problems) == 1 and "SO-261211" in problems[0] and "SO-260901" in problems[0]


def test_scenario_design_is_sent_back_and_the_example_follows(o2c, monkeypatch):
    from app.config import settings
    from app.layers.workflow import verify_layers as vl
    from app.services.workflow_engine import engine

    # The designer that writes inputs directly (plan checks off); with IR_COMPILER
    # on, scenarios are conditions on real rows (tests/test_grounded_scenarios.py).
    monkeypatch.setattr(settings, "IR_COMPILER", False, raising=False)

    definition = _workflow(_good_query()["name"])
    spec = WorkflowSpec(goal="Check orders", workflow_name="o2c")
    spec.definition = definition
    ctx = PipelineContext(query="q", client=object(), workflow_spec=spec)

    def scenarios(order_no):
        return json.dumps({"scenarios": [{"name": "Typical", "description": "d",
                                          "input": {"order_request": {"order_no": order_no}},
                                          "expect": []}], "reasoning": "r"})
    answers = iter([scenarios("SO-261211"), scenarios("SO-260901")])
    prompts = []

    async def decide(client, **kw):
        prompts.append(kw["user"])
        return next(answers)
    monkeypatch.setattr("app.core.decision.decide", decide)
    saved = []
    monkeypatch.setattr(engine, "save_workflow", lambda d: saved.append(d.name) or d.name)

    async def nxt(c):
        return c
    ctx = asyncio.run(vl.ScenarioDesignLayer().process(ctx, nxt))
    assert "SO-260902" in prompts[0], "the designer is shown real values"
    assert "finds no row" in prompts[1] and "SO-261211" in prompts[1]
    assert ctx.metadata[vl.SCENARIOS_KEY][0]["input"] == {"order_request": {"order_no": "SO-260901"}}
    assert definition.input_schema[0]["example"] == {"order_no": "SO-260901"} and saved == ["o2c"]


# ── Activities: reuse and plan-time checks (the pasted error) ─────────────


#: What the step is given (this plan's record) and what an old activity requires.
GIVEN = {"type": "object", "properties": {
    "order_no": {"type": "string"}, "order_type": {"type": "string"},
    "lines": {"type": "array", "items": {"type": "object", "properties": {
        "line_no": {"type": "integer"}, "item_id": {"type": "string"}},
        "required": ["line_no", "item_id"]}}},
    "required": ["order_no", "order_type", "lines"]}
REQUIRED_BY_OLD = {"type": "object", "properties": {
    "order_id": {"type": "string"}, "order_no": {"type": "string"}, "order_type": {"type": "string"},
    "current_date": {"type": "string"},
    "lines": {"type": "array", "items": {"type": "object", "properties": {
        "line_id": {"type": "integer"}, "line_no": {"type": "integer"}, "item_id": {"type": "string"}},
        "required": ["line_id", "item_id"]}}},
    "required": ["order_id", "order_no", "order_type", "current_date", "lines"]}


def test_an_activity_built_for_another_record_is_not_reused():
    from app.layers.codegen.layers import contract_misfit

    contract = {"input_schema": {"type": "object", "properties": {"order_data": GIVEN}},
                "output_schema": {}}
    old = {"schema": {"function": {"parameters": {"type": "object",
                                                  "properties": {"order_data": REQUIRED_BY_OLD},
                                                  "required": ["order_data"]}}}}
    problems = " ".join(contract_misfit(contract, old))
    assert "order_id" in problems and "current_date" in problems and "line_id" in problems
    fits = {"schema": {"function": {"parameters": {"type": "object",
                                                   "properties": {"order_data": GIVEN},
                                                   "required": ["order_data"]}}}}
    assert contract_misfit(contract, fits) == []


def test_list_items_are_compared_at_plan_time():
    from app.services.workflow_engine.argument_shapes import check_argument_shapes

    definition = {"steps": [
        {"id": "load", "type": "agent", "config": {"output_schema": {
            "type": "object", "properties": {"order_data": GIVEN}}}},
        {"id": "confirm", "type": "tool", "config": {
            "tool_name": "confirm_delivery_feasibility",
            "arguments": {"order_data": "{{step_load_output.order_data}}"}}}]}
    old_only_in_lines = {**GIVEN, "properties": {**GIVEN["properties"],
                                                 "lines": REQUIRED_BY_OLD["properties"]["lines"]}}
    catalog = {"confirm_delivery_feasibility": {"input": {
        "type": "object", "properties": {"order_data": old_only_in_lines}, "required": ["order_data"]}}}
    issues = check_argument_shapes(definition, catalog)
    assert any("order_data.lines[]" in i["field"] and "line_id" in i["message"] for i in issues)


# ── Probes for writes that cannot simply be repeated (E2) ─────────────────


INSERT_SQL = "INSERT INTO customer_orders (order_no, order_status) VALUES (:order_no, 'received')"
PROBE = "SELECT 1 FROM customer_orders WHERE order_no = :order_no"


def test_a_write_that_cannot_be_repeated_gets_a_checked_probe(o2c):
    from app.layers.workflow.database_layer import _probe_for

    info = {"engine_key": "sqlite", "schema_name": ""}
    tables = store.table_columns("O2C_DB")
    pm = {"order_no": "order_request.order_no"}
    assert _probe_for("O2C_DB", INSERT_SQL, PROBE, pm, _url(), info, tables) == (PROBE, [])
    # Needed, missing, wrong.
    assert "needs a probe" in _probe_for("O2C_DB", INSERT_SQL, None, pm, _url(), info, tables)[1][0]
    assert "one SELECT" in _probe_for("O2C_DB", INSERT_SQL, "DELETE FROM customer_orders", pm, _url(), info,
                                      tables)[1][0]
    assert ":shipment_no" in _probe_for("O2C_DB", INSERT_SQL, PROBE.replace("order_no =", "x =").replace(
        ":order_no", ":shipment_no"), pm, _url(), info, tables)[1][0]
    assert "does not run" in _probe_for("O2C_DB", INSERT_SQL, PROBE.replace("order_no =", "statuz ="), pm, _url(),
                                        info, tables)[1][0]
    # A write that changes nothing when repeated needs none.
    natural = "UPDATE customer_orders SET order_status = 'shipped' WHERE order_no = :order_no"
    assert _probe_for("O2C_DB", natural, None, pm, _url(), info, tables) == ("", [])


def test_the_probe_is_stored_on_the_gateway_operation(gw):
    from app.gateway import operations
    from app.layers.workflow.database_layer import _save_probe
    from tests.test_gateway import _connect

    _connect(gw["path"])
    sql = "INSERT INTO receipts (shipment_no, received_by) VALUES (:shipment_no, :by)"
    probe = "SELECT 1 FROM receipts WHERE shipment_no = :shipment_no"
    q = queries.save(name_hint="record receipt", connection_name="orders db", sql=sql)
    _save_probe("orders db", q["name"], probe)
    op = operations.resolve(q["name"])
    assert op is not None, q["name"]
    assert op.probe == probe and op.idempotency == "ledger"
