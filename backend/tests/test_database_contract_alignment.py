"""The data contract and the run form's example are built from the real database.

* once the steps on the user's database are known, the records they fill or
  read are matched to the tables: fields take the columns' names and types,
  every required field of a filled record has a source that is a real column
  (or is computed), nothing disappears unaccounted for — and when that cannot
  be reached, the original contract is kept with a warning;
* the SQL writer is given the agreed field-to-column sources;
* the run-input design is shown key values that exist with the rows they
  return, and an example whose lookup finds no row is sent back.
"""

import asyncio
import copy
import json

from app.build_prereqs import apply
from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, WorkflowSpec
from app.db_connections import queries
from app.layers.workflow import database_contract_layer as dcl

from tests.test_build_prereqs import vault  # noqa: F401 — fixture
from tests.test_database_contracts_and_scenarios import GOOD_SQL, INPUT, OUTPUT, REQUEST, o2c  # noqa: F401
from tests.test_integrations_and_databases import dbs  # noqa: F401 — fixture


def _d(text):
    return {"description": text}


#: As the contract designs it from the goal, before the database is known.
GUESSED_REQUEST = {"type": "object", "properties": {"order_number": {"type": "string", **_d("Order number")}},
                   "required": ["order_number"]}
GUESSED_ORDER = {"type": "object", "properties": {
    "order_number": {"type": "string", **_d("Order number")},
    "status": {"type": "string", **_d("Order status")},
    "customer_name": {"type": "string", **_d("Customer name")},
    "lines": {"type": "array", **_d("Order lines"), "items": {"type": "object", "properties": {
        "line_id": {"type": "integer", **_d("Line")},
        "item_code": {"type": "string", **_d("Item")},
        "quantity": {"type": "number", **_d("Ordered quantity, units")}},
        "required": ["line_id", "item_code", "quantity"]}}},
    "required": ["order_number", "status", "customer_name", "lines"]}

#: As it should be on the O2C tables.
ALIGNED_REQUEST = {"type": "object", "properties": {"order_no": {"type": "string", **_d("Order number")}},
                   "required": ["order_no"]}
ALIGNED_ORDER = {"type": "object", "properties": {
    "order_no": {"type": "string", **_d("Order number")},
    "order_status": {"type": "string", **_d("Order status")},
    "as_of_date": {"type": "string", "format": "date", **_d("Date of the check")},
    "lines": {"type": "array", **_d("Order lines"), "items": {"type": "object", "properties": {
        "line_no": {"type": "integer", **_d("Line")},
        "item_no": {"type": "string", **_d("Item")},
        "ordered_qty": {"type": "integer", **_d("Ordered quantity, units")}},
        "required": ["line_no", "item_no", "ordered_qty"]}}},
    "required": ["order_no", "order_status", "as_of_date", "lines"]}

GOOD_ANSWER = {
    "records": {"order_request": ALIGNED_REQUEST, "order_data": ALIGNED_ORDER},
    "sources": {"order_request.order_no": "customer_orders.order_no",
                "order_data.order_no": "customer_orders.order_no",
                "order_data.order_status": "customer_orders.order_status",
                "order_data.as_of_date": "computed: CURRENT_DATE",
                "order_data.lines[].line_no": "customer_order_lines.line_no",
                "order_data.lines[].item_no": "customer_order_lines.item_no",
                "order_data.lines[].ordered_qty": "customer_order_lines.ordered_qty"},
    "renamed": {"order_request.order_number": "order_no", "order_data.order_number": "order_no",
                "order_data.status": "order_status", "order_data.lines[].line_id": "lines[].line_no",
                "order_data.lines[].item_code": "lines[].item_no",
                "order_data.lines[].quantity": "lines[].ordered_qty"},
    "dropped": [{"field": "order_data.customer_name", "why": "no customer table"}],
    "reasoning": "matched to customer_orders and customer_order_lines"}

