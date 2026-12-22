"""Phase 2 of the run-ready plan: the plan is reviewed before anything is built
(docs/RUN_READY_WORKFLOW_PLAN.md §6)."""

from __future__ import annotations

import asyncio
import copy
import json

from app.core.context import PipelineContext
from app.core.layer import Layer
from app.core.specs import ArchetypeSpec, CapabilitySpec, OversightSpec, WorkflowSpec

ANSWER = {
    "entry_step": "intake",
    "reasoning": "intake, then assess and price at once, then decide",
    "steps": [
        {"id": "intake", "type": "agent", "next_steps": ["assess", "price"],
         "binding": {"agent_id": "made-up"}},
        {"id": "assess", "type": "tool", "next_steps": ["decide"], "parallel_group": "g",
         "binding": {"tool_name": "assess_v0"}},
        {"id": "price", "type": "tool", "next_steps": ["decide"], "parallel_group": "g",
         "binding": {"tool_name": "catalogue_price"}},
        {"id": "decide", "type": "condition", "next_steps": ["notify", "reject"],
         "binding": {"true_step": "notify", "false_step": "reject"}},
        {"id": "notify", "type": "connector", "next_steps": [], "binding": {}},
        {"id": "reject", "type": "agent", "next_steps": []},
    ],
}


def _caps():
    return [
        CapabilitySpec(id="intake", name="Intake", purpose="read the application", kind="agent"),
        CapabilitySpec(id="assess", name="Assess", purpose="assess", kind="activity",
                       depends_on=["intake"]),
        CapabilitySpec(id="price", name="Price", purpose="price", kind="activity",
                       depends_on=["intake"]),
        CapabilitySpec(id="notify", name="Notify", purpose="email", kind="connector",
                       connector_id="gmail"),
        CapabilitySpec(id="reject", name="Reject", purpose="write a rejection", kind="agent"),
    ]


def _ctx(built: bool = True) -> PipelineContext:
    ctx = PipelineContext(query="assess loans")
    spec = WorkflowSpec(goal="assess loans", capabilities=_caps(), workflow_name="loans")
    spec.inventory = {"activities": [{"name": "catalogue_price", "version": 3}]}
    if built:
        spec.provisioned_agents = [{"capability_id": "intake", "agent_id": "ag_intake"},
                                   {"capability_id": "reject", "agent_id": "ag_reject"}]
        ctx.metadata["activity_bindings"] = {"assess": "assess_affordability"}
        ctx.metadata["activity_versions"] = {"assess": 1}
    ctx.workflow_spec = spec
    return ctx


async def _done(c):
    return c


# ── Structure before the build, binding after ───────────────────────────────


def test_binding_the_plan_gives_the_graph_deciding_after_the_build_gives():
    from app.layers.workflow.topology_layer import (
        PLANNED_TOPOLOGY_KEY, PlanTopologyLayer, StepTopologyLayer)

    today = _ctx()
    StepTopologyLayer().apply(today, copy.deepcopy(ANSWER))

    planned = _ctx(built=False)
    PlanTopologyLayer().apply(planned, copy.deepcopy(ANSWER))
    plan = planned.metadata[PLANNED_TOPOLOGY_KEY]
    assert all(not s["config"].get("agent_id") for s in plan["steps"])   # nothing bound yet
    assert planned.workflow_spec.topology is None

    # The build happens; the approved plan is bound without a model call.
    built = _ctx()
    built.metadata[PLANNED_TOPOLOGY_KEY] = plan
    asyncio.run(StepTopologyLayer().process(built, _done))
    assert built.workflow_spec.topology["steps"] == today.workflow_spec.topology["steps"]
    assert built.workflow_spec.topology["entry_step"] == today.workflow_spec.topology["entry_step"]
    steps = {s["id"]: s for s in built.workflow_spec.topology["steps"]}
    assert steps["intake"]["config"] == {"agent_id": "ag_intake"}
    assert steps["assess"]["config"] == {"tool_name": "assess_affordability", "tool_version": 1}
    assert steps["price"]["config"] == {"tool_name": "catalogue_price", "tool_version": 3}
    assert steps["notify"]["config"] == {"connector_id": "gmail"}


