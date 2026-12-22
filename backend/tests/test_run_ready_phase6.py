"""Phase 6 of the run-ready plan: independent planning layers run at the same time
(docs/RUN_READY_WORKFLOW_PLAN.md §10)."""

from __future__ import annotations

import asyncio
import copy
import inspect
import re
import time

import pytest

from app.core.context import PipelineContext
from app.core.layer import Layer
from app.core.specs import CapabilitySpec, WorkflowSpec


class Step(Layer):
    """A stub layer: waits, records, writes its own value."""

    def __init__(self, name, *, reads=(), writes=(), wait=0.0, log=None, fail=False, stop=False,
                 action=None):
        self.name = name
        self.reads = tuple(reads) or ("plan",)
        self.writes = tuple(writes) or (f"meta.{name}",)
        self.wait, self.log, self.fail, self.stop, self.action = wait, log, fail, stop, action

    async def process(self, ctx, next):
        if self.log is not None:
            self.log.append(("start", self.name))
        await asyncio.sleep(self.wait)
        if self.action:
            await self.action(ctx)
        if self.fail:
            raise RuntimeError(f"{self.name} broke")
        ctx.metadata[self.name] = f"{self.name} done"
        if self.log is not None:
            self.log.append(("end", self.name))
        if self.stop:
            return ctx
        return await next(ctx)


def _ctx():
    ctx = PipelineContext(query="q")
    ctx.workflow_spec = WorkflowSpec(goal="q", workflow_name="w", capabilities=[])
    return ctx


async def _done(c):
    return c


def _group(*lanes):
    from app.core.concurrent import Concurrent, Lane

    return Concurrent("g", [Lane(f"l{i}", f"Lane {i}", list(layers)) for i, layers in enumerate(lanes)])


@pytest.fixture
def parallel(monkeypatch):
    from app.config import settings

    def set_to(on: bool):
        monkeypatch.setattr(settings, "PIPELINE_PARALLEL", on, raising=False)
    set_to(True)
    return set_to


# ── Declared independence ───────────────────────────────────────────────────


def test_lanes_that_share_data_are_refused():
    from app.core.concurrent import Concurrent, Lane, clashes

    a = Lane("a", "A", [Step("x", writes=("data_contract",))])
    b = Lane("b", "B", [Step("y", reads=("data_contract",))])
    assert clashes([a, b]) == ["lane 'a' writes 'data_contract', which lane 'b' also uses"]
    with pytest.raises(ValueError, match="not safe"):
        Concurrent("g", [a, b])


def test_a_layer_that_declares_nothing_cannot_join_a_group():
    from app.core.concurrent import Lane, clashes

    class Silent(Layer):
        name = "silent"

        async def process(self, ctx, next):
            return await next(ctx)

    found = clashes([Lane("a", "A", [Silent()]), Lane("b", "B", [Step("y")])])
    assert "declares nothing it reads or writes" in found[0]


def test_appending_to_a_shared_list_is_not_a_clash():
    from app.core.concurrent import Lane, clashes

    a = Step("x")
    a.appends = ("meta.build_issues",)
    b = Step("y")
    b.appends = ("meta.build_issues",)
    assert clashes([Lane("a", "A", [a]), Lane("b", "B", [b])]) == []


def test_the_build_lanes_are_declared_independent():
    from app.core.concurrent import clashes
    from app.layers import workflow_pipeline

    group = next(l for l in workflow_pipeline._layers if getattr(l, "lanes", None))
    assert group.name == "build_lanes"
    assert [[l.name for l in lane.layers] for lane in group.lanes] == [
        ["api_steps", "expression_steps", "activity_gap", "activity_chain_check"],
        ["agent_design", "agent_rule_selection", "agent_provisioning"]]
    assert clashes(group.lanes) == []


_META = re.compile(r"""metadata(?:\[|\.get\(|\.setdefault\(|\.pop\()\s*(?:"([a-z_]+)"|([A-Z_]+_KEY))""")


def _meta_keys(module) -> set[str]:
    source = inspect.getsource(module)
    keys = set()
    for literal, constant in _META.findall(source):
        value = literal or getattr(module, constant, None)
        if value is None:
            # A constant imported into a function: look in the modules this one names.
            for name in re.findall(r"from (app\.[\w.]+) import [^\n]*\b" + constant, source):
                value = getattr(__import__(name, fromlist=[constant]), constant, None) or value
        if isinstance(value, str):
            keys.add(value)
    return keys


