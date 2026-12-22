"""The plan checks added after phase 7: E2, E3, E5, E6, E7, C6, C8, C10, C11, C12;
approvals recorded at plan review; arguments rewired from the lowered plan."""

from __future__ import annotations

from app.workflow_ir import check
from app.workflow_ir.model import EffectDecl, Edge, Node, Port, SystemUse, WorkflowIR

OBJ = {"type": "object", "properties": {"shipment_no": {"type": "string"}}, "required": ["shipment_no"]}


def _ir(nodes, edges=(), **extra) -> WorkflowIR:
    order = [Edge(source=a, target=b, order_only=True) for a, b in edges]
    return WorkflowIR(name="t", nodes=nodes, edges=order, entry=nodes[0].id if nodes else None, **extra)


def _codes(ir, code):
    return [d for d in check.compile_ir(ir)[1] if d.code == code]


def _writer(node_id, conn="ERP", **config):
    return Node(id=node_id, kind="data", effects=[EffectDecl(connection=conn, entity="receipts", action="insert")],
                config={"connection": conn, "writes": True, **config})


def test_e2_a_ledger_write_needs_a_probe_or_a_review():
    assert _codes(_ir([_writer("w", idempotency="ledger")]), "E2")
    assert not _codes(_ir([_writer("w", idempotency="ledger", probe="SELECT 1")]), "E2")
    assert not _codes(_ir([_writer("w", idempotency="natural")]), "E2")
    reviewed = _ir([Node(id="r", kind="human_review"), _writer("w", idempotency="none")], [("r", "w")])
    assert not _codes(reviewed, "E2")
    # Approved at plan review.
    assert not _codes(_ir([_writer("w", idempotency="none")], approvals={"unreviewed_writes": ["w"]}), "E2")


def test_e3_an_external_effect_needs_a_review_on_every_path_or_approval():
    send = Node(id="mail", kind="action", effects=[EffectDecl(connection="MAIL", entity="notice", action="send")])
    a, b = Node(id="a", kind="agent"), Node(id="b", kind="human_review")
    # Two ways in; only one reviewed.
    ir = _ir([a, b, send], [("a", "mail"), ("a", "b"), ("b", "mail")])
    assert _codes(ir, "E3")
    assert not _codes(_ir([b, send], [("b", "mail")]), "E3")
    assert not _codes(_ir([a, send], [("a", "mail")], approvals={"automatic_actions": ["mail"]}), "E3")


def test_e5_writes_to_two_systems_need_compensation_or_acceptance():
    ir = _ir([_writer("one", "ERP"), _writer("two", "WMS")], [("one", "two")])
    assert [d.node for d in _codes(ir, "E5")] == ["two"]
    assert not _codes(_ir([_writer("one", "ERP"), _writer("two", "WMS", compensation="ERP.undo")],
                          [("one", "two")]), "E5")
    assert not _codes(_ir([_writer("one", "ERP"), _writer("two", "WMS")], [("one", "two")],
                          approvals={"partial_completion": True}), "E5")
    assert not _codes(_ir([_writer("one", "ERP"), _writer("two", "ERP")], [("one", "two")]), "E5")


def test_e6_a_write_per_item_needs_an_item_key():
    assert _codes(_ir([_writer("w", for_each="confirmations")]), "E6")
    assert not _codes(_ir([_writer("w", for_each="confirmations", item_key="item.shipment_no")]), "E6")


def test_c6_a_limited_read_says_what_happens_when_cut():
    read = Node(id="r", kind="data", config={"connection": "ERP", "max_rows": 500, "returns": "many"})
    assert _codes(_ir([read]), "C6")
    read.config["on_truncation"] = "fail"
    assert not _codes(_ir([read]), "C6")


def test_c8_a_decision_table_with_a_gap_is_reported():
    table = {"hit_policy": "first", "inputs": ["qty"],
             "outputs": {"ok": {"type": "boolean"}},
             "rules": [{"when": ["> 0"], "then": {"ok": True}}]}
    node = Node(id="d", kind="decision", inputs=[Port(name="qty", type={"type": "integer"})],
                config={"decision_table": table})
    assert _codes(_ir([node]), "C8")
    table["rules"].append({"when": ["-"], "then": {"ok": False}})
    assert not [d for d in _codes(_ir([node]), "C8") if d.severity == "error"]