#: Column guessed, a required item field without a source, a field gone unaccounted.
BAD_ANSWER = {
    "records": {"order_data": {**ALIGNED_ORDER, "properties": {
        **ALIGNED_ORDER["properties"], "order_no": {"type": "integer", **_d("Order number")}}}},
    "sources": {"order_data.order_no": "customer_orders.order_no",
                "order_data.order_status": "customer_orders.status",
                "order_data.as_of_date": "computed: CURRENT_DATE",
                "order_data.lines[].item_no": "customer_order_lines.item_no",
                "order_data.lines[].ordered_qty": "customer_order_lines.ordered_qty"},
    "renamed": {}, "dropped": [], "reasoning": "first try"}


def _ctx():
    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal="Check delivery feasibility", workflow_name="o2c", capabilities=[
        CapabilitySpec(id="load_order", name="Load order", purpose="Read the order and its lines",
                       kind="activity"),
        CapabilitySpec(id="check", name="Check feasibility", purpose="Decide if it ships", kind="activity",
                       depends_on=["load_order"])], inventory={"activities": []})
    ctx.workflow_spec.data_contract = {
        "records": {"order_request": {"origin": "run_input", "description": "the order", "schema":
                                      copy.deepcopy(GUESSED_REQUEST)},
                    "order_data": {"origin": "load_order", "description": "the order and lines", "schema":
                                   copy.deepcopy(GUESSED_ORDER)},
                    "feasibility": {"origin": "check", "description": "outcome", "schema": {
                        "type": "object", "properties": {"outcome": {"type": "string", **_d("Outcome")}},
                        "required": ["outcome"]}}},
        "bindings": {"load_order": {"consumes": ["order_request"], "produces": "order_data"},
                     "check": {"consumes": ["order_data"], "produces": "feasibility"}}}
    ctx.metadata[apply.DATABASE_STEPS_KEY] = {"load_order": "O2C_DB"}
    return ctx


def _run(layer, ctx, answers, monkeypatch):
    seen = []
    replies = iter(answers)

    async def decide(client, **kw):
        seen.append(kw["user"])
        return json.dumps(next(replies))
    monkeypatch.setattr("app.core.decision.decide", decide)

    async def nxt(c):
        return c
    return asyncio.run(layer.process(ctx, nxt)), seen


# ── The contract, matched to the tables ────────────────────────────────────


def test_the_records_database_steps_touch_are_matched_to_the_tables(o2c, monkeypatch):  # noqa: F811
    ctx, seen = _run(dcl.DatabaseContractLayer(), _ctx(), [BAD_ANSWER, GOOD_ANSWER], monkeypatch)
    # Shown the tables, the record and who reads it.
    assert "TABLE customer_orders" in seen[0] and "PRODUCED by QUERY step load_order" in seen[0]
    assert "check (Check feasibility" in seen[0]
    # The bad answer was sent back with each problem named.
    repair = seen[1].split("## YOUR PREVIOUS ANSWER", 1)[1]
    assert "customer_orders has no column status" in repair
    assert "'order_data.lines[].line_no' is required but has no source" in repair
    assert "'order_data.order_no' (integer) from customer_orders.order_no" in repair
    # A field lost without a word is put back as optional, not argued over.
    assert "customer_name" not in repair
    records = ctx.workflow_spec.data_contract["records"]
    assert records["order_data"]["schema"]["properties"]["lines"]["items"]["required"] == \
        ["line_no", "item_no", "ordered_qty"]
    assert records["order_request"]["schema"]["required"] == ["order_no"]
    assert records["feasibility"]["schema"]["required"] == ["outcome"]     # not a database record
    assert ctx.metadata[dcl.SOURCES_KEY]["order_data"]["lines[].line_no"] == "customer_order_lines.line_no"
    assert not (ctx.metadata.get("unresolved_postconditions") or {}).get("database_contract")


def test_the_original_contract_is_kept_when_it_cannot_be_matched(o2c, monkeypatch):  # noqa: F811
    ctx, _ = _run(dcl.DatabaseContractLayer(), _ctx(), [BAD_ANSWER] * 3, monkeypatch)
    assert ctx.workflow_spec.data_contract["records"]["order_data"]["schema"] == GUESSED_ORDER
    assert dcl.SOURCES_KEY not in ctx.metadata
    assert any(i["code"] == "database.contract" for i in ctx.metadata["build_issues"])