def test_every_metadata_key_a_lane_layer_touches_is_declared():
    """The declarations stay true: each lane module's metadata keys are declared
    by a layer of its lane (read, written or appended to)."""
    import importlib

    from app.layers import workflow_pipeline

    group = next(l for l in workflow_pipeline._layers if getattr(l, "lanes", None))
    for lane in group.lanes:
        declared = set()
        for layer in lane.layers:
            declared |= {r.split(".", 1)[1] for r in (*layer.reads, *layer.writes, *layer.appends)
                         if r.startswith("meta.")}
        for layer in lane.layers:
            module = importlib.import_module(type(layer).__module__)
            undeclared = _meta_keys(module) - declared - _NOT_PLAN_DATA
            assert not undeclared, f"{layer.name} touches undeclared metadata: {sorted(undeclared)}"


#: Keys these modules touch that are not data another lane uses: the knowledge
#: usage tallies are appended to by both (declared as appends under their
#: package names), and the database context is the input schema layer's own.
_NOT_PLAN_DATA = {"unresolved_postconditions", "_repair_issues", "scenario_db", "database_context"}


# ── Running together ────────────────────────────────────────────────────────


def test_lanes_run_at_the_same_time_and_next_runs_once_after_all(parallel):
    log = []
    group = _group([Step("a1", wait=0.4, log=log), Step("a2", log=log)],
                   [Step("b1", wait=0.4, log=log)])
    calls = []

    async def next_(c):
        calls.append(c)
        return c

    started = time.monotonic()
    ctx = asyncio.run(group.process(_ctx(), next_))
    took = time.monotonic() - started
    assert took < 0.65, took                               # not 0.8: the waits overlapped
    assert log[:2] == [("start", "a1"), ("start", "b1")]
    assert log.index(("end", "a1")) < log.index(("start", "a2"))   # in order within a lane
    assert len(calls) == 1 and ctx.metadata["a2"] == "a2 done" and ctx.metadata["b1"] == "b1 done"


def test_with_the_setting_off_the_lanes_run_one_after_another(parallel):
    parallel(False)
    log = []
    group = _group([Step("a1", wait=0.05, log=log), Step("a2", log=log)], [Step("b1", log=log)])
    asyncio.run(group.process(_ctx(), _done))
    assert [n for e, n in log if e == "start"] == ["a1", "a2", "b1"]


def test_parallel_and_sequential_give_the_same_plan(parallel):
    def build():
        async def assess(ctx):
            ctx.workflow_spec.capabilities.append(CapabilitySpec(id="assess", name="A", purpose="p"))

        async def agent(ctx):
            ctx.metadata.setdefault("tool_rationale", {})["decide"] = "r"

        return _group([Step("a1", wait=0.02, action=assess), Step("a2")],
                      [Step("b1", action=agent), Step("b2", wait=0.01)])

    results = []
    for on in (True, False):
        parallel(on)
        ctx = asyncio.run(build().process(_ctx(), _done))
        results.append((copy.deepcopy(ctx.metadata), [c.id for c in ctx.workflow_spec.capabilities]))
    assert results[0] == results[1]


def test_a_failing_lane_stops_the_others_starting_another_layer(parallel):
    log = []
    group = _group([Step("a1", fail=True, log=log)],
                   [Step("b1", wait=0.1, log=log), Step("b2", log=log)])
    ctx = _ctx()
    with pytest.raises(RuntimeError, match="a1 broke"):
        asyncio.run(group.process(ctx, _done))
    assert ("end", "b1") in log                  # the layer it was in finished
    assert ("start", "b2") not in log            # but no other started


def test_a_rollback_in_one_lane_waits_for_the_others_and_removes_their_items_too(parallel, monkeypatch):
    from app.layers.workflow import plan_control

    removed = []

    async def remove(ctx, item):
        removed.append(item["name"])
        return "deleted"

    monkeypatch.setattr(plan_control, "_remove", remove)

    async def roll_back(ctx):
        await plan_control.roll_back_plan(ctx, "activities could not be built")
        assert removed == []                     # deferred: the agent lane is still creating

    async def create(ctx):
        plan_control.record_created(ctx, "agent", "ag_1", "Decider")

    log = []
    group = _group([Step("activities", action=roll_back, log=log)],
                   [Step("agents", wait=0.1, action=create, log=log), Step("more_agents", log=log)])
    ctx = asyncio.run(group.process(_ctx(), _done))
    assert removed == ["Decider"]
    assert ctx.metadata.get(plan_control.ROLLED_BACK_KEY) is True
    assert ctx.error.startswith("Rolled back at your request")
    assert ("start", "more_agents") not in log