def test_c10_run_inputs_need_a_type_and_an_example():
    ir = _ir([Node(id="a", kind="agent")], inputs=[Port(name="request", type={})])
    assert _codes(ir, "C10")
    typed = _ir([Node(id="a", kind="agent")], inputs=[Port(name="request", type=OBJ),
                                                       Port(name="other", type=OBJ)],
                examples={"request": {"shipment_no": "SH-1"}})
    assert [d.port for d in _codes(typed, "C10")] == ["other"]


class _NoCatalog:
    def __init__(self, ir):
        self.systems, self.entities = {}, {}

    def field_for(self, *a):
        return None


def test_c11_code_ports_stay_within_the_grant_and_the_linked_systems(monkeypatch):
    code = Node(id="c", kind="code", config={"ports": ["ERP.query", "ERP.execute"], "grant": ["ERP.query"]})
    ir = _ir([code], systems=[SystemUse(connection="ERP")])
    monkeypatch.setattr(check, "_Catalog", _NoCatalog)
    from app.gateway import connections

    monkeypatch.setattr(connections, "get", lambda name: object())
    assert any("grant does not include" in d.message for d in _codes(ir, "C11"))
    code.config = {"ports": ["CRM.query"], "grant": ["CRM.query"]}
    assert any("not linked" in d.message for d in _codes(_ir([code], systems=[SystemUse(connection="ERP")]), "C11"))


def test_c12_free_text_agent_output_read_by_a_step_that_needs_fields():
    def ir(out_type, reader_kind):
        agent = Node(id="a", kind="agent", outputs=[Port(name="notes", type=out_type)])
        reader = Node(id="b", kind=reader_kind, inputs=[Port(name="notes", type=out_type)])
        return WorkflowIR(name="t", nodes=[agent, reader], edges=[Edge(source="a.notes", target="b.notes")],
                          entry="a")

    assert _codes(ir({"type": "string"}, "data"), "C12")
    assert not _codes(ir({"type": "string"}, "agent"), "C12")
    assert not _codes(ir(OBJ, "data"), "C12")


def test_e7_effect_coverage():
    ir = _ir([_writer("w"), Node(id="a", kind="agent")])
    assert [d.node for d in check.effect_coverage(ir, {"a"})] == ["w"]
    assert not check.effect_coverage(ir, {"w"})


def test_approving_a_flagged_plan_records_what_was_accepted():
    from app.core.context import PipelineContext
    from app.layers.workflow.ir_compile_layer import DIAGNOSTICS_KEY
    from app.plan_review.layer import APPROVALS_KEY, record_approvals

    ctx = PipelineContext(query="x")
    ctx.metadata[DIAGNOSTICS_KEY] = [{"code": "E3", "node": "mail"}, {"code": "E5", "node": "two"},
                                     {"code": "C1", "node": "x"}]
    record_approvals(ctx)
    assert ctx.metadata[APPROVALS_KEY] == {"automatic_actions": ["mail"], "partial_completion": True}


def test_rewire_sets_only_arguments_the_saved_query_takes():
    from app.layers.workflow.ir_final_check_layer import rewire

    steps = [{"id": "fetch", "type": "tool", "config": {"tool_name": "dbq_fetch",
                                                        "arguments": {"parsed": "{{step_x_output}}"}}},
             {"id": "code", "type": "tool", "config": {"tool_name": "act_code", "arguments": {}}}]
    lowered = {"steps": [
        {"id": "fetch", "type": "tool", "config": {"arguments": {"parsed": "{{step_parse_output.parsed}}",
                                                                 "other": "{{other}}"}}},
        {"id": "code", "type": "tool", "config": {"arguments": {"parsed": "{{step_parse_output.parsed}}"}}}]}
    changed = rewire(steps, lowered, accepts=lambda t: {"parsed"} if t == "dbq_fetch" else set())
    assert changed == ["fetch.parsed"]
    assert steps[0]["config"]["arguments"] == {"parsed": "{{step_parse_output.parsed}}"}
    assert steps[1]["config"]["arguments"] == {}
