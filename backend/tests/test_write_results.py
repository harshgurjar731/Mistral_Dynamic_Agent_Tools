"""What a database write returns is what later steps are built for.

A write gives back its row counts (or its RETURNING columns), whatever record the
data contract promised for it before the SQL existed. The record is corrected when
the statement is written — before the steps that read it are built or tested.
"""

import asyncio
import copy
import json

import jsonschema
import pytest

from app.build_prereqs import apply
from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, WorkflowSpec
from app.db_connections import queries
from app.layers.workflow.data_contract_layer import check_contract, input_schema_for, record_schema
from app.layers.workflow.database_layer import DatabaseQueryLayer
from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY, slices
from app.services.workflow_engine.conform import argument_problems
from tests.test_build_prereqs import vault  # noqa: F401 — fixture
from tests.test_gateway import _connect, gw, run_ctx  # noqa: F401 — fixture


def _record(**fields):
    return {"type": "object", "required": list(fields),
            "properties": {k: {"type": t, "description": k} for k, t in fields.items()}}


ROWS = _record(run_id="string", shipment_no="string", received_by="string")
#: What the contract promised before the SQL was written (the reported failure).
PROMISED = _record(run_id="string", committed="boolean", transaction_id="string")
REPORT = _record(run_id="string", rows_added="integer")
PATHS = {"no": "rows.shipment_no", "by": "rows.received_by"}
INSERT = "INSERT INTO receipts (shipment_no, received_by) VALUES (:no, :by)"
UPDATE = "UPDATE shipments SET status = 'delivered' WHERE shipment_no = :no"
PROBE = "SELECT 1 FROM receipts WHERE shipment_no = :no"
ARGS = {"rows": {"run_id": "R1", "shipment_no": "SH-1", "received_by": "dock"}}


def _answer(sql, **over):
    return {"sql": sql, "mode": "write", "returns": "one", "output_path": "write_result", "param_map": PATHS,
            "description": "Write", "probe": PROBE, **over}


def _plan(monkeypatch, answers: dict, promised=PROMISED, middle: bool = False):
    """Plan write → (second write →) report. ``answers``: step name → its answers in turn."""
    caps = [CapabilitySpec(id="write", name="Write rows", purpose="Store the rows", kind="activity")]
    bindings = {"write": {"consumes": ["rows"], "produces": "write_result"}}
    records = {"rows": {"origin": "run_input", "schema": copy.deepcopy(ROWS)},
               "write_result": {"origin": "write", "schema": copy.deepcopy(promised)}}
    steps, last = {"write": "ORDERS_DB"}, "write"
    if middle:
        caps.append(CapabilitySpec(id="close", name="Close shipment", purpose="Close it", kind="activity",
                                   depends_on=["write"]))
        bindings["close"] = {"consumes": ["rows", "write_result"], "produces": "close_result"}
        records["close_result"] = {"origin": "close", "schema": copy.deepcopy(promised)}
        steps["close"], last = "ORDERS_DB", "close"
    caps.append(CapabilitySpec(id="report", name="Report", purpose="Count the rows", kind="activity",
                               depends_on=[last]))
    bindings["report"] = {"consumes": ["write_result"], "produces": "report"}
    records["report"] = {"origin": "report", "schema": copy.deepcopy(REPORT)}
    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal="g", workflow_name="load", capabilities=caps,
                                     inventory={"activities": []})
    ctx.workflow_spec.data_contract = {"records": records, "bindings": bindings}
    ctx.metadata[apply.DATABASE_STEPS_KEY] = steps
    ctx.metadata[SCENARIO_BLUEPRINT_KEY] = [{"name": "typical", "covers": [], "records": {
        "rows": ARGS["rows"], "write_result": {"run_id": "R1", "committed": True, "transaction_id": "T"},
        "report": {"run_id": "R1", "rows_added": 1}}}]
    asked = []

    async def decide(client, **kw):
        step = next(n for n in answers if f"STEP: {n}\n" in kw["user"])
        asked.append((step, kw["user"]))
        return json.dumps(answers[step].pop(0))
    monkeypatch.setattr("app.core.decision.decide", decide)

    async def nxt(c):
        return c
    ctx = asyncio.run(DatabaseQueryLayer().process(ctx, nxt))
    assert "write" in ctx.metadata.get("activity_bindings", {}), ctx.metadata.get("build_issues")
    return ctx, asked


def _execute(ctx, step, args):
    out = json.loads(queries.execute(ctx.metadata["activity_bindings"][step], args, run_ctx(step_id=step)))
    assert out["status"] == "success", out
    return out["data"]