def test_a_rewind_asked_for_inside_a_lane_reruns_the_group(parallel):
    from app.core.pipeline import Pipeline
    from app.core.stages import request_rewind

    runs = []

    class Rewindable(Step):
        rewindable = True

        async def process(self, ctx, next):
            runs.append(self.name)
            return await next(ctx)

    class Check(Layer):
        name = "check"

        async def process(self, ctx, next):
            if len(runs) < 3:
                request_rewind(ctx, from_layer=self.name, issues_by_layer={"inputs": ["fix the inputs"]},
                               reason="bad inputs")
                return ctx
            return await next(ctx)

    pipeline = Pipeline("t")
    pipeline.add(_group([Rewindable("inputs")], [Step("guard")]))
    pipeline.add(Check())
    ctx = asyncio.run(pipeline.execute(_ctx()))
    assert runs == ["inputs", "inputs", "inputs"]          # the first run, then two rewinds
    assert ctx.metadata.get("_repair_issues", {}).get("inputs") == ["fix the inputs"]


def test_layer_names_list_a_groups_layers_in_its_place():
    from app.core.pipeline import Pipeline

    pipeline = Pipeline("t")
    pipeline.add(Step("first"))
    pipeline.add(_group([Step("a")], [Step("b")]))
    pipeline.add(Step("last"))
    assert pipeline.layer_names == ["first", "a", "b", "last"]


def test_the_timeline_gets_each_lane_with_its_layers():
    entry = _group([Step("a1"), Step("a2")], [Step("b1")]).describe()
    assert [(b["name"], b["label"], [c["name"] for c in b["children"]]) for b in entry["concurrent"]] == [
        ("g:l0", "Lane 0", ["a1", "a2"]), ("g:l1", "Lane 1", ["b1"])]


# ── Questions ───────────────────────────────────────────────────────────────


def test_questions_from_two_lanes_are_asked_one_at_a_time_with_the_lane(parallel):
    from app.runs.manager import LiveRun

    run = LiveRun(id="r", kind="workflow_plan", title="t", request={})
    asked = []

    def ask_in(name):
        async def action(ctx):
            asked.append(await run.ask("build_failed", {"title": name}, options=["retry", "manual"],
                                       default="manual", timeout=5))
        return action

    async def answer_each():
        for _ in range(2):
            while True:
                waiting = [(d, f) for d, (_, f) in run._decisions.items() if not f.done()]
                if waiting:
                    break
                await asyncio.sleep(0.01)
            assert len(waiting) == 1             # never two open questions
            run.answer(waiting[0][0], "retry")
            await asyncio.sleep(0.01)

    async def main():
        group = _group([Step("a", action=ask_in("from activities"))],
                       [Step("b", action=ask_in("from agents"))])
        await asyncio.gather(group.process(_ctx(), _done), answer_each())

    asyncio.run(main())
    lanes = [p for (_, e, p) in run.events if e == "decision_required"]
    assert len(lanes) == 2 and all('"lane": "Lane ' in p for p in lanes)
    assert [a["choice"] for a in asked] == ["retry", "retry"]


# ── The hand-over ───────────────────────────────────────────────────────────


class Inner(Layer):
    """Stands in for design / rules / provisioning: records what it was shown."""

    def __init__(self, name, seen, provision=False):
        self.name, self.seen, self.provision = name, seen, provision

    async def process(self, ctx, next):
        agents = [c.id for c in ctx.workflow_spec.capabilities if c.kind == "agent"]
        self.seen.append((self.name, agents))
        if self.provision:
            ctx.workflow_spec.provisioned_agents = [{"capability_id": a, "agent_id": f"ag_{a}"}
                                                    for a in agents]
        return await next(ctx)


def _handover_ctx():
    from app.layers.workflow.tool_gap_layer import HANDED_TO_AGENT_KEY

    ctx = _ctx()
    ctx.workflow_spec.capabilities = [
        CapabilitySpec(id="decide", name="Decide", purpose="p", kind="agent"),
        CapabilitySpec(id="assess", name="Assess", purpose="p", kind="agent"),     # handed over
        CapabilitySpec(id="notify", name="Notify", purpose="p", kind="agent"),     # its creation failed
        CapabilitySpec(id="price", name="Price", purpose="p", kind="activity"),
    ]
    ctx.workflow_spec.provisioned_agents = [{"capability_id": "decide", "agent_id": "ag_decide"}]
    ctx.metadata[HANDED_TO_AGENT_KEY] = ["assess"]
    return ctx


def test_the_handover_makes_agents_for_exactly_the_steps_handed_over():
    from app.layers.workflow.handover_layer import AgentHandoverLayer

    seen = []
    layer = AgentHandoverLayer(Inner("design", seen), Inner("rules", seen), Inner("provision", seen, True))
    ctx = asyncio.run(layer.process(_handover_ctx(), _done))
    assert seen == [("design", ["assess"]), ("rules", ["assess"]), ("provision", ["assess"])]
    assert ctx.workflow_spec.provisioned_agents == [{"capability_id": "decide", "agent_id": "ag_decide"},
                                                    {"capability_id": "assess", "agent_id": "ag_assess"}]
    assert [c.id for c in ctx.workflow_spec.capabilities] == ["decide", "assess", "notify", "price"]


