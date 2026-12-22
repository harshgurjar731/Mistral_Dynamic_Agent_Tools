"""Phase 4 of the run-ready plan: the built activities are run together on the
approved example runs right after the build (docs/RUN_READY_WORKFLOW_PLAN.md §8)."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from app.core.context import PipelineContext
from app.core.specs import CapabilitySpec, WorkflowSpec

APPLICATION = {"type": "object", "required": ["income", "debts"],
               "properties": {"income": {"type": "number"}, "debts": {"type": "number"},
                              "notes": {"type": "string"}}}
AFFORDABILITY = {"type": "object", "required": ["dti", "within_limit"],
                 "properties": {"dti": {"type": "number"}, "within_limit": {"type": "boolean"},
                                "explanation": {"type": "string"}}}
RISK = {"type": "object", "required": ["band"],
        "properties": {"band": {"type": "string", "enum": ["low", "high"]}}}
DECISION = {"type": "object", "required": ["outcome"],
            "properties": {"outcome": {"type": "string", "enum": ["approve", "decline"]},
                           "letter": {"type": "string"}}}

CONTRACT = {
    "records": {
        "application": {"origin": "run_input", "schema": APPLICATION},
        "affordability": {"origin": "assess", "schema": AFFORDABILITY},
        "risk": {"origin": "score", "schema": RISK},
        "decision": {"origin": "decide", "schema": DECISION},
    },
    "bindings": {
        # Listed out of data order on purpose.
        "decide": {"consumes": ["risk"], "produces": "decision"},
        "score": {"consumes": ["affordability"], "produces": "risk"},
        "assess": {"consumes": ["application"], "produces": "affordability"},
    },
}


def _run(name, income, debts, dti, within, band, outcome):
    return {"name": name, "records": {
        "application": {"income": income, "debts": debts, "notes": None},
        "affordability": {"dti": dti, "within_limit": within, "explanation": None},
        "risk": {"band": band},
        "decision": {"outcome": outcome, "letter": None}}}


RUNS = [_run("Typical", 5000, 1500, 30.0, True, "low", "approve"),
        _run("Above the limit", 5000, 2200, 44.0, False, "high", "decline")]


def assess_right(args):
    a = args["application"]
    dti = round(a["debts"] / a["income"] * 100, 1)
    return {"affordability": {"dti": dti, "within_limit": dti <= 43,
                              "explanation": f"Debts are {dti}% of income, which is the ratio."}}


def assess_as_fraction(args):
    a = args["application"]
    dti = round(a["debts"] / a["income"], 3)
    return {"affordability": {"dti": dti, "within_limit": dti <= 43}}


def score(args):
    return {"risk": {"band": "low" if args["affordability"]["within_limit"] else "high"}}


class FakeToolService:
    """``execute_tool`` by (name, version); records every call."""

    def __init__(self, code):
        self.code = dict(code)
        self.calls = []

    async def execute_tool(self, name, arguments, version=None):
        self.calls.append((name, version, copy.deepcopy(arguments)))
        fn = self.code.get((name, version))
        if fn is None:
            return {"error": f"no {name} v{version}"}
        try:
            return {"result": {"status": "success", "data": fn(arguments)}}
        except Exception as e:  # noqa: BLE001
            return {"result": {"status": "error", "message": str(e)}}


def _ctx(assess=assess_as_fraction, built=("assess", "score")):
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY
    from app.layers.workflow.tool_gap_layer import ACTIVITY_BUILT_KEY, ACTIVITY_TOOL_IDS_KEY

    ctx = PipelineContext(query="assess loans")
    spec = WorkflowSpec(goal="assess loans", workflow_name="loans", capabilities=[
        CapabilitySpec(id="decide", name="Decide", purpose="decide", kind="agent"),
        CapabilitySpec(id="assess", name="Assess", purpose="compute DTI", kind="activity"),
        CapabilitySpec(id="score", name="Score", purpose="band the risk", kind="activity"),
    ])
    spec.data_contract = copy.deepcopy(CONTRACT)
    spec.inventory = {"activities": [{"name": "assess_dti", "version": 1}]}
    ctx.workflow_spec = spec
    ctx.metadata[SCENARIO_BLUEPRINT_KEY] = copy.deepcopy(RUNS)
    ctx.metadata["activity_bindings"] = {"assess": "assess_dti", "score": "score_risk"}
    ctx.metadata["activity_versions"] = {"assess": 1, "score": 1}
    ctx.metadata["activity_requirements"] = {
        "assess": {"name": "assess_dti", "kind": "pure", "side_effects": "none"},
        "score": {"name": "score_risk", "kind": "pure", "side_effects": "none"}}
    ctx.metadata[ACTIVITY_TOOL_IDS_KEY] = {"assess": 11, "score": 12}
    ctx.metadata[ACTIVITY_BUILT_KEY] = list(built)
    service = FakeToolService({("assess_dti", 1): assess, ("score_risk", 1): score})
    return ctx, service


@pytest.fixture
def patched(monkeypatch):
    from app.config import settings
    from app.services import tool_resolver as resolver_module

    def install(service, rebuilds=0, rebuild=None):
        monkeypatch.setattr(resolver_module, "tool_resolver", service)
        monkeypatch.setattr(settings, "CHAIN_CHECK", True, raising=False)
        monkeypatch.setattr(settings, "CHAIN_CHECK_REBUILDS", rebuilds, raising=False)
        if rebuild is not None:
            from app.services import code_rebuild

            monkeypatch.setattr(code_rebuild, "rebuild_from_failure", rebuild)
    return install


async def _done(c):
    return c


def _check(ctx):
    from app.layers.workflow.chain_check_layer import ActivityChainCheckLayer

    return asyncio.run(ActivityChainCheckLayer().process(ctx, _done))


# ── Order and comparison ────────────────────────────────────────────────────


def test_steps_run_after_the_producers_of_what_they_read():
    from app.layers.workflow.chain_check_layer import data_order

    ctx, _ = _ctx()
    order = data_order(ctx.workflow_spec)
    assert order.index("assess") < order.index("score") < order.index("decide")


def test_free_text_is_not_compared_and_figures_are_compared_at_the_runs_rounding():
    from app.layers.workflow.chain_check_layer import record_problem

    ctx, _ = _ctx()
    spec = ctx.workflow_spec
    expected = {"dti": 30.0, "within_limit": True, "explanation": "Some long sentence the model wrote here."}
    assert record_problem(spec, "affordability", expected,
                          {"dti": 30.04, "within_limit": True, "explanation": "other words"}, {}) is None
    assert "affordability.dti" in record_problem(
        spec, "affordability", expected, {"dti": 0.3, "within_limit": True}, {})
    assert "data contract" in record_problem(spec, "affordability", expected, {"ratio": 30.0}, {})


def test_a_record_is_judged_as_the_next_step_receives_it():
    """Run 4 on the development server: a pass-through step kept the run input's
    "30" where the record says a number; every consumer conforms it at run time."""
    from app.layers.workflow.chain_check_layer import record_problem

    ctx, _ = _ctx()
    spec = ctx.workflow_spec
    expected = {"dti": 30.0, "within_limit": True}
    assert record_problem(spec, "affordability", expected, {"dti": "30.0", "within_limit": True}, {}) is None
    assert record_problem(spec, "affordability", expected,
                          '{"dti": 30.0, "within_limit": true}', {}) is None
    assert "data contract" in record_problem(spec, "affordability", expected,
                                             {"dti": "thirty", "within_limit": True}, {})
    # The run's own record may hold the text too: both sides are judged as received.
    assert record_problem(spec, "affordability", {"dti": "30.0", "within_limit": True},
                          {"dti": 30.0, "within_limit": True}, {}) is None


# ── The chain ───────────────────────────────────────────────────────────────


def test_activities_that_agree_pass_and_the_agent_step_is_never_run(patched):
    ctx, service = _ctx(assess=assess_right)
    patched(service)
    _check(ctx)
    report = ctx.metadata["chain_check"]
    assert report["passed"] and report["checked"] == 4          # 2 activities × 2 runs
    assert {c[0] for c in service.calls} == {"assess_dti", "score_risk"}
    # score was fed assess's actual output, not the run's record.
    fed = [c[2]["affordability"] for c in service.calls if c[0] == "score_risk"]
    assert fed[0]["explanation"].startswith("Debts are 30.0%")


def test_a_step_that_disagrees_fails_at_that_step_only(patched):
    ctx, service = _ctx()                                        # dti as a fraction
    patched(service)
    _check(ctx)
    report = ctx.metadata["chain_check"]
    assert not report["passed"]
    assert {f["step"] for f in report["failures"]} == {"assess"}
    assert "affordability.dti" in report["failures"][0]["problem"]
    # score was fed the run's record after assess failed, so it is not blamed.
    issues = [i for i in ctx.metadata["build_issues"] if i["code"] == "activity.chain_check"]
    assert [i["step_id"] for i in issues] == ["assess"]


def test_a_failing_activity_is_rebuilt_with_the_failing_input_and_rechecked(patched):
    ctx, service = _ctx()
    seen = []

    async def rebuild(tool_id, *, error, comment, failing_input, expected_output, update_workflows):
        seen.append({"tool_id": tool_id, "failing_input": failing_input,
                     "expected_output": expected_output, "update_workflows": update_workflows,
                     "comment": comment})
        service.code[("assess_dti", 2)] = assess_right
        return {"status": "approved", "tool_name": "assess_dti", "version": 2, "tool_id": 21,
                "requirement": {"name": "assess_dti", "kind": "pure", "examples": []}}

    patched(service, rebuilds=2, rebuild=rebuild)
    _check(ctx)
    report = ctx.metadata["chain_check"]
    assert report["passed"] and report["rebuilt"] == [{"step": "assess", "activity": "assess_dti",
                                                       "version": 2}]
    assert seen[0]["tool_id"] == 11 and seen[0]["update_workflows"] is False
    assert seen[0]["failing_input"] == {"application": {"income": 5000, "debts": 1500,
                                                        "notes": "(text written by an earlier step)"}}
    assert seen[0]["expected_output"] == {"affordability": {"dti": 30.0, "within_limit": True}}
    assert "approved example runs" in seen[0]["comment"]
    assert ctx.metadata["activity_versions"]["assess"] == 2
    assert ctx.metadata["activity_tool_ids"]["assess"] == 21
    assert ctx.workflow_spec.inventory["activities"][0]["version"] == 2


def test_the_recheck_runs_only_the_rebuilt_step_and_what_its_output_changes(patched):
    ctx, service = _ctx()

    async def rebuild(tool_id, **kw):
        service.code[("assess_dti", 2)] = assess_right
        return {"status": "approved", "tool_name": "assess_dti", "version": 2, "tool_id": 21}

    patched(service, rebuilds=1, rebuild=rebuild)
    _check(ctx)
    first_pass, recheck = service.calls[:4], service.calls[4:]
    assert len(first_pass) == 4
    # assess v2 runs again; score runs again only where assess's new output differs
    # from the record it was fed the first time (here: the explanation text).
    assert [c[:2] for c in recheck if c[0] == "assess_dti"] == [("assess_dti", 2)] * 2
    assert all(c[0] == "score_risk" for c in recheck if c[0] != "assess_dti")
    assert ctx.metadata["chain_check"]["executions"] == len(service.calls)


def test_a_reused_activity_is_not_rebuilt(patched):
    ctx, service = _ctx(built=("score",))

    async def rebuild(*a, **k):
        raise AssertionError("a shared activity is not rebuilt here")

    patched(service, rebuilds=2, rebuild=rebuild)
    _check(ctx)
    report = ctx.metadata["chain_check"]
    assert not report["passed"] and report["not_rebuilt"][0]["step"] == "assess"
    assert "reused" in report["not_rebuilt"][0]["reason"]


def test_a_record_the_reference_check_corrects_is_taken_and_later_values_are_not_held(patched):
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY

    ctx, service = _ctx()
    # The run said 30.0; the reference check says the rules give 0.3 — the run was wrong.
    async def rebuild(tool_id, *, failing_input, **kw):
        return {"status": "approved", "tool_name": "assess_dti", "version": 2, "tool_id": 21,
                "requirement": {"examples": [{"input": failing_input, "output": {
                    "affordability": {"dti": 0.3, "within_limit": True}}}]}}

    service.code[("assess_dti", 2)] = assess_as_fraction
    patched(service, rebuilds=1, rebuild=rebuild)
    _check(ctx)
    report = ctx.metadata["chain_check"]
    assert report["corrected"] == [{"scenario": "Typical", "record": "affordability", "step": "assess"}]
    typical = ctx.metadata[SCENARIO_BLUEPRINT_KEY][0]
    assert typical["records"]["affordability"]["dti"] == 0.3
    assert typical["stale"] == ["decision", "risk"]


def test_an_activity_that_calls_a_live_service_is_stubbed_not_run(patched):
    ctx, service = _ctx(assess=assess_right)
    ctx.metadata["activity_requirements"]["assess"] = {"name": "assess_dti", "kind": "http",
                                                       "side_effects": "none"}
    patched(service)
    _check(ctx)
    report = ctx.metadata["chain_check"]
    assert {s["step"] for s in report["skipped"]} == {"assess"}
    assert all(c[0] == "score_risk" for c in service.calls)
    assert report["passed"]


def test_the_user_can_hand_a_step_that_stays_wrong_to_an_agent(patched):
    ctx, service = _ctx()

    class Queue:
        asked = []

        async def ask(self, kind, question, **kw):
            Queue.asked.append((kind, question))
            return {"choice": "agent"}

        def put_nowait(self, item):
            pass

    ctx.event_queue = Queue()
    patched(service, rebuilds=0)
    _check(ctx)
    kind, question = Queue.asked[0]
    assert kind == "build_failed" and question["failures"][0]["id"] == "assess"
    assert "Wrong result when run with the other activities" in question["failures"][0]["error"]
    cap = next(c for c in ctx.workflow_spec.capabilities if c.id == "assess")
    assert cap.kind == "agent" and "assess" not in ctx.metadata["activity_bindings"]
    assert ctx.metadata["chain_check"]["passed"]


def test_the_check_is_off_without_runs_activities_or_the_setting(monkeypatch):
    from app.config import settings
    from app.layers.workflow.chain_check_layer import ActivityChainCheckLayer
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY

    layer = ActivityChainCheckLayer()
    ctx, _ = _ctx()
    monkeypatch.setattr(settings, "CHAIN_CHECK", True, raising=False)
    assert layer.should_run(ctx)
    monkeypatch.setattr(settings, "CHAIN_CHECK", False, raising=False)
    assert not layer.should_run(ctx)
    monkeypatch.setattr(settings, "CHAIN_CHECK", True, raising=False)
    ctx.metadata[SCENARIO_BLUEPRINT_KEY] = []
    assert not layer.should_run(ctx)


def test_the_activity_layer_records_version_ids_for_a_rebuild():
    from app.layers.workflow import tool_gap_layer

    source = open(tool_gap_layer.__file__, encoding="utf-8").read()
    assert "ctx.metadata.setdefault(ACTIVITY_TOOL_IDS_KEY, {})[cap.id] = resolution.tool_id" in source


def test_the_check_runs_right_after_the_build():
    from app.layers import workflow_pipeline

    names = workflow_pipeline.layer_names
    assert names.index("activity_gap") + 1 == names.index("activity_chain_check")
    assert names.index("activity_chain_check") < names.index("agent_design")


def test_the_report_is_json():
    ctx, service = _ctx(assess=assess_right)
    from app.services import tool_resolver as resolver_module

    original = resolver_module.tool_resolver
    resolver_module.tool_resolver = service
    try:
        _check(ctx)
    finally:
        resolver_module.tool_resolver = original
    json.dumps(ctx.metadata["chain_check"])