# ── Agent steps that read the database ─────────────────────────────────────


GUESSED_ASSESSMENT = {"type": "object", "properties": {
    "order_number": {"type": "string", **_d("Order number")},
    "status": {"type": "string", **_d("Order status")},
    "risk_note": {"type": "string", **_d("The agent's view of the delivery risk")}},
    "required": ["order_number", "status", "risk_note"]}
ALIGNED_ASSESSMENT = {"type": "object", "properties": {
    "order_no": {"type": "string", **_d("Order number")},
    "order_status": {"type": "string", **_d("Order status")},
    "risk_note": {"type": "string", **_d("The agent's view of the delivery risk")}},
    "required": ["order_no", "order_status", "risk_note"]}


def _agent_ctx():
    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal="Assess delivery risk", workflow_name="o2c", capabilities=[
        CapabilitySpec(id="assess", name="Assess order", purpose="Look the order up and judge its risk",
                       kind="agent")], inventory={"activities": []})
    ctx.workflow_spec.data_contract = {
        "records": {"order_request": {"origin": "run_input", "description": "the order",
                                      "schema": copy.deepcopy(GUESSED_REQUEST)},
                    "assessment": {"origin": "assess", "description": "the assessment",
                                   "schema": copy.deepcopy(GUESSED_ASSESSMENT)}},
        "bindings": {"assess": {"consumes": ["order_request"], "produces": "assessment"}}}
    ctx.metadata[apply.AGENT_DATABASE_STEPS_KEY] = {"assess": "O2C_DB"}
    return ctx


AGENT_GOOD = {
    "records": {"order_request": ALIGNED_REQUEST, "assessment": ALIGNED_ASSESSMENT},
    # The judgement field needs no source; the table fields have real columns.
    "sources": {"order_request.order_no": "customer_orders.order_no",
                "assessment.order_no": "customer_orders.order_no",
                "assessment.order_status": "customer_orders.order_status"},
    "renamed": {"order_request.order_number": "order_no", "assessment.order_number": "order_no",
                "assessment.status": "order_status"},
    "dropped": [], "reasoning": "r"}
AGENT_BAD = {**AGENT_GOOD, "sources": {**AGENT_GOOD["sources"],
                                       "assessment.order_status": "customer_orders.state"}}


def test_an_agent_step_on_the_database_has_its_records_matched(o2c, monkeypatch):  # noqa: F811
    ctx, seen = _run(dcl.DatabaseContractLayer(), _agent_ctx(), [AGENT_BAD, AGENT_GOOD], monkeypatch)
    assert "assess (Assess order), AGENT step (database tools)" in seen[0]
    assert "PRODUCED by AGENT step assess" in seen[0] and "TABLE customer_orders" in seen[0]
    assert "customer_orders has no column state" in seen[1].split("## YOUR PREVIOUS ANSWER", 1)[1]
    assert ctx.workflow_spec.data_contract["records"]["assessment"]["schema"] == ALIGNED_ASSESSMENT
    assert not (ctx.metadata.get("unresolved_postconditions") or {}).get("database_contract")


def test_the_agent_design_is_told_where_each_field_comes_from(o2c, monkeypatch):  # noqa: F811
    from app.layers.workflow.design_layer import _database_sources

    ctx, _ = _run(dcl.DatabaseContractLayer(), _agent_ctx(), [AGENT_GOOD], monkeypatch)
    text = _database_sources(ctx, "assess")
    assert text.startswith("\n" + dcl.AGENT_INTRO)
    assert "- assessment.order_status ← customer_orders.order_status" in text
    ctx.metadata[apply.AGENT_DATABASE_STEPS_KEY] = {}
    assert _database_sources(ctx, "assess") == ""               # an agent that does not read it


def test_an_agent_on_a_database_that_is_not_connected_is_not_aligned():
    ctx = _agent_ctx()
    ctx.workflow_spec.capabilities[0].kind = "activity"         # no longer an agent step
    assert dcl.database_steps(ctx) == {}
    ctx = _agent_ctx()
    assert dcl.database_steps(ctx) == {"assess": ("O2C_DB", "agent")}


