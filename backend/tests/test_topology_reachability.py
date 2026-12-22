"""A planned step nothing leads to is wired in after the step it depends on."""
from app.layers.workflow.topology_layer import _reachable, _wire_unreachable_steps


def _step(id, next_steps=(), type="tool", group=None, config=None):
    return {"id": id, "type": type, "next_steps": list(next_steps), "parallel_group": group,
            "config": config or {}}


def test_an_orphaned_agent_runs_after_its_latest_producer():
    # The Receive-and-verify plan: the damage notice was alone in its parallel group
    # and nothing led to it.
    steps = [
        _step("fetch", ["metrics"]),
        _step("metrics", ["branch"]),
        _step("branch", type="condition", config={"true_step": "review", "false_step": "write"}),
        _step("review", ["write"], type="human_review"),
        _step("write", ["join"]),
        _step("notice", ["join"], type="agent", group="notice_group"),
        _step("join", ["output"]),
        _step("output"),
    ]
    _wire_unreachable_steps(steps, "fetch", {"notice": ["metrics", "write"]})
    by_id = {s["id"]: s for s in steps}
    assert by_id["write"]["next_steps"] == ["notice"]
    assert by_id["notice"]["next_steps"] == ["join"]
    assert by_id["notice"]["parallel_group"] is None
    assert _reachable(steps, "fetch") >= {"notice", "join", "output", "review"}


def test_after_a_parallel_producer_the_whole_group_leads_to_it():
    steps = [
        _step("a", ["b1"]),
        _step("b1", ["c"], group="g"),
        _step("b2", ["c"], group="g"),
        _step("c"),
        _step("late", type="agent"),
    ]
    _wire_unreachable_steps(steps, "a", {"late": ["b2"]})
    by_id = {s["id"]: s for s in steps}
    assert by_id["b1"]["next_steps"] == ["late"] and by_id["b2"]["next_steps"] == ["late"]
    assert by_id["late"]["next_steps"] == ["c"]


def test_a_step_with_no_reachable_producer_is_left_for_the_plan_check():
    steps = [_step("a"), _step("lost")]
    _wire_unreachable_steps(steps, "a", {"lost": ["nowhere"]})
    assert steps[1]["next_steps"] == [] and steps[0]["next_steps"] == []