def test_with_nothing_handed_over_the_handover_does_nothing():
    from app.layers.workflow.handover_layer import AgentHandoverLayer
    from app.layers.workflow.tool_gap_layer import HANDED_TO_AGENT_KEY

    seen = []
    ctx = _handover_ctx()
    ctx.metadata[HANDED_TO_AGENT_KEY] = []
    AgentHandoverLayer(Inner("design", seen), Inner("rules", seen), Inner("provision", seen, True))
    asyncio.run(AgentHandoverLayer(Inner("design", seen), Inner("rules", seen),
                                   Inner("provision", seen, True)).process(ctx, _done))
    assert seen == [] and len(ctx.workflow_spec.provisioned_agents) == 1


def test_the_chain_checks_corrections_reach_the_runs_after_the_group():
    from app.layers.workflow.chain_check_layer import CORRECTIONS_KEY
    from app.layers.workflow.handover_layer import AgentHandoverLayer
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY

    ctx = _handover_ctx()
    ctx.metadata[SCENARIO_BLUEPRINT_KEY] = [{"name": "Typical", "records": {"r": 1}}]
    ctx.metadata[CORRECTIONS_KEY] = [{"name": "Typical", "records": {"r": 2}}]
    seen = []
    asyncio.run(AgentHandoverLayer(Inner("d", seen), Inner("r", seen), Inner("p", seen, True))
                .process(ctx, _done))
    assert ctx.metadata[SCENARIO_BLUEPRINT_KEY] == [{"name": "Typical", "records": {"r": 2}}]
    assert CORRECTIONS_KEY not in ctx.metadata


def test_handing_a_step_to_an_agent_is_recorded():
    from types import SimpleNamespace

    from app.layers.workflow.tool_gap_layer import HANDED_TO_AGENT_KEY, hand_to_agent

    ctx = _ctx()
    cap = CapabilitySpec(id="assess", name="Assess", purpose="p", kind="activity")
    hand_to_agent(ctx, cap, SimpleNamespace(message="no code"))
    assert cap.kind == "agent" and ctx.metadata[HANDED_TO_AGENT_KEY] == ["assess"]


# ── The requirements, read in the background ────────────────────────────────


def test_the_requirements_are_read_while_knowledge_is_looked_up(parallel, monkeypatch):
    from app.layers.workflow.ledger_layer import RequirementLedgerLayer, RequirementPrefetchLayer
    from app.requirements import ledger

    calls = []

    async def extract(client, text, source="request", taken=None):
        calls.append(text)
        await asyncio.sleep(0.4)
        return {"items": [{"id": "req:a", "type": "rule", "text": "t", "quote": "q"}],
                "summary": "", "dropped": []}

    monkeypatch.setattr(ledger, "extract", extract)
    ctx = _ctx()
    ctx.workflow_spec.goal = "Approve loans under 43% DTI."

    async def knowledge_then_ledger(c):
        await asyncio.sleep(0.4)                 # the knowledge lookups, meanwhile
        return await RequirementLedgerLayer().process(c, _done)

    started = time.monotonic()
    asyncio.run(RequirementPrefetchLayer().process(ctx, knowledge_then_ledger))
    assert time.monotonic() - started < 0.7         # overlapped (0.4), not one after the other (0.8)
    assert calls == ["Approve loans under 43% DTI."]  # read once
    assert [i["id"] for i in ctx.workflow_spec.ledger] == ["req:a"]


def test_a_background_read_of_another_goal_is_not_used(parallel, monkeypatch):
    from app.layers.workflow.ledger_layer import RequirementLedgerLayer, RequirementPrefetchLayer
    from app.requirements import ledger

    calls = []

    async def extract(client, text, source="request", taken=None):
        calls.append(text)
        return {"items": [], "summary": "", "dropped": []}

    monkeypatch.setattr(ledger, "extract", extract)
    ctx = _ctx()
    ctx.workflow_spec.goal = "first"

    async def change_goal(c):
        await asyncio.sleep(0)
        c.workflow_spec.goal = "second"
        return await RequirementLedgerLayer().process(c, _done)

    asyncio.run(RequirementPrefetchLayer().process(ctx, change_goal))
    assert calls[-1] == "second"


def test_the_background_read_starts_before_the_knowledge_layers():
    from app.layers import workflow_pipeline

    names = workflow_pipeline.layer_names
    assert names.index("requirement_prefetch") < names.index("knowledge_context") \
        < names.index("requirement_ledger")
