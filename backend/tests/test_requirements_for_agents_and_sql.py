"""An agent and a database step are given the user's requirements they carry out.

A long request reaches the per-step prompts as a summary. The agent designer and
the SQL writer were told its requirements were "listed in full below" and were
never given them, so an exact limit could be missing from the instructions or
the statement.
"""

import asyncio
import json

import pytest

from app.build_prereqs import apply
from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, WorkflowSpec
from app.requirements import ledger

from tests.test_build_prereqs import vault  # noqa: F401 — fixture
from tests.test_database_contracts_and_scenarios import GOOD_SQL, ORDER, REQUEST, o2c  # noqa: F401
from tests.test_integrations_and_databases import dbs  # noqa: F401 — fixture

LONG_GOAL = "Check every order and write to the customer. " * 100
LEDGER = [
    {"id": "req:open_orders", "type": "rule", "text": "Read only open orders.",
     "quote": "skip anything that is not open"},
    {"id": "req:dti_limit", "type": "threshold", "text": "Decline above 43%.",
     "quote": "a DTI over 43% must be declined"},
    {"id": "req:claims_source", "type": "data_source", "text": "Use the claims library.",
     "quote": "look in the claims library"},
    {"id": "req:gdpr", "type": "constraint", "text": "Never show a full card number.",
     "quote": "Never show a full card number."},
    {"id": "req:old_rule", "type": "rule", "text": "Replaced rule.", "quote": "Replaced rule.",
     "superseded_by": "req:dti_limit"},
]


async def _done(c):
    return c


def _ctx(*caps, goal=LONG_GOAL, items=LEDGER) -> PipelineContext:
    ctx = PipelineContext(query="q", client=object())
    ctx.workflow_spec = WorkflowSpec(goal=goal, workflow_name="o2c", capabilities=list(caps),
                                     inventory={"activities": []})
    ctx.workflow_spec.goal_summary = "Check orders and tell the customer."
    ctx.workflow_spec.ledger = [dict(i) for i in items]
    return ctx


def _agent(**kw) -> CapabilitySpec:
    return CapabilitySpec(id="assess", name="Assess case", purpose="Judge the case", kind="agent", **kw)


def _design(monkeypatch, ctx, answer=None) -> str:
    from app.layers.workflow import design_layer

    seen = []

    async def decide(client, **kw):
        seen.append(kw["user"])
        return json.dumps({"agent_name": "Assessor", "agent_instructions": "ROLE: assess. " * 40, **(answer or {})})
    monkeypatch.setattr(design_layer, "decide", decide)
    asyncio.run(design_layer.AgentDesignLayer().process(ctx, _done))
    return seen[0]


# ── Agents ──────────────────────────────────────────────────────────────────


def test_an_agent_is_designed_with_the_requirements_it_carries_out(monkeypatch):
    ctx = _ctx(_agent(requirement_refs=["req:dti_limit", "req:claims_source", "req:old_rule"]))
    prompt = _design(monkeypatch, ctx, {"requirement_refs": ["req:dti_limit", "req:invented"]})
    assert "[req:dti_limit] (threshold) Decline above 43%." in prompt
    assert 'quoted: "a DTI over 43% must be declined"' in prompt
    assert "req:claims_source" in prompt      # a source is as binding as a rule
    assert "req:gdpr" in prompt               # a constraint holds for every step
    assert "req:open_orders" not in prompt    # another step's
    assert "req:old_rule" not in prompt       # replaced at plan review
    assert "into agent_instructions exactly as stated" in prompt
    assert ledger.usage(ctx)["agent_design"] == ["req:dti_limit"]


def test_without_a_requirements_list_the_design_prompt_has_the_whole_request(monkeypatch):
    prompt = _design(monkeypatch, _ctx(_agent(), items=[]))
    assert "## REQUIREMENTS" not in prompt and LONG_GOAL in prompt


# ── Database steps ──────────────────────────────────────────────────────────


def test_the_sql_writer_is_given_the_requirements_of_its_step(o2c, monkeypatch):  # noqa: F811
    from app.layers.workflow.database_layer import DatabaseQueryLayer

    seen = []

    async def decide(client, **kw):
        seen.append(kw)
        if len(seen) == 1:
            return "not json"
        return json.dumps({"sql": GOOD_SQL, "returns": "one", "output_path": "order_data",
                           "param_map": {"order_no": "order_request.order_no"}, "description": "The order",
                           "requirement_refs": ["req:open_orders", "req:invented"]})
    monkeypatch.setattr("app.core.decision.decide", decide)

    ctx = _ctx(CapabilitySpec(id="load_order", name="Load order", purpose="Read the order", kind="activity",
                              requirement_refs=["req:open_orders"]))
    ctx.workflow_spec.data_contract = {
        "records": {"order_request": {"origin": "run_input", "schema": REQUEST},
                    "order_data": {"origin": "load_order", "schema": ORDER}},
        "bindings": {"load_order": {"consumes": ["order_request"], "produces": "order_data"}}}
    ctx.metadata[apply.DATABASE_STEPS_KEY] = {"load_order": "O2C_DB"}
    asyncio.run(DatabaseQueryLayer().process(ctx, _done))

    assert "REQUIREMENTS, when given" in seen[0]["system"]
    assert len(seen) == 2
    for call in seen:                         # kept when the statement is written again
        assert "[req:open_orders] (rule) Read only open orders." in call["user"]
        assert 'quoted: "skip anything that is not open"' in call["user"]
        assert "req:dti_limit" not in call["user"]
    assert "YOUR LAST ANSWER WAS NOT VALID JSON" in seen[1]["user"]
    assert ctx.metadata["activity_bindings"]["load_order"]
    assert ledger.usage(ctx)[DatabaseQueryLayer.name] == ["req:open_orders"]


# ── The summary says what follows it ────────────────────────────────────────


@pytest.mark.parametrize("refs, promised", [(["req:dti_limit"], True), ([], False)])
def test_a_step_is_promised_requirements_only_when_it_is_given_some(refs, promised):
    ctx = _ctx(_agent(requirement_refs=refs), items=[i for i in LEDGER if i["type"] != "constraint"])
    text = ledger.goal_text(ctx.workflow_spec, capability_id="assess")
    assert text.startswith("Check orders and tell the customer.")
    assert ("listed under REQUIREMENTS below" in text) is promised
    assert bool(ledger.block(ctx, "all", capability_id="assess")) is promised
    assert "listed in full" in ledger.goal_text(ctx.workflow_spec)   # whole-plan prompts, as before
    short = _ctx(_agent(), goal="Short request.")
    assert ledger.goal_text(short.workflow_spec, capability_id="assess") == "Short request."