def test_it_runs_only_when_a_step_is_on_the_database():
    ctx = _ctx()
    assert dcl.DatabaseContractLayer().should_run(ctx)
    ctx.metadata[apply.DATABASE_STEPS_KEY] = {}
    assert not dcl.DatabaseContractLayer().should_run(ctx)


def test_field_paths_and_column_types():
    paths = {p: req for p, _, req in dcl.leaves(GUESSED_ORDER)}
    assert paths == {"order_number": True, "status": True, "customer_name": True, "lines[].line_id": True,
                     "lines[].item_code": True, "lines[].quantity": True}
    assert dcl.split_key("order_data.lines[].qty") == ("order_data", "lines[].qty")
    assert dcl.split_key("order_lines[].qty") == ("order_lines", "[].qty")
    assert "number" in dcl.type_problem("integer", "NUMERIC(12,2)")
    assert "string" in dcl.type_problem("number", "VARCHAR(20)")
    assert dcl.type_problem("integer", "BIGINT") is None
    assert dcl.type_problem("string", "INTEGER") is None          # SQL casts; the runtime conforms
    assert dcl.type_problem("string", "TIMESTAMP") is None
    assert dcl.type_problem("number", "point") is None            # not mistaken for int


# ── The SQL writer follows the agreed sources ──────────────────────────────


def test_the_sql_writer_is_given_the_agreed_sources(o2c, monkeypatch):  # noqa: F811
    from app.layers.workflow.database_layer import DatabaseQueryLayer

    ctx = _ctx()
    ctx.workflow_spec.data_contract["records"]["order_request"]["schema"] = REQUEST
    ctx.workflow_spec.data_contract["records"]["order_data"]["schema"] = OUTPUT["properties"]["order_data"]
    ctx.metadata[dcl.SOURCES_KEY] = {"order_data": {"lines[].line_id": "customer_order_lines.line_no"},
                                     "order_request": {"order_no": "customer_orders.order_no"}}
    answer = {"sql": GOOD_SQL, "returns": "one", "output_path": "order_data",
              "param_map": {"order_no": "order_request.order_no"}, "description": "The order"}
    ctx, seen = _run(DatabaseQueryLayer(), ctx, [answer], monkeypatch)
    assert "FIELD SOURCES" in seen[0]
    assert "- order_data.lines[].line_id ← customer_order_lines.line_no" in seen[0]
    assert "- order_request.order_no ← customer_orders.order_no" in seen[0]
    assert ctx.metadata["activity_bindings"]["load_order"]


# ── The run form's example is a record that exists ─────────────────────────


def test_the_example_is_built_from_records_that_exist(o2c, monkeypatch):  # noqa: F811
    from app.layers.workflow.input_schema_layer import DATABASE_KEY, InputSchemaLayer

    q = queries.save(name_hint="Load order", connection_name="O2C_DB", sql=GOOD_SQL,
                     input_schema=INPUT, output_schema=OUTPUT, returns="one",
                     param_map={"order_no": "order_request.order_no"}, output_path="order_data",
                     contract_input=True)
    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal="Check orders", workflow_name="o2c", capabilities=[
        CapabilitySpec(id="load_order", name="Load order", purpose="Read the order", kind="activity")],
        inventory={"activities": [queries.catalogue_entry(q)]})
    ctx.workflow_spec.dag = {"entry_step": "load_order", "steps": [
        {"id": "load_order", "type": "tool", "next_steps": [], "description": "Read the order",
         "config": {"tool_name": q["name"], "arguments": {"order_request": "{{order_request}}"}}}],
        "input_schema": [{"name": "order_request", "type": "object", "required": True, "schema": REQUEST}]}
    ctx.metadata["database_query_bindings"] = {"load_order": q["name"]}

    def answer(order_no):
        return {"input_schema": [{"name": "order_request", "type": "object", "required": True,
                                  "label": "Order", "description": "The order to check", "schema": REQUEST}],
                "example_payload": {"order_request": {"order_no": order_no}}, "reasoning": "r"}
    ctx, seen = _run(InputSchemaLayer(), ctx, [answer("SO-261211"), answer("SO-260902")], monkeypatch)
    assert "EXAMPLE RULES" in seen[0] and "SO-260901" in seen[0] and "TABLE customer_orders" in seen[0]
    assert "the example run input" in seen[1] and "finds no row" in seen[1] and "SO-261211" in seen[1]
    field = ctx.workflow_spec.dag["input_schema"][0]
    assert field["example"] == {"order_no": "SO-260902"}
    assert ctx.metadata[DATABASE_KEY]["queries"][0]["sources"] == {"order_no": "order_request.order_no"}