def test_a_step_handed_to_an_agent_is_bound_as_one():
    from app.layers.workflow.topology_layer import (
        PLANNED_TOPOLOGY_KEY, PlanTopologyLayer, StepTopologyLayer)

    planned = _ctx(built=False)
    PlanTopologyLayer().apply(planned, copy.deepcopy(ANSWER))
    built = _ctx()
    built.workflow_spec.capabilities[1].kind = "agent"          # assess: code failed
    built.workflow_spec.provisioned_agents.append({"capability_id": "assess", "agent_id": "ag_assess"})
    built.metadata[PLANNED_TOPOLOGY_KEY] = planned.metadata[PLANNED_TOPOLOGY_KEY]
    asyncio.run(StepTopologyLayer().process(built, _done))
    step = next(s for s in built.workflow_spec.topology["steps"] if s["id"] == "assess")
    assert step["type"] == "agent" and step["config"] == {"agent_id": "ag_assess"}
    assert "assess: tool → agent" in built.layer_summary("step_topology")


def test_a_check_that_sends_the_run_back_asks_the_model_from_the_approved_plan(monkeypatch):
    from app.core import decision
    from app.core.stages import REPAIR_ISSUES_KEY
    from app.layers.workflow.topology_layer import (
        PLANNED_TOPOLOGY_KEY, PlanTopologyLayer, StepTopologyLayer)

    planned = _ctx(built=False)
    PlanTopologyLayer().apply(planned, copy.deepcopy(ANSWER))
    prompts = []

    async def fake_decide(client, **kw):
        prompts.append(kw["user"])
        return json.dumps(ANSWER)

    monkeypatch.setattr(decision, "decide", fake_decide)
    built = _ctx()
    built.metadata[PLANNED_TOPOLOGY_KEY] = planned.metadata[PLANNED_TOPOLOGY_KEY]
    built.metadata[REPAIR_ISSUES_KEY] = {"step_topology": ["[step.unreachable] step 'x'"]}
    asyncio.run(StepTopologyLayer().process(built, _done))
    assert len(prompts) == 1 and "APPROVED PLAN" in prompts[0] and "step.unreachable" in prompts[0]


def test_a_planned_approval_reviews_the_step_before_it_and_keeps_its_config():
    from app.layers.workflow.topology_layer import PLANNED_TOPOLOGY_KEY, PlanTopologyLayer

    answer = copy.deepcopy(ANSWER)
    answer["steps"][0]["next_steps"] = ["sign_off"]
    answer["steps"].insert(1, {"id": "sign_off", "type": "human_review", "parallel_group": "x",
                               "description": "Manager approves", "next_steps": ["assess", "price"],
                               "binding": {"reviewer_role": "Credit manager"}})
    ctx = _ctx(built=False)
    PlanTopologyLayer().apply(ctx, answer)
    plan = ctx.metadata[PLANNED_TOPOLOGY_KEY]
    review = next(s for s in plan["steps"] if s["id"] == "sign_off")
    assert review["config"]["review_of"] == "intake"
    assert review["config"]["reviewer_role"] == "Credit manager"
    assert review["parallel_group"] is None
    assert plan["keep_config"] == ["sign_off"]

    # StepTopology (no plan review) never offers the type: its prompt has no such option.
    from app.prompts_decisions import STEP_TOPOLOGY_SYSTEM_PROMPT

    assert "human_review" not in STEP_TOPOLOGY_SYSTEM_PROMPT


def test_plan_topology_is_off_with_plan_review(monkeypatch):
    from app.config import settings
    from app.layers.workflow.topology_layer import PlanTopologyLayer

    assert PlanTopologyLayer().should_run(_ctx(built=False))
    monkeypatch.setattr(settings, "PLAN_REVIEW", False)
    assert not PlanTopologyLayer().should_run(_ctx(built=False))


# ── Oversight is placed on the graph that exists ────────────────────────────


