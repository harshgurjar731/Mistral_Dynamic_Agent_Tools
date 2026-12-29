"""
Does the fix work? The failed step, run again on exactly what it was given.

A proposal used to be judged only by structure ("the graph is valid"), so a fix
for the wrong cause looked as good as one for the right cause until somebody ran
the whole workflow again. A failed run records what its step was given
(``workflow_engine.resume`` carries a run on from the same record), so the
proposal can be tried there and then: the steps it changed on the way to the
failed step, then the failed step itself. Nothing else runs.

Only steps that cannot change anything outside run. A step that would write data,
an agent that can act on other systems, and a step a dry run only stands in for (a
connector, an MCP tool, a human review) make the result "not tried" — with the
reason — rather than a guess: a stand-in always succeeds, which proves nothing.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: More steps than this between the change and the failure is a test run, not a check.
MAX_STEPS = 6
TIMEOUT_S = 120.0


async def recorded(execution_id: Optional[str], workflow_name: str, base: dict):
    """Where the run stopped and with which values (a ``ResumePlan``), or None. Never raises."""
    from app.services.workflow_engine import engine, executions, resume
    from app.services.workflow_engine.models import WorkflowDefinition

    if not execution_id:
        return None
    try:
        index = resume.step_index(WorkflowDefinition(**base))
        run = await asyncio.to_thread(engine.get_execution, execution_id)
        if run is not None:
            return resume.plan_local(run, index)
        history = await executions._raw_get(f"/v1/workflows/executions/{execution_id}/history",
                                            {"decode_payloads": "true"}, timeout=30.0)
        events = history.get("events") if isinstance(history, dict) else history
        return resume.plan_from_history(events or [], execution_id=execution_id,
                                        workflow_name=workflow_name, index=index)
    except Exception as e:  # noqa: BLE001 — the fix is then planned from the previews alone
        logger.warning("The failed step's exact input could not be read from run %s: %s", execution_id, e)
        return None


def _type(step: Any) -> str:
    return str(getattr(getattr(step, "type", ""), "value", getattr(step, "type", "")) or "")


def _next(step: Any) -> list[str]:
    config = step.config or {}
    branches = [config.get(k) for k in ("true_step", "false_step")] if _type(step) == "condition" else []
    return [s for s in [*(step.next_steps or []), *branches] if s]


def steps_to_run(steps: list, failed: set[str], changed: set[str]) -> Optional[list[str]]:
    """The changed steps that lead to a failed one, everything between, then the failed
    steps — in run order. None when the graph loops."""
    known = {s.id: s for s in steps}
    after = {s.id: [n for n in _next(s) if n in known] for s in steps}
    # Members of a parallel group run together; only the first is linked to.
    groups: dict[str, list[str]] = {}
    for s in steps:
        if s.parallel_group:
            groups.setdefault(s.parallel_group, []).append(s.id)
    for sid, nexts in after.items():
        for n in list(nexts):
            nexts += [m for m in groups.get(known[n].parallel_group or "", []) if m not in nexts and m != sid]

    def reach(starts: set[str], edges: dict[str, list[str]]) -> set[str]:
        seen, stack = set(starts), list(starts)
        while stack:
            for n in edges.get(stack.pop(), []):
                if n not in seen:
                    seen.add(n)
                    stack.append(n)
        return seen

    before: dict[str, list[str]] = {}
    for sid, nexts in after.items():
        for n in nexts:
            before.setdefault(n, []).append(sid)
    leads = reach(set(failed), before)
    starts = {c for c in changed if c in leads} | set(failed)
    wanted = reach(starts, after) & leads
    order: list[str] = []
    waiting = {sid: {b for b in before.get(sid, []) if b in wanted} for sid in wanted}
    while waiting:
        ready = [s.id for s in steps if s.id in waiting and not waiting[s.id]]
        if not ready:
            return None
        for sid in ready:
            order.append(sid)
            waiting.pop(sid)
        for needs in waiting.values():
            needs.difference_update(ready)
    return order


async def unsafe(step: Any, client: Any) -> Optional[str]:
    """Why running ``step`` could change something outside, or would prove nothing. Else None."""
    from app.db_connections import queries
    from app.step_makers import api as api_steps

    kind, config = _type(step), step.config or {}
    name = str(config.get("tool_name") or "")
    if kind == "human_review":
        return f"step '{step.id}' waits for a person"
    if kind == "connector" or (kind == "tool" and ":" in name):
        return f"step '{step.id}' calls an outside system, which a check does not do"
    if kind == "tool":
        if api_steps.is_api_step(config) and not name:
            from app.gateway import operations

            op = await asyncio.to_thread(operations.resolve, str(config["operation"]))
            if op is None:
                return f"the operation of step '{step.id}' was not found"
            return f"step '{step.id}' changes real data" if op.writes else None
        if queries.is_query_tool(name):
            q = await asyncio.to_thread(queries.get, name)
            return None if q and q.get("mode") == "read" else f"step '{step.id}' writes to a database"
        from app.workflow_revisions import fix_plan

        try:
            record = await fix_plan._activity_record(name, config.get("tool_version"))
        except Exception as e:  # noqa: BLE001
            return f"the activity of step '{step.id}' could not be read ({e})"
        if not record:
            return f"the activity of step '{step.id}' was not found"
        if (record.get("status") or "approved") != "approved":
            return f"the new version of '{name}' is waiting for approval"
        ports = (record.get("spec") or {}).get("ports") or []
        if (record.get("side_effects") or "none") not in ("none", "read-only") or any(
                str(p.get("effect") or "read") != "read" for p in ports if isinstance(p, dict)):
            return f"step '{step.id}' changes real data"
        return None
    if kind == "agent" and config.get("agent_id"):
        from app.services import agent_service

        try:
            agent = await agent_service.get_agent(client, config["agent_id"])
        except Exception as e:  # noqa: BLE001
            return f"the agent of step '{step.id}' could not be read ({e})"
        tools = [t for t in agent.get("tools") or [] if isinstance(t, dict) and t.get("type") == "function"]
        if agent.get("connectors") or tools:
            return f"the agent of step '{step.id}' can act on other systems"
    return None


def _not_tried(reason: str) -> dict:
    return {"status": "not_tried", "steps": [], "error": None, "reason": reason, "ms": 0}


async def try_fix(client: Any, proposed: dict, diff: dict, plan: Any, failed: list[str]) -> dict:
    """Run the failed steps of ``plan`` on ``proposed``. Never raises.

    ``{"status": passed|failed|not_tried, "steps", "step_id", "error", "reason", "ms", "transient"}``"""
    if plan is None:
        return _not_tried("the run's recorded values could not be read")
    started = time.monotonic()
    try:
        result = await asyncio.wait_for(_try(client, proposed, diff, plan, failed), TIMEOUT_S)
    except asyncio.TimeoutError:
        result = _not_tried(f"it took longer than {TIMEOUT_S:.0f} seconds")
    except Exception as e:  # noqa: BLE001 — a check that breaks is not a fix that fails
        logger.warning("The fix could not be tried: %s", e, exc_info=True)
        result = _not_tried(f"the check itself failed ({e})")
    result["ms"] = round((time.monotonic() - started) * 1000)
    return result


async def _try(client: Any, proposed: dict, diff: dict, plan: Any, failed: list[str]) -> dict:
    from app.rules import runtime as rules_runtime, store as rules_store
    from app.services.workflow_engine import dry_run, failures
    from app.services.workflow_engine.models import WorkflowDefinition
    from app.services.workflow_engine.output_contracts import attach_output_contracts
    from app.services.workflow_engine.step_runners import run_step
    from app.services.workflow_engine.structured_output import problems as record_problems

    definition = WorkflowDefinition(**proposed)
    steps = {s.id: s for s in definition.steps}
    targets = {s for s in failed if s in steps}
    if not targets:
        return _not_tried("the change removes the step that failed")
    new_inputs = [n for n in (diff.get("inputs") or {}).get("added") or [] if n not in plan.variables]
    if new_inputs:
        return _not_tried(f"the change asks for a new run input ({', '.join(new_inputs)}), "
                          "which the failed run did not have")
    changed = {m["step_id"] for m in diff.get("steps_modified") or []} | set(diff.get("steps_added") or [])
    order = steps_to_run(definition.steps, targets, changed)
    if order is None:
        return _not_tried("the workflow loops back to the failed step")
    if len(order) > MAX_STEPS:
        return _not_tried(f"the change affects {len(order)} steps; a test run of the workflow checks it better")
    for reason in await asyncio.gather(*(unsafe(steps[s], client) for s in order)):
        if reason:
            return _not_tried(reason)

    attach_output_contracts(definition.steps)
    variables = {**(definition.variables or {}), **plan.variables}
    rules = await asyncio.to_thread(rules_store.effective_rules, "workflow",
                                    [r.rule_id for r in definition.rules], subject_id=definition.name)
    _, token = rules_runtime.activate_workflow(rules, definition.name)
    ran: list[str] = []
    try:
        with dry_run.enabled():
            for sid in order:
                step = steps[sid]
                result = await run_step(step, variables)
                ran.append(sid)
                error = result.error or "the step failed without saying why" if result.status == "failed" else None
                schema = (step.config or {}).get("output_schema")
                if not error and isinstance(schema, dict) and isinstance(result.output, (dict, list)):
                    wrong = record_problems(result.output, schema, limit=3)
                    error = "its output does not match what later steps read: " + "; ".join(wrong) if wrong else None
                if error:
                    return {"status": "failed", "steps": ran, "step_id": sid, "error": str(error)[:2000],
                            "reason": None, "transient": failures.is_transient(error, _type(step))}
                variables[f"step_{sid}_output"] = result.output
                if isinstance(result.output, dict):
                    variables.update(result.output)
    finally:
        rules_runtime.reset_workflow(token)
    return {"status": "passed", "steps": ran, "step_id": None, "error": None, "reason": None}
