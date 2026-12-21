"""Phase 1 of the run-ready plan: the requirements list (docs/RUN_READY_WORKFLOW_PLAN.md §5).

The request read once into quoted requirements; each planning decision reads
its part; decomposition assigns every requirement to a step; each activity's
code is given its own requirements word for word.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, CodeNeed, CodeRequirement, WorkflowSpec
from app.requirements import ledger

REQUEST = """Build a workflow that assesses mortgage applications.

Applications with a DTI over 43% must be declined. The loan-to-value may not be more than 80%.

Dates are YYYY-MM-DD. Send the decision letter to the applicant by email."""

ITEMS = [
    {"id": "req:dti_limit", "type": "threshold", "text": "Decline when DTI is above 43%.",
     "quote": "Applications with a DTI over 43% must be declined", "source": "request"},
    {"id": "req:ltv_limit", "type": "threshold", "text": "Loan-to-value must not exceed 80%.",
     "quote": "The loan-to-value may not be more than 80%", "source": "request"},
    {"id": "req:date_format", "type": "field", "text": "Dates are YYYY-MM-DD.",
     "quote": "Dates are YYYY-MM-DD", "source": "request"},
    {"id": "req:audit", "type": "constraint", "text": "Every decision is logged.",
     "quote": "Every decision is logged", "source": "request"},
]


def _spec(**kw) -> WorkflowSpec:
    items = kw.pop("ledger", ITEMS)
    spec = WorkflowSpec(goal=kw.pop("goal", REQUEST), **kw)
    spec.ledger = [dict(i) for i in items]
    return spec


def _ctx(spec: WorkflowSpec) -> PipelineContext:
    ctx = PipelineContext(query=spec.goal)
    ctx.workflow_spec = spec
    return ctx


async def _done(c):
    return c


# ── Reading the request ─────────────────────────────────────────────────────


def test_quote_must_be_in_the_request():
    assert ledger.quote_found("applications with a DTI over 43%  must be declined", REQUEST)
    # Typographic quotes and dashes, line breaks inside the quote.
    assert ledger.quote_found("The loan\u2013to\u2013value", "the loan-to-value")
    assert ledger.quote_found("Applications with a DTI … must be declined", REQUEST)
    assert not ledger.quote_found("applications with a DTI over 45% must be declined", REQUEST)
    assert not ledger.quote_found("ok", REQUEST)


def test_long_text_is_cut_at_paragraphs_and_nothing_is_lost():
    paragraphs = [f"Paragraph {i}. " + "word " * 60 for i in range(40)]
    text = "\n\n".join(paragraphs)
    chunks = ledger.split_chunks(text, 2000)
    assert len(chunks) > 1
    assert "".join(chunks) == text
    assert all(len(c) <= 3000 for c in chunks)
    assert all(c.lstrip().startswith("Paragraph") for c in chunks)
    assert ledger.split_chunks("short", 2000) == ["short"]
    assert ledger.split_chunks("   ", 2000) == []


def test_invented_items_are_dropped_and_ids_are_unique():
    raw = [
        {"id": "dti", "type": "threshold", "text": "DTI over 43% declined",
         "quote": "a DTI over 43% must be declined"},
        {"id": "dti", "type": "threshold", "text": "DTI over 43% declined again",
         "quote": "DTI over 43%"},
        {"id": "made_up", "type": "rule", "text": "Credit score above 700",
         "quote": "credit score must be above 700"},
        {"id": "odd", "type": "nonsense", "text": "Send the letter by email",
         "quote": "Send the decision letter to the applicant by email"},
    ]
    kept, dropped = ledger.clean_items(raw, REQUEST)
    assert [i["id"] for i in kept] == ["req:dti", "req:dti_2", "req:odd"]
    assert kept[2]["type"] == "rule"            # unknown type
    assert len(dropped) == 1 and "Credit score" in dropped[0]
    merged = ledger.dedupe(kept)
    assert [i["id"] for i in merged] == ["req:dti", "req:odd"]   # one quote inside the other


def test_extract_reads_parts_at_once_and_reports_a_failed_part(monkeypatch):
    from app.config import settings
    from app.core import decision

    monkeypatch.setattr(settings, "LEDGER_CHUNK_CHARS", 2000)
    text = REQUEST + "\n\n" + ("Background. " * 200) + "\n\n" + "Rates are fixed for 5 years." \
        + "\n\n" + ("More background. " * 200)
    running, peak = [0], [0]

    async def fake_decide(client, **kw):
        running[0] += 1
        peak[0] = max(peak[0], running[0])
        await asyncio.sleep(0.01)
        running[0] -= 1
        part = kw["user"]
        if "Part 1 of" in part:
            return json.dumps({"goal_summary": "Assess mortgage applications.", "requirements": [
                {"id": "dti_limit", "type": "threshold", "text": "DTI over 43% is declined",
                 "quote": "Applications with a DTI over 43% must be declined"}]})
        if "fixed for 5 years" in part:
            return json.dumps({"requirements": [
                {"id": "fixed", "type": "rule", "text": "Rates fixed 5 years",
                 "quote": "Rates are fixed for 5 years"}]})
        raise RuntimeError("timeout")

    monkeypatch.setattr(decision, "decide", fake_decide)
    found = asyncio.run(ledger.extract(None, text))
    assert {i["id"] for i in found["items"]} == {"req:dti_limit", "req:fixed"}
    assert found["summary"] == "Assess mortgage applications."
    assert any("could not be read" in d for d in found["dropped"])
    assert peak[0] > 1                                  # the parts ran at the same time

    async def always_fails(client, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(decision, "decide", always_fails)
    with pytest.raises(RuntimeError):
        asyncio.run(ledger.extract(None, text))


# ── What prompts see ────────────────────────────────────────────────────────


def test_goal_text_summarises_only_long_requests(monkeypatch):
    from app.config import settings

    spec = _spec()
    spec.goal_summary = "Assess mortgages."
    assert ledger.goal_text(spec) == REQUEST                  # short: kept whole
    monkeypatch.setattr(settings, "LEDGER_SUMMARY_FROM_CHARS", 100)
    assert ledger.goal_text(spec).startswith("Assess mortgages.\n(Summary of a ")
    monkeypatch.setattr(settings, "REQUIREMENT_LEDGER", False)
    assert ledger.goal_text(spec) == REQUEST                  # feature off
    monkeypatch.setattr(settings, "REQUIREMENT_LEDGER", True)
    spec.ledger = []
    assert ledger.goal_text(spec) == REQUEST                  # no list: nothing to lean on


def test_block_is_empty_without_a_list_and_filters_by_view():
    ctx = _ctx(_spec(ledger=[]))
    assert ledger.block(ctx, "all") == ""

    ctx = _ctx(_spec())
    everything = ledger.block(ctx, "decomposition")
    assert all(i["id"] in everything for i in ITEMS)
    inputs = ledger.block(ctx, "inputs")
    assert "req:date_format" in inputs and "req:dti_limit" not in inputs
    assert "requirement_refs" in inputs

    ctx.workflow_spec.ledger[0]["status"] = "out_of_scope"
    assert "req:dti_limit" not in ledger.block(ctx, "decomposition")


def test_a_capability_is_given_its_own_requirements_and_every_constraint():
    spec = _spec(capabilities=[
        CapabilitySpec(id="assess", name="Assess", purpose="p", requirement_refs=["req:dti_limit"]),
        CapabilitySpec(id="letter", name="Letter", purpose="p")])
    assert [i["id"] for i in ledger.items_for(spec, "assess")] == ["req:dti_limit", "req:audit"]
    assert [i["id"] for i in ledger.items_for(spec, "letter")] == ["req:audit"]
    assert set(ledger.items_for(spec, "assess")[0]) == {"id", "type", "text", "quote"}


def test_decision_layer_appends_requirements_and_records_what_it_applied(monkeypatch):
    from app.core import decision
    from app.core.decision import DecisionLayer

    sent = {}

    async def fake_decide(client, **kw):
        sent["user"] = kw["user"]
        return json.dumps({"reasoning": "r", "requirement_refs": ["req:date_format", "dti_limit",
                                                                  "req:invented"]})

    monkeypatch.setattr(decision, "decide", fake_decide)

    class Probe(DecisionLayer):
        name = "probe"
        requirements_view = "decomposition"

        def build_prompt(self, ctx):
            return "sys", "USER"

        def apply(self, ctx, data):
            pass

    ctx = _ctx(_spec())
    asyncio.run(Probe().process(ctx, _done))
    assert sent["user"].startswith("USER\n\n## REQUIREMENTS")
    assert ledger.usage(ctx)["probe"] == ["req:date_format", "req:dti_limit"]

    # No list: the prompt is exactly what it was.
    ctx = _ctx(_spec())
    ctx.workflow_spec.ledger = []
    asyncio.run(Probe().process(ctx, _done))
    assert sent["user"] == "USER"


# ── The layer ───────────────────────────────────────────────────────────────


def test_ledger_layer_sets_the_list_and_tells_the_timeline(monkeypatch):
    from app.core import decision
    from app.layers.workflow.ledger_layer import RequirementLedgerLayer

    async def fake_decide(client, **kw):
        return json.dumps({"goal_summary": "Assess mortgages.", "requirements": [
            {"id": "dti_limit", "type": "threshold", "text": "DTI over 43% declined",
             "quote": "a DTI over 43% must be declined"},
            {"id": "invented", "type": "rule", "text": "x", "quote": "not in the request at all"}]})

    monkeypatch.setattr(decision, "decide", fake_decide)
    spec = WorkflowSpec(goal=REQUEST)
    ctx = _ctx(spec)
    layer = RequirementLedgerLayer()
    assert layer.should_run(ctx)
    asyncio.run(layer.process(ctx, _done))
    assert [i["id"] for i in spec.ledger] == ["req:dti_limit"]
    assert spec.goal_summary == "Assess mortgages."
    event = next(e for e in ctx.events if e.event == "requirements")
    payload = json.loads(event.data)
    assert len(payload["items"]) == 1 and len(payload["dropped"]) == 1
    assert not layer.should_run(ctx)           # read once; kept through rewinds


def test_ledger_layer_failure_plans_from_the_whole_request(monkeypatch):
    from app.core import decision
    from app.layers.workflow.ledger_layer import RequirementLedgerLayer

    async def down(client, **kw):
        raise RuntimeError("down")

    monkeypatch.setattr(decision, "decide", down)
    spec = WorkflowSpec(goal=REQUEST)
    ctx = _ctx(spec)
    reached = []

    async def nxt(c):
        reached.append(True)
        return c

    asyncio.run(RequirementLedgerLayer().process(ctx, nxt))
    assert reached and spec.ledger == [] and ctx.error is None
    assert ledger.goal_text(spec) == REQUEST


def test_ledger_layer_is_off_with_the_setting(monkeypatch):
    from app.config import settings
    from app.layers.workflow.ledger_layer import RequirementLedgerLayer

    monkeypatch.setattr(settings, "REQUIREMENT_LEDGER", False)
    assert not RequirementLedgerLayer().should_run(_ctx(WorkflowSpec(goal=REQUEST)))


def test_ledger_layer_runs_before_decomposition():
    from app.layers import workflow_pipeline

    names = workflow_pipeline.layer_names
    assert names.index("industry_knowledge") < names.index("requirement_ledger") \
        < names.index("goal_decomposition")


# ── Decomposition: every requirement has a step ─────────────────────────────


def test_decomposition_sends_back_a_plan_that_leaves_a_requirement_out(monkeypatch):
    from app.core import decision
    from app.layers.workflow.decomposition_layer import GoalDecompositionLayer

    answers = [
        {"workflow_name": "mortgage", "reasoning": "first", "capabilities": [
            {"id": "assess", "name": "Assess", "purpose": "assess",
             "requirement_refs": ["req:dti_limit", "req:nope"]}]},
        {"workflow_name": "mortgage", "reasoning": "fixed", "out_of_scope": [
            {"ref": "req:date_format", "reason": "dates arrive already formatted"}],
         "capabilities": [
            {"id": "assess", "name": "Assess", "purpose": "assess",
             "requirement_refs": ["req:dti_limit", "req:ltv_limit", "req:audit"]}]},
    ]
    prompts = []

    async def fake_decide(client, **kw):
        prompts.append(kw["user"])
        return json.dumps(answers[min(len(prompts) - 1, 1)])

    monkeypatch.setattr(decision, "decide", fake_decide)
    spec = _spec(inventory={})
    ctx = _ctx(spec)
    asyncio.run(GoalDecompositionLayer().process(ctx, _done))

    assert len(prompts) == 2
    assert "req:ltv_limit" in prompts[1] and "carried out by no capability" in prompts[1]
    assert spec.capabilities[0].requirement_refs == ["req:dti_limit", "req:ltv_limit", "req:audit"]
    assert ledger.by_id(spec)["req:date_format"]["status"] == "out_of_scope"
    cov = ledger.coverage(spec)
    assert cov["uncovered"] == [] and cov["out_of_scope"] == 1 and cov["total"] == 3
    event = json.loads(next(e for e in reversed(ctx.events) if e.event == "capabilities").data)
    assert event["requirement_coverage"]["covered"] == 3


def test_a_repair_answer_replaces_what_the_first_marked_out_of_scope(monkeypatch):
    from app.layers.workflow.decomposition_layer import GoalDecompositionLayer

    spec = _spec(inventory={})
    ctx = _ctx(spec)
    layer = GoalDecompositionLayer()
    layer.apply(ctx, {"capabilities": [{"id": "a", "requirement_refs": []}],
                      "out_of_scope": [{"ref": "req:ltv_limit", "reason": "not ours"}]})
    assert ledger.by_id(spec)["req:ltv_limit"]["status"] == "out_of_scope"
    layer.apply(ctx, {"capabilities": [{"id": "a", "requirement_refs": ["req:ltv_limit"]}]})
    assert "status" not in ledger.by_id(spec)["req:ltv_limit"]


def test_validation_warns_about_a_requirement_no_step_carries_out():
    from app.layers.workflow.finalize_layers import _requirement_coverage

    spec = _spec(capabilities=[
        CapabilitySpec(id="assess", name="A", purpose="p",
                       requirement_refs=["req:dti_limit", "req:ltv_limit", "req:date_format"]),
        CapabilitySpec(id="dropped_later", name="B", purpose="p", requirement_refs=["req:audit"])])
    ctx = _ctx(spec)
    issues = _requirement_coverage(ctx, {"assess"})
    assert [i["code"] for i in issues] == ["requirement_uncovered"]
    assert "req:audit" in issues[0]["message"] and issues[0]["severity"] == "warning"
    assert ctx.metadata["requirement_coverage"]["covered"] == 3

    spec.ledger = []
    assert _requirement_coverage(_ctx(spec), {"assess"}) == []


# ── Activity code gets its requirements ─────────────────────────────────────


def _need(**kw) -> CodeNeed:
    return CodeNeed(purpose="activity", origin="workflow", intent="assess affordability",
                    requirements=[{k: i[k] for k in ("id", "type", "text", "quote")} for i in ITEMS[:2]],
                    **kw)


def test_the_spec_author_sees_the_requirements_word_for_word():
    from app.layers.codegen.profiles import RequirementProfile

    user = RequirementProfile().author_user(need=_need(), normalised={}, issues=[], previous=None)
    assert "## The user's requirements for this code" in user
    assert "[req:dti_limit] (threshold)" in user
    assert 'the user wrote: "Applications with a DTI over 43% must be declined"' in user
    assert "requirements_not_applied" in user
    plain = RequirementProfile().author_user(need=CodeNeed(intent="x"), normalised={}, issues=[],
                                             previous=None)
    assert "requirements" not in plain


def test_the_requirement_keeps_only_given_refs_and_is_sent_to_the_tool_service():
    from app.layers.codegen.layers import requirement_from_answer, requirement_issues

    need = _need()
    req = requirement_from_answer({
        "name": "assess", "requirement_refs": ["dti_limit", "req:invented"],
        "requirements_not_applied": [{"ref": "req:ltv_limit", "reason": "no property value input"},
                                     {"ref": "req:other", "reason": "x"}],
    }, need, {})
    assert req.requirement_refs == ["req:dti_limit"]
    assert req.requirements_not_applied == [{"ref": "req:ltv_limit", "reason": "no property value input"}]
    assert requirement_issues(req) == []
    assert req.as_request()["requirements"][0]["quote"].startswith("Applications with a DTI")
    assert "requirement_refs" not in req.as_request()

    req = requirement_from_answer({"name": "assess"}, need, {})
    issues = requirement_issues(req)
    assert len(issues) == 2 and "req:dti_limit" in issues[0]

    # Without requirements nothing changes.
    assert "requirements" not in CodeRequirement(name="x").as_request()


def test_unapplied_requirements_send_the_spec_back_but_never_fail_the_last_attempt():
    from app.layers.codegen.layers import RequirementContext, SpecPreflightLayer, requirement_from_answer
    from app.layers.codegen.profiles import RequirementProfile

    need = _need()

    def ctx_at(reauthors: int):
        ctx = RequirementContext(need=need, profile=RequirementProfile(), client=None)
        ctx.requirement = requirement_from_answer(
            {"name": "assess_affordability", "description": "Assess affordability of a mortgage.",
             "input_schema": {"type": "object", "properties": {
                 "dti": {"type": "number", "description": "debt to income"}}, "required": ["dti"]},
             "examples": [{"input": {"dti": 0.5}, "output": {"declined": True}}]}, need, {})
        ctx.reauthors = reauthors
        return ctx

    first = ctx_at(0)
    asyncio.run(SpecPreflightLayer().run(first))
    assert any("req:dti_limit" in i for i in first.issues)

    last = ctx_at(2)
    asyncio.run(SpecPreflightLayer().run(last))
    assert not any("req:" in i for i in last.issues)


def test_rebuilds_keep_the_requirements():
    from app.services.code_rebuild import spec_from_record

    spec = spec_from_record({"spec": {"name": "x", "requirements": ITEMS[:1]}})
    assert spec["requirements"] == ITEMS[:1]


def test_activity_needs_carry_their_capabilitys_requirements():
    import inspect

    from app.layers.workflow import tool_gap_layer

    source = inspect.getsource(tool_gap_layer)
    assert "requirements=ledger.items_for(spec, cap.id)" in source


def test_settings_are_on_the_settings_page():
    from app.app_settings.store import get_store

    defs = get_store().defs
    for key in ("REQUIREMENT_LEDGER", "LEDGER_CHUNK_CHARS", "LEDGER_SUMMARY_FROM_CHARS"):
        assert key in defs
