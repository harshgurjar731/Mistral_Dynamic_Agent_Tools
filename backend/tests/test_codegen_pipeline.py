"""The code-requirement pipeline R1–R8, with scripted decisions and a stub tool service."""

import asyncio
import json

import pytest

from app.core.specs import CodeNeed
from app.layers.codegen import contracts, layers, pipeline

GST_REQ = {
    "name": "apply_gst",
    "description": "Apply 18% GST to a subtotal; return gst_amount and grand_total rounded to 2 dp.",
    "kind": "pure",
    "input_schema": {"type": "object", "properties": {
        "subtotal": {"type": "number", "description": "Pre-tax amount"}}, "required": ["subtotal"]},
    "output_schema": {"type": "object", "properties": {
        "gst_amount": {"type": "number"}, "grand_total": {"type": "number"}},
        "required": ["gst_amount", "grand_total"]},
    "examples": [
        {"input": {"subtotal": 100}, "output": {"gst_amount": 18.0, "grand_total": 118.0}},
        {"input": {"subtotal": 200}, "output": {"gst_amount": 36.0, "grand_total": 236.0}},
    ],
    "api_details": "No external API. This is a pure computation using the standard library.",
}


class Stub:
    """Scripted decide() answers per phase, and a fake tool service.

    An executed build answers its worked examples correctly, except the first
    ``broken`` builds, which return an error envelope when run.
    """

    def __init__(self, answers=None, builds=None, catalogue=None, broken=0):
        self.answers = {k: list(v) if isinstance(v, list) else [v] for k, v in (answers or {}).items()}
        self.builds = list(builds or [{"status": "approved", "tool_id": 11, "version": 1}])
        self.catalogue = catalogue or []
        self.phases: list[str] = []
        self.prompts: list[str] = []
        self.submitted: list[dict] = []
        self.broken = broken
        self.executed: list[tuple] = []
        self.rejected: list[int] = []

    async def decide(self, client, *, system, user, phase, route=None, **_):
        self.phases.append(phase)
        self.prompts.append(user)
        queue = self.answers.get(phase)
        if not queue:
            raise AssertionError(f"unexpected decision '{phase}'")
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        return json.dumps(answer)

    async def run_synthesis(self, spec, on_event=None):
        self.submitted.append(spec)
        build = dict(self.builds.pop(0) if len(self.builds) > 1 else self.builds[0])
        build.setdefault("tool_name", spec["name"])
        if on_event:
            on_event({"stage": "verify", "message": "verified"})
        return build

    async def list_tools(self):
        return self.catalogue

    async def execute_tool(self, name, arguments, version=None):
        self.executed.append((name, arguments, version))
        if len(self.submitted) <= self.broken:
            return {"result": {"status": "error", "message": "NameError: round2"}}
        for example in self.submitted[-1].get("examples") or []:
            if example.get("input") == arguments:
                return {"result": {"status": "success", "data": example.get("output")}}
        return {"result": {"status": "success", "data": {}}}

    async def reject_tool(self, tool_id):
        self.rejected.append(tool_id)
        return {"status": "rejected", "message": "Tool rejected"}


@pytest.fixture(autouse=True)
def safety_rules(monkeypatch):
    """Tool safety rules as configured: none on (the shipped default), unless a
    test switches some on with ``safety_rules(...)``."""
    from app.safety import store as safety_store

    active: list[dict] = []
    monkeypatch.setattr(safety_store, "rules_for",
                        lambda point: [r for r in active if point in r["applies_to"]])

    def switch_on(strictness="standard", points=tuple(safety_store.POINTS)):
        active[:] = [{**r, "enabled": True, "strictness": strictness, "applies_to": list(points),
                      "builtin": True} for r in safety_store.BUILTIN]
    return switch_on


@pytest.fixture
def stub(monkeypatch):
    def install(**kw):
        s = Stub(**kw)
        monkeypatch.setattr(layers, "decide", s.decide)
        from app.services import tool_resolver as tr
        from app.services import tool_registry

        monkeypatch.setattr(tr.tool_resolver, "run_synthesis", s.run_synthesis)
        monkeypatch.setattr(tr.tool_resolver, "list_tools", s.list_tools)
        monkeypatch.setattr(tr.tool_resolver, "execute_tool", s.execute_tool)
        monkeypatch.setattr(tr.tool_resolver, "reject_tool", s.reject_tool)

        async def no_refresh():
            return None

        monkeypatch.setattr(tool_registry, "refresh_dynamic_tools", no_refresh)
        return s
    return install


def _run(need, **kw):
    return asyncio.run(pipeline.resolve_code_need(need, client=object(), **kw))