@pytest.mark.parametrize("sql", [INSERT, f"{INSERT};\n{UPDATE}", f"{INSERT} RETURNING receipt_id;\n{UPDATE}"])
def test_the_record_becomes_what_the_write_returns(gw, monkeypatch, sql):  # noqa: F811
    _connect(gw["path"])
    # The writer's own path is wrong: a write's counts always go under the record's name.
    ctx, _ = _plan(monkeypatch, {"Write rows": [_answer(sql, output_path="write_result.counts")]})
    spec = ctx.workflow_spec
    data = _execute(ctx, "write", ARGS)
    schema = record_schema(spec, "write_result")
    jsonschema.Draft202012Validator(schema).validate(data["write_result"])
    assert set(schema["properties"]) == set(data["write_result"]), "nothing promised that does not come"
    assert check_contract(spec.data_contract, spec.capabilities) == []
    # The step that reads it accepts it, and is given what was written: the run id is only there.
    taken = input_schema_for(spec, "report")
    assert set(taken["properties"]) == {"write_result", "rows"}
    assert argument_problems({**data, **ARGS}, taken) == []
    q = queries.get(ctx.metadata["activity_bindings"]["write"])
    assert q["output_schema"]["properties"]["write_result"] == schema
    # An example run holding the promised record would fail correct code.
    assert slices(spec, "report", ctx.metadata[SCENARIO_BLUEPRINT_KEY]) == []
    assert ctx.metadata[SCENARIO_BLUEPRINT_KEY][0]["records"] == {"rows": ARGS["rows"]}


def test_a_write_set_names_the_table_of_each_count(gw, monkeypatch):  # noqa: F811
    _connect(gw["path"])
    ctx, _ = _plan(monkeypatch, {"Write rows": [_answer(f"{INSERT} RETURNING receipt_id;\n{UPDATE}")]})
    result = _execute(ctx, "write", ARGS)["write_result"]
    assert [(s["table"], s["rows_affected"]) for s in result["statements"]] == [("receipts", 1), ("shipments", 1)]
    item = record_schema(ctx.workflow_spec, "write_result")["properties"]["statements"]["items"]
    assert "receipt_id" in item["properties"]["returning"]["items"]["properties"]


def test_a_second_database_step_is_written_for_the_first_ones_real_result(gw, monkeypatch):  # noqa: F811
    _connect(gw["path"])
    ctx, asked = _plan(monkeypatch, middle=True, answers={
        "Write rows": [_answer(f"{INSERT};\n{UPDATE}")],
        "Close shipment": [_answer("UPDATE shipments SET status = 'closed' WHERE shipment_no = :no", probe=None,
                                   output_path="close_result", param_map={"no": "rows.shipment_no"})]})
    prompt = next(user for step, user in asked if step == "Close shipment")
    assert '"rows_affected"' in prompt and "transaction_id" not in prompt.split("OUTPUT (what")[0]
    first = _execute(ctx, "write", ARGS)
    assert _execute(ctx, "close", {**ARGS, **first}) == {"close_result": {"rows_affected": 1}}


def test_a_write_that_returns_its_row_keeps_the_record(gw, monkeypatch):  # noqa: F811
    _connect(gw["path"])
    promised = _record(receipt_id="integer", shipment_no="string")
    short, full = f"{INSERT} RETURNING shipment_no", f"{INSERT} RETURNING receipt_id, shipment_no"
    ctx, asked = _plan(monkeypatch, {"Write rows": [_answer(short), _answer(full)]}, promised=promised)
    assert "receipt_id" in asked[1][1].split("PROBLEM:", 1)[1], "a column the record needs was not returned"
    assert record_schema(ctx.workflow_spec, "write_result") == promised
    assert input_schema_for(ctx.workflow_spec, "report")["required"] == ["write_result"]
    assert _execute(ctx, "write", ARGS)["write_result"]["shipment_no"] == "SH-1"


def test_an_example_run_that_fits_is_kept(gw, monkeypatch):  # noqa: F811
    from app.layers.workflow.database_layer import settle_write_record

    _connect(gw["path"])
    ctx, _ = _plan(monkeypatch, {"Write rows": [_answer(INSERT)]})
    runs = [{"name": "a", "records": {"rows": ARGS["rows"], "write_result": {"rows_affected": 1},
                                      "report": {"run_id": "R1", "rows_added": 1}}}]
    ctx.metadata[SCENARIO_BLUEPRINT_KEY] = copy.deepcopy(runs)
    settle_write_record(ctx, "write", record_schema(ctx.workflow_spec, "write_result"))
    assert ctx.metadata[SCENARIO_BLUEPRINT_KEY] == runs


def test_the_same_sql_for_another_record_is_not_reused(gw):  # noqa: F811
    """A re-planned workflow must not get back the query saved for its old contract."""
    _connect(gw["path"])

    def save(rows):
        return queries.save(name_hint="Write rows", connection_name="ORDERS_DB", sql=INSERT, contract_input=True,
                            input_schema={"type": "object", "properties": {"rows": rows}, "required": ["rows"]},
                            param_map=PATHS)
    first = save(ROWS)
    assert save(copy.deepcopy(ROWS))["name"] == first["name"]
    wider = copy.deepcopy(ROWS)
    wider["properties"]["received_by"]["maxLength"] = 120
    again = save(wider)
    assert again["name"] != first["name"] and again["input_schema"]["properties"]["rows"] == wider