def test_without_database_steps_the_run_input_prompt_is_unchanged(monkeypatch):
    from app.layers.workflow.input_schema_layer import DATABASE_KEY, InputSchemaLayer

    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal="g", workflow_name="w", capabilities=[], inventory={"activities": []})
    ctx.workflow_spec.dag = {"entry_step": "a", "steps": [
        {"id": "a", "type": "agent", "next_steps": [], "config": {"input": "{{topic}}"}}],
        "input_schema": [{"name": "topic", "type": "string", "required": True}]}
    answer = {"input_schema": [{"name": "topic", "type": "string", "required": True,
                                "description": "Topic", "example": "tides"}],
              "example_payload": {"topic": "tides"}, "reasoning": "r"}
    ctx, seen = _run(InputSchemaLayer(), ctx, [answer], monkeypatch)
    assert "DATABASE" not in seen[0] and DATABASE_KEY not in ctx.metadata


def test_sources_written_loosely_are_normalised():
    assert dcl.normalise_source("order_id -> customer_orders") == "customer_orders.order_id"
    assert dcl.normalise_source("customer_orders(order_no)") == "customer_orders.order_no"
    assert dcl.normalise_source("customer_orders.order_no (joined on order_id)") == "customer_orders.order_no"
    assert dcl.normalise_source("public.shipments.shipment_no") == "public.shipments.shipment_no"
    assert dcl.normalise_source("computed: qty * price") == "computed: qty * price"
    assert dcl.normalise_source("l.qty * l.unit_price") == "l.qty * l.unit_price"


def test_a_lost_field_is_put_back_as_optional():
    original = {"type": "object", "properties": {"a": {"type": "string"}, "lines": {
        "type": "array", "items": {"type": "object", "properties": {"x": {"type": "integer"},
                                                                     "y": {"type": "string"}}}}},
        "required": ["a"]}
    revised = {"type": "object", "properties": {"lines": {"type": "array", "items": {
        "type": "object", "properties": {"x": {"type": "integer"}}}}}, "required": []}
    assert dcl.restore_lost(original, revised, ["a"]) == ["lines[].y"]
    assert revised["properties"]["lines"]["items"]["properties"]["y"] == {"type": "string"}
    assert "a" not in revised["properties"]


def test_a_repair_that_answers_for_one_record_keeps_the_others(o2c, monkeypatch):  # noqa: F811
    # The first answer gets order_request right and order_data wrong; the repair
    # sends only order_data.
    first = {**GOOD_ANSWER, "sources": {**GOOD_ANSWER["sources"],
                                        "order_data.order_status": "customer_orders.status"}}
    repair = {"records": {"order_data": ALIGNED_ORDER},
              "sources": {k: v for k, v in GOOD_ANSWER["sources"].items() if k.startswith("order_data.")},
              "renamed": {k: v for k, v in GOOD_ANSWER["renamed"].items() if k.startswith("order_data.")},
              "dropped": GOOD_ANSWER["dropped"], "reasoning": "fixed order_data"}
    ctx, _ = _run(dcl.DatabaseContractLayer(), _ctx(), [first, repair], monkeypatch)
    assert not (ctx.metadata.get("unresolved_postconditions") or {}).get("database_contract")
    records = ctx.workflow_spec.data_contract["records"]
    assert records["order_request"]["schema"]["required"] == ["order_no"]
    assert ctx.metadata[dcl.SOURCES_KEY]["order_request"]["order_no"] == "customer_orders.order_no"