def _activity_need(outputs=("gst_amount", "grand_total")):
    return CodeNeed(purpose="activity", origin="workflow", intent="apply GST", name_hint="apply_gst",
                    capability={"id": "gst", "name": "apply_gst", "purpose": "apply GST",
                                "inputs": ["subtotal"], "outputs": list(outputs)})


def test_explicit_tool_request_goes_through_every_layer(stub):
    s = stub(answers={
        "normalise need": {"name": "word_count", "summary": "count words"},
        "spec authoring": {**GST_REQ, "name": "word_count", "output_schema": None, "examples": []},
    })
    resolution = _run(CodeNeed(purpose="tool", origin="explicit", intent="count words in text"))
    assert resolution.status == "built" and resolution.name == "word_count"
    # No safety rule is on by default, so nothing is screened.
    assert s.phases == ["normalise need", "spec authoring"]


def test_screen_runs_when_rules_are_on(stub, safety_rules):
    safety_rules()
    s = stub(answers={
        "normalise need": {"name": "word_count", "summary": "count words"},
        "policy gate": {"violations": []},
        "spec authoring": {**GST_REQ, "name": "word_count", "output_schema": None, "examples": []},
    })
    resolution = _run(CodeNeed(purpose="tool", origin="explicit", intent="count words in text"))
    assert resolution.status == "built"
    assert s.phases == ["normalise need", "policy gate", "spec authoring"]
    assert s.submitted[0]["purpose"] == "tool"


def test_activity_missing_capability_output_is_reauthored(stub):
    incomplete = {**GST_REQ, "output_schema": {"type": "object", "properties": {"gst_amount": {"type": "number"}}}}
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": [incomplete, GST_REQ]})
    resolution = _run(_activity_need())
    assert resolution.status == "built"
    assert s.phases.count("spec authoring") == 2
    assert len(s.submitted) == 1, "the incomplete spec must never reach the tool service"
    assert set(s.submitted[0]["output_schema"]["properties"]) == {"gst_amount", "grand_total"}


def test_tool_service_rejection_is_reauthored(stub):
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ},
             builds=[{"status": "spec_invalid", "issues": ["example_1: expected 18.0 but 20.0"]},
                     {"status": "approved", "tool_id": 3, "version": 2}])
    resolution = _run(_activity_need())
    assert resolution.status == "built" and resolution.version == 2
    assert s.phases.count("spec authoring") == 2 and len(s.submitted) == 2


def test_reauthoring_is_bounded(stub):
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ},
             builds=[{"status": "spec_invalid", "issues": ["still wrong"]}])
    resolution = _run(_activity_need())
    assert resolution.status == "failed" and "still wrong" in resolution.message
    assert len(s.submitted) == layers.MAX_REAUTHORS + 1


def test_existing_activity_is_reused(stub):
    catalogue = [{"id": 5, "name": "apply_gst", "purpose": "activity", "status": "approved",
                  "is_active": True, "version_no": 4,
                  "schema": {"function": {"name": "apply_gst", "description": "GST",
                                          "parameters": {"properties": {}}}},
                  "output_schema": GST_REQ["output_schema"]}]
    s = stub(answers={"policy gate": {"allowed": True},
                      "reuse resolution": {"action": "exists", "existing_name": "apply_gst",
                                           "reason": "same calculation"}},
             catalogue=catalogue)
    resolution = _run(_activity_need())
    assert resolution.status == "reused" and resolution.version == 4
    assert resolution.output_schema == GST_REQ["output_schema"]
    assert s.submitted == []


def test_tools_are_not_offered_as_activities(stub):
    catalogue = [{"id": 5, "name": "apply_gst", "purpose": "tool", "status": "approved", "is_active": True,
                  "schema": {"function": {"name": "apply_gst"}}}]
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ}, catalogue=catalogue)
    resolution = _run(_activity_need())
    assert "reuse resolution" not in s.phases
    # …and the new activity may not take the tool's name.
    assert resolution.name == "apply_gst_2"


def test_policy_block_stops_before_authoring(stub, safety_rules):
    safety_rules("standard")
    s = stub(answers={"normalise need": {"name": "run_shell"},
                      "policy gate": {"violations": [{"rule": "no_arbitrary_code",
                                                      "confidence": "high",
                                                      "why": "executes shell commands"}]}})
    resolution = _run(CodeNeed(purpose="tool", origin="explicit", intent="run any shell command"))
    assert resolution.status == "blocked" and "shell" in resolution.message
    assert "spec authoring" not in s.phases