def _reviewed_cap():
    arch = ArchetypeSpec(primary_type="task", patterns=["tool_using_react"],
                         oversight=OversightSpec(model="human_in_the_loop",
                                                 applies_to="every_transaction",
                                                 reviewer_role="Underwriter"))
    return arch


def test_oversight_is_placed_on_the_topology_before_data_flow_exists():
    from app.layers.workflow.oversight_layer import OversightPlacementLayer
    from app.layers.workflow.topology_layer import StepTopologyLayer

    ctx = _ctx()
    ctx.workflow_spec.capabilities[4].archetype = _reviewed_cap()      # reject: reviewed
    StepTopologyLayer().apply(ctx, copy.deepcopy(ANSWER))
    assert ctx.workflow_spec.dag is None
    asyncio.run(OversightPlacementLayer().process(ctx, _done))
    topology = ctx.workflow_spec.topology
    ids = [s["id"] for s in topology["steps"]]
    assert "review_reject" in ids and topology["keep_config"] == ["review_reject"]
    reject = next(s for s in topology["steps"] if s["id"] == "reject")
    assert reject["next_steps"] == ["review_reject"] and "archetype" in reject["config"]


def test_data_flow_keeps_the_config_of_approval_steps_and_agent_types(monkeypatch):
    from app.layers.workflow.dataflow_layer import DataFlowLayer
    from app.layers.workflow.oversight_layer import OversightPlacementLayer
    from app.layers.workflow.topology_layer import StepTopologyLayer

    ctx = _ctx()
    ctx.workflow_spec.capabilities[4].archetype = _reviewed_cap()
    StepTopologyLayer().apply(ctx, copy.deepcopy(ANSWER))
    asyncio.run(OversightPlacementLayer().process(ctx, _done))
    # The data-flow model writes templates; it knows nothing of the review.
    DataFlowLayer().apply(ctx, {"steps": [
        {"id": s["id"], "config": {"query_template": "do it"}} for s in ctx.workflow_spec.topology["steps"]
    ], "input_schema": [], "variables": {}})
    dag = {s["id"]: s for s in ctx.workflow_spec.dag["steps"]}
    assert dag["review_reject"]["type"] == "human_review"
    assert dag["review_reject"]["config"]["review_of"] == "reject"
    assert dag["review_reject"]["config"]["reviewer_role"] == "Underwriter"
    assert "archetype" in dag["reject"]["config"]


# ── The blueprint ───────────────────────────────────────────────────────────


def test_the_blueprint_shows_who_does_each_step_and_what_changed():
    from app.layers.workflow.topology_layer import PLANNED_TOPOLOGY_KEY, PlanTopologyLayer
    from app.plan_review import blueprint as bp

    ctx = _ctx(built=False)
    spec = ctx.workflow_spec
    spec.capabilities[0].reuse_agent_id = "ag_old"
    spec.capabilities[1].requirement_refs = ["req:dti"]
    spec.capabilities[4].archetype = _reviewed_cap()
    spec.ledger = [{"id": "req:dti", "type": "threshold", "text": "DTI over 43% declined",
                    "quote": "DTI over 43%", "source": "request"},
                   {"id": "req:tone", "type": "constraint", "text": "Polite", "quote": "polite",
                    "source": "request"}]
    spec.data_contract = {"records": {"application": {"description": "the application", "origin": "input",
                                                      "schema": {"properties": {"dti": {"type": "number"}}}}},
                          "bindings": {"assess": {"consumes": ["application"], "produces": None}}}
    spec.inventory["all_agents"] = [{"id": "ag_old", "name": "Old intake agent"}]
    PlanTopologyLayer().apply(ctx, copy.deepcopy(ANSWER))

    plan = bp.build(ctx)
    steps = {s["id"]: s for s in plan["steps"]}
    assert steps["intake"]["origin"] == {"status": "reuse", "reuses": "Old intake agent"}
    assert steps["assess"]["performer"] == "code" and steps["assess"]["origin"]["status"] == "new"
    assert steps["price"]["origin"] == {"status": "reuse", "reuses": "catalogue_price"}
    assert steps["notify"]["performer"] == "integration"
    assert steps["decide"]["performer"] == "condition"
    assert steps["review_reject"]["performer"] == "human"           # the oversight, previewed
    assert steps["assess"]["reads"] == ["application"]
    assert {"from": "decide", "to": "reject", "label": "no"} in plan["edges"]
    assert plan["requirements"]["uncovered"] == ["req:tone"]
    assert plan["records"][0]["read_by"] == ["assess"]
    assert plan["build_summary"]["activities_to_build"] == 1
    assert plan["diff"] == {}
    # The plan itself was not changed by the preview.
    assert "review_reject" not in [s["id"] for s in ctx.metadata[PLANNED_TOPOLOGY_KEY]["steps"]]

    again = copy.deepcopy(plan)
    again["steps"] = [s for s in again["steps"] if s["id"] != "price"]
    again["steps"][0]["purpose"] = "read and check the application"
    changed = bp.diff(plan, again)
    assert changed["removed"] == ["price"] and changed["modified"] == ["intake"]