def test_strictness_decides_what_blocks(stub, safety_rules):
    unsure = {"violations": [{"rule": "no_arbitrary_code", "confidence": "medium", "why": "maybe"}]}
    # Standard blocks a clear violation only: a "medium" one is a warning.
    safety_rules("standard")
    stub(answers={"normalise need": {"name": "x"}, "policy gate": unsure, "spec authoring": GST_REQ})
    assert _run(CodeNeed(purpose="tool", origin="explicit", intent="x")).status == "built"
    # Strict blocks it.
    safety_rules("strict")
    stub(answers={"normalise need": {"name": "x"}, "policy gate": unsure, "spec authoring": GST_REQ})
    assert _run(CodeNeed(purpose="tool", origin="explicit", intent="x")).status == "blocked"
    # Advise never blocks, even when sure.
    safety_rules("advise")
    sure = {"violations": [{"rule": "no_arbitrary_code", "confidence": "high", "why": "yes"}]}
    stub(answers={"normalise need": {"name": "x"}, "policy gate": sure, "spec authoring": GST_REQ})
    assert _run(CodeNeed(purpose="tool", origin="explicit", intent="x")).status == "built"


def test_violation_of_an_unconfigured_rule_is_ignored(stub, safety_rules):
    safety_rules("strict")
    stub(answers={"normalise need": {"name": "validate_text"}, "spec authoring": GST_REQ,
                  "policy gate": {"violations": [{"rule": "validates arbitrary strings",
                                                  "confidence": "high", "why": "unsafe input"}]}})
    assert _run(CodeNeed(purpose="tool", origin="explicit", intent="validate text")).status == "built"


def test_rules_apply_only_where_chosen(stub, safety_rules):
    # On for activity builds only: an agent tool is not screened.
    safety_rules("strict", points=("screen_activity_build",))
    s = stub(answers={"normalise need": {"name": "word_count"}, "spec authoring": GST_REQ})
    _run(CodeNeed(purpose="tool", origin="explicit", intent="count words"))
    assert "policy gate" not in s.phases


def test_policy_gate_fails_closed_only_for_strict_rules(stub, safety_rules):
    safety_rules("strict")
    s = stub(answers={"normalise need": {"name": "x"}})
    s.answers["policy gate"] = []  # decide() will raise
    resolution = _run(CodeNeed(purpose="tool", origin="explicit", intent="something"))
    assert resolution.status == "blocked" and resolution.reason == "policy_unavailable"

    safety_rules("standard")
    s = stub(answers={"normalise need": {"name": "x"}, "spec authoring": GST_REQ})
    s.answers["policy gate"] = []
    assert _run(CodeNeed(purpose="tool", origin="explicit", intent="something")).status == "built"


def test_runtime_recovery_rebuilds_the_stored_requirement_verbatim(stub):
    s = stub()
    need = CodeNeed(purpose="activity", origin="runtime", name_hint="apply_gst",
                    requirement={**GST_REQ, "purpose": "activity"})
    resolution = _run(need)
    assert resolution.status == "built"
    assert s.phases == [], "a stored requirement is not re-screened, re-matched or re-authored"
    assert s.submitted[0]["examples"] == GST_REQ["examples"]


def test_preflight_fixes_types_and_rejects_inconsistent_examples(stub):
    bad = {**GST_REQ,
           "input_schema": {"type": "object", "properties": {"subtotal": {"type": "float", "description": "x"}},
                            "required": ["subtotal", "ghost"]},
           "examples": [{"input": {"subtotal": "100"}, "output": {"gst_amount": 18.0}},
                        {"input": {"subtotal": 1}, "output": {"gst_amount": 0.18}}]}
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": [bad, GST_REQ]})
    resolution = _run(_activity_need())
    assert resolution.status == "built" and s.phases.count("spec authoring") == 2
    second_author_prompt = [p for ph, p in zip(s.phases, s.prompts) if ph == "spec authoring"][1]
    assert "previous specification was rejected" in second_author_prompt
    assert "example 1 input" in second_author_prompt
    assert s.submitted[0]["input_schema"]["properties"]["subtotal"]["type"] == "number"


def test_output_reference_contract_check():
    dag = {"steps": [
        {"id": "gst", "type": "tool", "config": {"tool_name": "apply_gst"}},
        {"id": "letter", "type": "agent", "config": {
            "query_template": "Total {{step_gst_output.grand_total}} tax {{step_gst_output.tax}}"}},
    ]}
    issues = contracts.check_output_references(dag, {"gst": GST_REQ["output_schema"]})
    assert len(issues) == 1 and issues[0]["field"] == "tax" and issues[0]["step_id"] == "letter"
    assert contracts.check_output_references(dag, {}) == []


def test_resolve_many_does_not_double_claim_a_name(stub):
    stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ})

    async def go():
        return await pipeline.resolve_code_needs([_activity_need(), _activity_need()],
                                                 client=object(), concurrency=1)

    first, second = asyncio.run(go())
    assert {first.name, second.name} == {"apply_gst", "apply_gst_2"}


# ── R7b: smoke test and rollback ────────────────────────────────────────────


def test_built_activity_is_smoke_tested_against_its_examples(stub):
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ})
    resolution = _run(_activity_need())
    assert resolution.status == "built" and s.rejected == []
    assert [e[1] for e in s.executed] == [ex["input"] for ex in GST_REQ["examples"]]
    assert all(e[2] == 1 for e in s.executed), "the version just built is the one executed"


def test_broken_build_is_rolled_back_and_rebuilt(stub):
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ},
             builds=[{"status": "approved", "tool_id": 11, "version": 1},
                     {"status": "approved", "tool_id": 12, "version": 2}], broken=1)
    resolution = _run(_activity_need())
    assert resolution.status == "built" and resolution.version == 2
    assert s.rejected == [11], "the broken version is rolled back"
    assert len(s.submitted) == 2
    second_author_prompt = [p for ph, p in zip(s.phases, s.prompts) if ph == "spec authoring"][1]
    assert "failed when executed" in second_author_prompt


def test_build_that_stays_broken_fails_rolled_back_but_retryable(stub):
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ}, broken=99)
    resolution = _run(_activity_need())
    assert resolution.status == "failed" and resolution.rolled_back
    assert "rolled back" in resolution.message
    assert len(s.rejected) == layers.MAX_REAUTHORS + 1, "every broken version is rolled back"
    assert resolution.retry_requirement and resolution.retry_requirement["name"] == "apply_gst"


def test_a_runner_outage_keeps_the_version_and_stops(stub, monkeypatch):
    """Receive-and-verify: the runner had no docker command, so every activity
    that passed its tests was rolled back as "built broken" and re-authored,
    for hours. A runner that cannot start code is the platform, not the code."""
    s = stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ})

    async def runner_down(name, arguments, version=None):
        s.executed.append((name, arguments, version))
        return {"result": {"status": "error", "error_type": "runner_unavailable",
                           "message": f"{name} could not run: The runner cannot use 'gvisor' isolation: "
                                      "Docker is not installed or not on PATH."}}

    from app.services import tool_resolver as tr

    monkeypatch.setattr(tr.tool_resolver, "execute_tool", runner_down)
    resolution = _run(_activity_need())
    assert resolution.status == "failed" and not resolution.rolled_back
    assert s.rejected == [], "the version that passed its tests is kept"
    assert len(s.submitted) == 1, "no re-authoring or rebuild against a broken runner"
    assert len(s.executed) == 1, "the first call that shows the runner is down stops the check"
    assert "Docker is not installed" in resolution.message and "reuses" in resolution.message
    assert resolution.retry_requirement and resolution.retry_requirement["name"] == "apply_gst", \
        "the same specification can be retried, and the Tool Service reuses the kept version"


def test_tool_service_outage_keeps_the_checked_requirement(stub):
    stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ},
         builds=[{"status": "error", "message": "Tool Service unreachable"}])
    resolution = _run(_activity_need())
    assert resolution.status == "failed" and not resolution.rolled_back
    # Under contract v3 each example also says where it came from (spec v3 provenance).
    assert [{k: v for k, v in e.items() if k != "provenance"}
            for e in resolution.retry_requirement["examples"]] == GST_REQ["examples"]


def test_unsound_spec_has_nothing_to_retry_from(stub):
    stub(answers={"policy gate": {"allowed": True}, "spec authoring": GST_REQ},
         builds=[{"status": "spec_invalid", "issues": ["still wrong"]}])
    resolution = _run(_activity_need())
    assert resolution.status == "failed" and resolution.retry_requirement is None


def test_only_pure_side_effect_free_code_is_executed_for_real():
    from app.core.specs import CodeRequirement
    from app.layers.codegen.smoke import smoke_testable

    assert smoke_testable(CodeRequirement(kind="pure", side_effects="none"))
    assert not smoke_testable(CodeRequirement(kind="http", side_effects="none"))
    assert not smoke_testable(CodeRequirement(kind="pure", side_effects="write"))
    assert not smoke_testable(None)


def test_runtime_rebuild_that_comes_out_broken_is_rolled_back(stub):
    s = stub(broken=1)
    need = CodeNeed(purpose="activity", origin="runtime", name_hint="apply_gst",
                    requirement={**GST_REQ, "purpose": "activity"})
    resolution = _run(need)
    assert resolution.status == "failed" and resolution.rolled_back and s.rejected == [11]