# ── Asking, changing, cancelling ────────────────────────────────────────────


class _Queue:
    """A run that can be asked: scripted answers, and what it was asked."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.asked = []

    def ask(self, kind, question, *, options, default, **kw):
        self.asked.append({"kind": kind, "question": question, "options": options,
                           "default": default, **kw})

        async def answer():
            return self.answers.pop(0)
        return answer()

    def emit(self, *a, **k):
        pass

    def put_nowait(self, event):
        pass


class _Stub(Layer):
    """A planning layer that counts its runs; decomposition sets the plan up."""

    def __init__(self, name, work=None):
        self.name = name
        self.rewindable = True
        self.runs = 0
        self.work = work

    def should_run(self, ctx):
        from app.layers.workflow.base import workflow_ready

        return workflow_ready(ctx)       # as every workflow layer does

    async def process(self, ctx, next):
        self.runs += 1
        if self.work:
            self.work(ctx)
        return await next(ctx)


def _plan_pipeline():
    from app.core.pipeline import Pipeline
    from app.layers.workflow.topology_layer import PLANNED_TOPOLOGY_KEY, PlanTopologyLayer
    from app.plan_review.layer import PlanReviewLayer

    def decompose(ctx):
        ctx.workflow_spec.capabilities = _caps()

    def plan(ctx):
        PlanTopologyLayer().apply(ctx, copy.deepcopy(ANSWER))

    layers = {"goal_decomposition": _Stub("goal_decomposition", decompose),
              "execution_mode": _Stub("execution_mode"),
              "plan_topology": _Stub("plan_topology", plan),
              "after": _Stub("after")}
    pipeline = Pipeline("t")
    for name in ("goal_decomposition", "execution_mode", "plan_topology"):
        pipeline.add(layers[name])
    pipeline.add(PlanReviewLayer())
    pipeline.add(layers["after"])
    return pipeline, layers, PLANNED_TOPOLOGY_KEY


def _run(pipeline, answers, monkeypatch, route):
    from app.core import decision

    async def fake_decide(client, **kw):
        if kw.get("phase") == "plan change routing":
            return json.dumps(route)
        return json.dumps({"requirements": [
            {"id": "manager_ok", "type": "constraint", "text": "A manager approves the payout",
             "quote": "manager approve the payout"}]})

    monkeypatch.setattr(decision, "decide", fake_decide)
    ctx = PipelineContext(query="assess loans")
    ctx.workflow_spec = WorkflowSpec(goal="assess loans", workflow_name="loans")
    ctx.workflow_spec.ledger = [{"id": "req:dti", "type": "threshold", "text": "DTI over 43%",
                                 "quote": "DTI over 43%", "source": "request"}]
    queue = _Queue(answers)
    ctx.event_queue = queue
    return asyncio.run(pipeline.execute(ctx)), queue


def test_a_change_goes_back_to_the_layer_it_affects_and_asks_again(monkeypatch):
    from app.core.stages import REWIND_COUNT_KEY
    from app.plan_review.layer import ROUNDS_KEY, STATE_KEY

    pipeline, layers, _ = _plan_pipeline()
    ctx, queue = _run(pipeline, [
        {"choice": "change", "message": "Have a manager approve the payout"},
        {"choice": "approve"},
    ], monkeypatch, {"restart_at": "execution_mode", "steps": ["reject"],
                     "checklist": ["add a manager approval"], "supersedes": ["req:dti"]})

    assert layers["goal_decomposition"].runs == 1        # not before the routed layer
    assert layers["execution_mode"].runs == 2
    assert layers["plan_topology"].runs == 2
    assert layers["after"].runs == 1                     # built once, after approval
    assert len(queue.asked) == 2 and queue.asked[1]["question"]["round"] == 2
    assert queue.asked[0]["on_timeout"] == "cancel" and queue.asked[0]["timeout"] == 1800
    # Its own budget: the checks' rewinds are untouched.
    assert ctx.metadata.get(REWIND_COUNT_KEY) is None and ctx.metadata[ROUNDS_KEY] == 1
    # The change is a requirement, carried by the step it concerns; the old one is replaced.
    spec = ctx.workflow_spec
    added = next(i for i in spec.ledger if i["source"] == "plan_review")
    assert added["id"] == "req:manager_ok"
    reject = next(c for c in spec.capabilities if c.id == "reject")
    assert "req:manager_ok" in reject.requirement_refs
    assert next(i for i in spec.ledger if i["id"] == "req:dti")["superseded_by"] == "req:manager_ok"
    history = ctx.metadata[STATE_KEY]["history"]
    assert [h["choice"] for h in history] == ["change", "approve"]
    assert history[0]["restart_at"] == "execution_mode"
    events = [e.event for e in ctx.events]
    assert events.count("plan_blueprint") == 2 and "plan_change" in events and "rewind" in events


def test_a_change_that_names_no_step_goes_back_to_decomposition(monkeypatch):
    pipeline, layers, _ = _plan_pipeline()
    _run(pipeline, [{"choice": "change", "message": "Add a fraud check"}, {"choice": "approve"}],
         monkeypatch, {"restart_at": "plan_topology", "steps": []})
    assert layers["goal_decomposition"].runs == 2


def test_after_the_last_round_only_approve_or_cancel_remain(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "PLAN_REVIEW_MAX_ROUNDS", 1)
    pipeline, layers, _ = _plan_pipeline()
    _, queue = _run(pipeline, [{"choice": "change", "message": "Add a fraud check"},
                               {"choice": "approve"}],
                    monkeypatch, {"restart_at": "plan_topology", "steps": ["reject"]})
    assert queue.asked[0]["options"] == ["approve", "change", "cancel"]
    assert queue.asked[1]["options"] == ["approve", "cancel"]
    assert layers["after"].runs == 1


def test_an_empty_change_is_asked_again(monkeypatch):
    pipeline, layers, _ = _plan_pipeline()
    _, queue = _run(pipeline, [{"choice": "change", "message": ""}, {"choice": "approve"}],
                    monkeypatch, {})
    assert len(queue.asked) == 2 and queue.asked[1]["question"]["problems"]
    assert layers["goal_decomposition"].runs == 1


def test_cancel_stops_before_anything_is_built(monkeypatch):
    from app.plan_review.layer import BLUEPRINT_KEY, CANCELLED_KEY

    pipeline, layers, _ = _plan_pipeline()
    ctx, _ = _run(pipeline, [{"choice": "cancel"}], monkeypatch, {})
    assert ctx.metadata[CANCELLED_KEY] and ctx.error
    assert ctx.metadata[BLUEPRINT_KEY]["steps"]
    assert layers["after"].runs == 0


def test_nobody_to_ask_approves(monkeypatch):
    from app.plan_review.layer import PlanReviewLayer
    from app.layers.workflow.topology_layer import PlanTopologyLayer

    ctx = _ctx(built=False)
    PlanTopologyLayer().apply(ctx, copy.deepcopy(ANSWER))
    reached = []

    async def nxt(c):
        reached.append(True)
        return c

    asyncio.run(PlanReviewLayer().process(ctx, nxt))
    assert reached and "automatically" in ctx.layer_summary("plan_review")


def test_nobody_to_ask_stops_a_plan_with_blockers(monkeypatch):
    from app.config import settings
    from app.layers.workflow.topology_layer import PlanTopologyLayer
    from app.plan_review import blueprint as bp
    from app.plan_review.layer import BLOCKED_KEY, CANCELLED_KEY, PlanReviewLayer

    real = bp.build
    monkeypatch.setattr(bp, "build", lambda c, **k: {**real(c, **k), "blockers": [
        "record writes customer_receipts, but O2C is read-only (E1)"]})
    ctx = _ctx(built=False)
    PlanTopologyLayer().apply(ctx, copy.deepcopy(ANSWER))
    reached = []

    async def nxt(c):
        reached.append(c.error)
        return c

    asyncio.run(PlanReviewLayer().process(ctx, nxt))
    assert ctx.metadata[CANCELLED_KEY] and ctx.metadata[BLOCKED_KEY]
    assert ctx.error and "read-only" in ctx.error and reached == [ctx.error]
    # Off: built anyway, as before.
    monkeypatch.setattr(settings, "PLAN_REVIEW_BLOCK_UNATTENDED", False, raising=False)
    ctx = _ctx(built=False)
    PlanTopologyLayer().apply(ctx, copy.deepcopy(ANSWER))
    asyncio.run(PlanReviewLayer().process(ctx, nxt))
    assert not ctx.error and "automatically" in ctx.layer_summary("plan_review")


def test_no_answer_takes_the_timeout_choice_not_the_recommended_one():
    from app.runs.manager import LiveRun

    run = LiveRun(id="r1", kind="workflow_plan", title="t", request={})
    answer = asyncio.run(run.ask("plan_review", {"title": "Review"}, options=["approve", "change", "cancel"],
                                 default="approve", timeout=0.2, on_timeout="cancel"))
    assert answer == {"choice": "cancel"}
    asked = json.loads(next(p for _, e, p in run.events if e == "decision_required"))
    assert asked["recommended"] == "approve" and asked["on_timeout"] == "cancel"


# ── Prerequisites are not asked again ───────────────────────────────────────


def test_settled_prerequisites_are_recalled_for_the_same_need():
    from app.build_prereqs.layer import MEMORY_KEY, recall, remember
    from app.build_prereqs.models import PrereqItem

    ctx = PipelineContext(query="q")
    first = [PrereqItem(key="crm_key", category="credential", name="CRM_API_KEY", label="CRM key",
                        status="vault", secret_id="s1", secret_name="CRM_API_KEY"),
             PrereqItem(key="db", category="database", engine="postgresql", tables=["orders"],
                        status="database", connection_id="c1", connection_name="O2C"),
             PrereqItem(key="unsettled", category="information", label="Region")]
    remember(ctx, first)
    assert len(ctx.metadata[MEMORY_KEY]) == 2

    # The model names the same needs differently the second time.
    again = [PrereqItem(key="crm_api_key", category="credential", name="CRM_API_KEY"),
             PrereqItem(key="orders_db", category="database", engine="postgresql",
                        tables=["orders", "customers"]),
             PrereqItem(key="new", category="credential", name="SLACK_TOKEN")]
    assert recall(ctx, again) == 2
    assert again[0].status == "vault" and again[0].secret_id == "s1"
    assert again[1].connection_name == "O2C"
    assert not again[2].settled


def test_rewinds_keep_the_review_and_prerequisite_state():
    from app.core.stages import PERSISTENT_KEYS
    import app.build_prereqs.layer  # noqa: F401
    import app.plan_review.layer  # noqa: F401

    assert {"_plan_review", "_plan_review_rounds", "_prerequisite_memory"} <= PERSISTENT_KEYS


def test_review_stage_sits_between_planning_and_building():
    from app.layers import workflow_pipeline

    names = workflow_pipeline.layer_names
    assert names.index("pattern_expansion") < names.index("plan_topology") \
        < names.index("plan_review") < names.index("database_queries") \
        < names.index("step_topology")
