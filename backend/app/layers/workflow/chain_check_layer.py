"""
ActivityChainCheckLayer — the built activities, run together, right after the build.

Each activity's own smoke test feeds it its own worked examples. That cannot
catch two activities that each pass alone and disagree with each other: the
first returns ``dti`` as a fraction, the second reads it as a percentage. This
layer runs every approved example run (``ScenarioBlueprintLayer``) through the
built activities in data order, each fed the **actual** output of the
activities before it:

* activity steps run for real, through the path a workflow step uses;
* every other step (agent, connector, database, person) is the run's expected
  record, a stub;
* each activity's output is compared with the run's record: its figures, flags
  and codes exactly (at the run's rounding), free text not at all, and the
  whole record against its contract schema.

A failing activity is rebuilt (``code_rebuild.rebuild_from_failure``) with the
failing input as a case it must pass and the run's record as the output it
must give, up to ``CHAIN_CHECK_REBUILDS`` times. Only the rebuilt step, and the
steps its output reaches, run again: every execution is cached by version and
input. If the tool service's independent reference check decides the run's
record was the wrong one, the run takes its correction, and the later records
of that run are no longer compared by value. Still failing: the user decides,
as for a build failure (build again with a note, an agent does the step, roll
back, or keep it as is).
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from types import SimpleNamespace
from typing import Any, Optional

from app.core.context import PipelineContext
from app.core.layer import NextFn
from app.layers.workflow import plan_control
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

CHAIN_CHECK_KEY = "chain_check"
#: The example runs with the chain check's corrections, waiting for the group of
#: lanes to finish before they replace ``scenario_blueprint``.
CORRECTIONS_KEY = "scenario_corrections"
#: Run records the activity builds corrected (a reference check found the planned
#: value wrong), for the chain check — or, when it does not run, the hand-over.
EXAMPLE_CORRECTIONS_KEY = "example_corrections"


def apply_corrections(spec: Any, scenarios: list[dict], corrections: list[dict]) -> list[dict]:
    """Lay each correction over its run's record; records made from it are no
    longer compared by value. Returns what was applied."""
    from app.layers.codegen.layers import _merged

    applied = []
    by_name = {sc.get("name"): sc for sc in scenarios}
    for c in corrections or []:
        sc = by_name.get(c.get("scenario"))
        if sc is None or c.get("record") not in (sc.get("records") or {}):
            continue
        sc["records"][c["record"]] = _merged(sc["records"][c["record"]], c.get("value"))
        sc["stale"] = sorted(set(sc.get("stale") or []) | downstream_records(spec, c["record"]))
        applied.append({"scenario": sc["name"], "record": c["record"], "step": c.get("step"),
                        "by": "build"})
    return applied


# ── The order steps run in ──────────────────────────────────────────────────


def data_order(spec: Any) -> list[str]:
    """Capability ids, each after the producers of every record it consumes."""
    from app.layers.workflow.data_contract_layer import contract_of

    contract = contract_of(spec) or {}
    records, bindings = contract.get("records") or {}, contract.get("bindings") or {}
    ids = [c.id for c in getattr(spec, "capabilities", None) or []]
    deps = {cid: {records[r]["origin"] for r in (bindings.get(cid) or {}).get("consumes") or []
                  if r in records and records[r].get("origin") in ids and records[r]["origin"] != cid}
            for cid in ids}
    order: list[str] = []
    while len(order) < len(ids):
        ready = [c for c in ids if c not in order and deps[c] <= set(order)]
        if not ready:  # a cycle: keep the plan's order for what remains
            ready = [c for c in ids if c not in order][:1]
        order += ready
    return order


def downstream_records(spec: Any, record: str) -> set[str]:
    """Records computed, directly or not, from ``record``."""
    from app.layers.workflow.data_contract_layer import contract_of

    bindings = (contract_of(spec) or {}).get("bindings") or {}
    out: set[str] = set()
    frontier = {record}
    while frontier:
        nxt = set()
        for b in bindings.values():
            produced = (b or {}).get("produces")
            if produced and produced not in out and frontier & set(b.get("consumes") or []):
                nxt.add(produced)
        out |= nxt
        frontier = nxt
    return out


# ── Comparing a record ──────────────────────────────────────────────────────


def expected_values(spec: Any, record: str, value: Any, given: Any) -> Any:
    """What of a run's record code must reproduce: no free text, no prose."""
    from app.layers.codegen.profiles import _enum_values, _strings_in, _without_prose
    from app.layers.workflow.data_contract_layer import record_schema
    from app.layers.workflow.scenario_blueprint_layer import strip_nulls

    keep = _enum_values(record_schema(spec, record)) | _strings_in(given)
    return _without_prose(strip_nulls(copy.deepcopy(value)), keep, "", [])


def record_problem(spec: Any, record: str, expected: Any, actual: Any, given: Any,
                   by_value: bool = True) -> Optional[str]:
    """Why ``actual`` is not the run's ``record``, or None."""
    from app.layers.codegen.smoke import values_match
    from app.layers.workflow.data_contract_layer import record_schema
    from app.layers.workflow.scenario_blueprint_layer import record_problems
    from app.services.workflow_engine.conform import conform

    # Every consumer shapes what it is given to its schema at run time (activity
    # arguments, gateway parameters, expression inputs): "1" where the record says
    # 1, or a record sent as JSON text, reaches the next step as the record says.
    # Judge the record as the next step receives it.
    schema = record_schema(spec, record)
    if isinstance(schema, dict):
        actual = conform(copy.deepcopy(actual), schema)
        expected = conform(copy.deepcopy(expected), schema)
    schema_problems = record_problems(spec, record, actual)
    if schema_problems:
        return "does not match the data contract — " + "; ".join(schema_problems)
    if by_value:
        return values_match(expected_values(spec, record, expected, given), actual, record)
    return None


# ── Running the chain ───────────────────────────────────────────────────────


class ChainRunner:
    """Runs the example runs through the built activities; caches every execution."""

    def __init__(self, ctx: PipelineContext):
        self.ctx = ctx
        self.cache: dict[tuple, dict] = {}
        #: The last run, by example run: every record as the next steps would get it,
        #: and which of them an activity really returned.
        self.have: dict[str, dict] = {}
        self.returned: dict[str, set] = {}
        self.executions = 0

    def _activities(self) -> dict[str, dict]:
        """Capability id → the bound activity, for steps that run as code now."""
        from app.layers.codegen.smoke import smoke_testable
        from app.core.specs import CodeRequirement

        meta = self.ctx.metadata
        bindings = meta.get("activity_bindings") or {}
        versions = meta.get("activity_versions") or {}
        requirements = meta.get("activity_requirements") or {}
        out = {}
        for cap in self.ctx.workflow_spec.capabilities:
            if cap.kind != "activity" or cap.id not in bindings:
                continue
            req = requirements.get(cap.id)
            testable = smoke_testable(CodeRequirement.from_dict(req)) if isinstance(req, dict) else True
            out[cap.id] = {"name": bindings[cap.id], "version": versions.get(cap.id),
                           "testable": testable,
                           # Deferred: bound to its specification, built on the first run.
                           "built": versions.get(cap.id) is not None}
        return out

    async def _execute(self, activity: dict, arguments: dict) -> dict:
        from app.services.tool_resolver import tool_resolver

        key = (activity["name"], activity["version"], json.dumps(arguments, sort_keys=True, default=str))
        if key not in self.cache:
            self.executions += 1
            try:
                self.cache[key] = await tool_resolver.execute_tool(
                    activity["name"], arguments, version=activity["version"])
            except Exception as e:  # noqa: BLE001 — a failed call is a finding, not a crash
                self.cache[key] = {"error": f"{type(e).__name__}: {e}"}
        return self.cache[key]

    async def run(self, scenarios: list[dict]) -> dict:
        from app.layers.workflow.data_contract_layer import contract_of

        spec = self.ctx.workflow_spec
        bindings = (contract_of(spec) or {}).get("bindings") or {}
        activities = self._activities()
        order = data_order(spec)
        checked, failures, skipped = [], [], []
        for sc in scenarios:
            expected_records = sc.get("records") or {}
            stale = set(sc.get("stale") or [])
            have = {n: v for n, v in expected_records.items()}       # stubs, replaced as code runs
            self.have[sc.get("name")] = have
            returned = self.returned[sc.get("name")] = set()
            for cap_id in order:
                b = bindings.get(cap_id) or {}
                produced, consumed = b.get("produces"), b.get("consumes") or []
                if cap_id not in activities or not produced or produced not in expected_records:
                    continue   # not code, or this run does not reach it: its record is the stub
                if any(r not in have for r in consumed):
                    continue
                activity = activities[cap_id]
                if not activity.get("built", True):
                    skipped.append({"step": cap_id, "scenario": sc.get("name"),
                                    "reason": "not built yet — its build was deferred to the first run"})
                    continue
                if not activity["testable"]:
                    skipped.append({"step": cap_id, "scenario": sc.get("name"),
                                    "reason": "calls a live service or writes data"})
                    continue
                arguments = arguments_from(spec, consumed, have)
                response = await self._execute(activity, arguments)
                entry = {"step": cap_id, "activity": activity["name"], "version": activity["version"],
                         "scenario": sc.get("name"), "record": produced}
                problem, actual = None, None
                result = response.get("result")
                if "error" in response and "result" not in response:
                    problem = f"execution failed — {str(response['error'])[:300]}"
                elif isinstance(result, dict) and str(result.get("status", "")).lower() == "error":
                    problem = ("returned an error — "
                               + str(result.get("message") or result.get("error") or result)[:300])
                else:
                    data = result.get("data", result) if isinstance(result, dict) else result
                    if isinstance(data, dict) and produced in data:
                        actual = data[produced]
                        problem = record_problem(spec, produced, expected_records[produced], actual,
                                                 arguments, by_value=produced not in stale)
                    else:
                        keys = ", ".join(sorted(data)) if isinstance(data, dict) else type(data).__name__
                        problem = f"returned no '{produced}' record (got: {keys})"
                checked.append(entry)
                if problem:
                    failures.append({**entry, "problem": problem, "input": arguments,
                                     "expected": expected_values(spec, produced, expected_records[produced],
                                                                 arguments),
                                     "actual": actual})
                    # Later steps are fed the run's record: one wrong step is
                    # reported once, not again by every step after it.
                    continue
                have[produced] = actual
                returned.add(produced)
        return {"checked": checked, "failures": failures, "skipped": skipped}


    def real_inputs(self, cap_id: str) -> list[dict]:
        """What ``cap_id`` would be given in each example run that reaches it, where at
        least one record is what an activity before it really returned."""
        from app.layers.workflow.data_contract_layer import contract_of

        spec = self.ctx.workflow_spec
        b = ((contract_of(spec) or {}).get("bindings") or {}).get(cap_id) or {}
        consumed, out = b.get("consumes") or [], []
        for name, have in self.have.items():
            if (b.get("produces") not in have or any(r not in have for r in consumed)
                    or not self.returned.get(name, set()) & set(consumed)):
                continue
            arguments = arguments_from(spec, consumed, have)
            if arguments not in out:
                out.append(arguments)
        return out


def arguments_from(spec: Any, consumed: list[str], have: dict) -> dict:
    """A step's arguments, shaped as the step runner shapes them before the call ("1"
    where the record says 1), so a check runs what a real run would send."""
    from app.layers.workflow.data_contract_layer import record_schema
    from app.layers.workflow.scenario_blueprint_layer import fill_text
    from app.services.workflow_engine.conform import conform

    arguments = {}
    for r in consumed:
        schema = record_schema(spec, r)
        value = fill_text(copy.deepcopy(have[r]), schema)
        arguments[r] = conform(value, schema) if isinstance(schema, dict) else value
    return arguments


def _by_step(failures: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for f in failures:
        out.setdefault(f["step"], []).append(f)
    return out


def _comment(found: list[dict]) -> str:
    lines = ["Run with the other activities on the approved example runs, fed the real output of "
             "the steps before it, this activity gave the wrong result:"]
    for f in found[:4]:
        lines.append(f"- run '{f['scenario']}': {f['problem']}")
    lines.append("Fix the logic so it returns the expected record for these inputs; keep the "
                 "same input and output schema.")
    return "\n".join(lines)


def adopt_rebuild(ctx: PipelineContext, cap_id: str, result: dict) -> None:
    """Bind capability ``cap_id`` to the version a rebuild made (``rebuild_from_failure``)."""
    from app.layers.workflow.tool_gap_layer import ACTIVITY_TOOL_IDS_KEY

    ctx.metadata.setdefault("activity_bindings", {})[cap_id] = result.get("tool_name")
    ctx.metadata.setdefault("activity_versions", {})[cap_id] = result.get("version")
    if result.get("tool_id") is not None:
        ctx.metadata.setdefault(ACTIVITY_TOOL_IDS_KEY, {})[cap_id] = result["tool_id"]
        # Made by this plan: a rollback removes it too.
        plan_control.record_created(ctx, "activity", result["tool_id"], result.get("tool_name"),
                                    version=result.get("version"))
    if isinstance(result.get("requirement"), dict):
        ctx.metadata.setdefault("activity_requirements", {})[cap_id] = result["requirement"]
    for entry in (ctx.workflow_spec.inventory or {}).get("activities") or []:
        if entry.get("name") == result.get("tool_name"):
            entry["version"] = result.get("version")


# ── The layer ───────────────────────────────────────────────────────────────


class ActivityChainCheckLayer(WorkflowStepLayer):
    """Runs the built activities together on the approved example runs."""

    name = "activity_chain_check"
    reads = ("capabilities.plan", "capabilities.activity", "data_contract", "meta.scenario_blueprint",
             "inventory.activities", "meta.activity_bindings", "meta.activity_versions",
             "meta.activity_requirements", "meta.activity_tool_ids", "meta.activity_built",
             "meta.example_corrections")
    #: Run records it corrects go to "meta.scenario_corrections" inside a group,
    #: and reach "meta.scenario_blueprint" after it (AgentHandoverLayer).
    writes = ("capabilities.activity", "inventory.activities", "meta.activity_bindings",
              "meta.activity_versions", "meta.activity_requirements", "meta.activity_tool_ids",
              "meta.chain_check", "meta.scenario_corrections", "meta.handed_to_agent",
              "meta.example_corrections")
    appends = ("meta.build_issues", "meta.created")
    label = "Check the activities together"
    detail = ("Runs the approved example runs through the built activities, each fed the real "
              "output of the steps before it, and rebuilds one that gives the wrong result.")
    status_message = "Running the built activities together on the example runs…"

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings
        from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY

        return (super().should_run(ctx) and bool(getattr(settings, "CHAIN_CHECK", True))
                and bool(ctx.metadata.get(SCENARIO_BLUEPRINT_KEY))
                and bool(ctx.metadata.get("activity_bindings")))

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        from app.config import settings
        from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY

        from app.core.concurrent import in_group

        # Inside a group of lanes the agent lane reads the runs too: corrections
        # go to a copy, applied after the group (AgentHandoverLayer).
        grouped = in_group()
        scenarios = (copy.deepcopy(ctx.metadata[SCENARIO_BLUEPRINT_KEY]) if grouped
                     else ctx.metadata[SCENARIO_BLUEPRINT_KEY])
        # What the builds' reference checks corrected, before anything is compared.
        corrected = apply_corrections(ctx.workflow_spec, scenarios,
                                      ctx.metadata.pop(EXAMPLE_CORRECTIONS_KEY, None) or [])
        runner = ChainRunner(ctx)
        report = await runner.run(scenarios)
        rebuilt, unfixable = [], []
        rounds = 0
        max_rounds = max(0, int(getattr(settings, "CHAIN_CHECK_REBUILDS", 2)))
        while report["failures"] and rounds < max_rounds:
            rounds += 1
            ctx.emit("status", f"{len(_by_step(report['failures']))} activity(ies) gave the wrong "
                               f"result with the others — rebuilding (round {rounds} of {max_rounds})…")
            done, fixed_runs, cannot = await self._rebuild(ctx, report["failures"], "", scenarios)
            rebuilt += done
            corrected += fixed_runs
            unfixable = cannot
            if not done and not fixed_runs:
                break
            report = await runner.run(scenarios)

        choice = "manual"
        while report["failures"] and plan_control.can_ask(ctx):
            failing = _by_step(report["failures"])
            caps = {c.id: c for c in ctx.workflow_spec.capabilities}
            choice, message = await plan_control.ask_build_failed(
                ctx, "activity", plan_control.failure_rows([
                    {"id": cid, "name": found[0]["activity"], "step": caps[cid].name if cid in caps else cid,
                     "error": "Wrong result when run with the other activities: "
                              + "; ".join(f"run '{f['scenario']}': {f['problem']}" for f in found[:3])}
                    for cid, found in failing.items()]),
                # Rebuilt already as often as allowed: keep it unless the user says what to change.
                attempts=rounds + 1, recommend="retry" if rounds < max_rounds else "manual")
            if choice == "retry":
                done, fixed_runs, unfixable = await self._rebuild(ctx, report["failures"], message,
                                                                  scenarios)
                rebuilt += done
                corrected += fixed_runs
                rounds += 1
                report = await runner.run(scenarios)
                continue
            if choice == "rollback":
                await plan_control.roll_back_plan(ctx, "activities gave the wrong result together")
                return await next(ctx)
            if choice == "agent":
                from app.layers.workflow.tool_gap_layer import hand_to_agent

                handed = set()
                for cid, found in failing.items():
                    if cid in caps and hand_to_agent(ctx, caps[cid],
                                                     SimpleNamespace(message=found[0]["problem"])):
                        handed.add(cid)
                        for key in ("activity_bindings", "activity_versions", "activity_requirements"):
                            (ctx.metadata.get(key) or {}).pop(cid, None)
                kept_as_code = {cid for cid in failing if cid in caps} - handed
                report["failures"] = [f for cid, found in _by_step(report["failures"]).items()
                                      if cid in kept_as_code for f in found]
            break

        if report["failures"]:
            issues = ctx.metadata.setdefault("build_issues", [])
            for cid, found in _by_step(report["failures"]).items():
                issues.append({"severity": "warning", "code": "activity.chain_check", "step_id": cid,
                               "field": "tool_name",
                               "message": (f"Activity '{found[0]['activity']}' gives the wrong result "
                                           f"when run with the other steps: {found[0]['problem']}")[:600]})

        summary = {
            "scenarios": len(scenarios),
            "checked": len(report["checked"]),
            "executions": runner.executions,
            "failures": [{k: f[k] for k in ("step", "activity", "scenario", "problem")}
                         for f in report["failures"]],
            "skipped": report["skipped"],
            "rebuilt": rebuilt,
            "corrected": corrected,
            "not_rebuilt": unfixable,
            "rounds": rounds,
            "passed": not report["failures"],
            "choice": choice if report["failures"] else None,
        }
        if grouped and corrected:
            ctx.metadata[CORRECTIONS_KEY] = scenarios
        ctx.metadata[CHAIN_CHECK_KEY] = summary
        ctx.emit("chain_check", json.dumps(summary, default=str))
        ctx.set_layer_summary(self.name, (
            f"{len(report['checked'])} activity result(s) checked on {len(scenarios)} run(s): "
            + ("all as expected" if not report["failures"]
               else f"{len(report['failures'])} still wrong")
            + (f"; {len(rebuilt)} rebuilt" if rebuilt else "")
            + (f"; {len(corrected)} run record(s) corrected" if corrected else "")))
        return await next(ctx)

    async def _rebuild(self, ctx: PipelineContext, failures: list[dict], message: str,
                       scenarios: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
        """Rebuild each failing activity this plan built. Returns (rebuilt, corrected, not rebuilt)."""
        from app.config import settings
        from app.layers.workflow.tool_gap_layer import ACTIVITY_BUILT_KEY, ACTIVITY_TOOL_IDS_KEY
        from app.services.code_rebuild import rebuild_from_failure

        tool_ids = ctx.metadata.get(ACTIVITY_TOOL_IDS_KEY) or {}
        ours = set(ctx.metadata.get(ACTIVITY_BUILT_KEY) or [])
        todo, cannot = [], []
        for cid, found in _by_step(failures).items():
            if cid not in ours or not tool_ids.get(cid):
                cannot.append({"step": cid, "reason": "reused from the catalogue — shared with other "
                                                      "workflows, so it is not rebuilt here"
                               if cid not in ours else "no version id to rebuild from"})
                continue
            todo.append((cid, found))
        gate = asyncio.Semaphore(max(1, int(getattr(settings, "TOOL_SYNTHESIS_CONCURRENCY", 2) or 2)))

        async def one(cid: str, found: list[dict]) -> tuple[str, list[dict], Any]:
            first = found[0]
            comment = _comment(found) + (f"\nThe user adds: {message}" if message else "")
            async with gate:
                try:
                    return cid, found, await rebuild_from_failure(
                        int(tool_ids[cid]), error=first["problem"], comment=comment,
                        failing_input=first["input"], expected_output={first["record"]: first["expected"]},
                        update_workflows=False)
                except Exception as e:  # noqa: BLE001 — reported, the others go on
                    return cid, found, e

        rebuilt, corrected = [], []
        for cid, found, result in await asyncio.gather(*(one(c, f) for c, f in todo)):
            if isinstance(result, Exception) or result.get("status") != "approved":
                reason = str(result if isinstance(result, Exception) else result.get("message"))[:300]
                cannot.append({"step": cid, "reason": f"rebuild failed: {reason}"})
                continue
            adopt_rebuild(ctx, cid, result)
            rebuilt.append({"step": cid, "activity": result.get("tool_name"),
                            "version": result.get("version")})
            corrected += self._take_corrections(ctx, found, result, scenarios)
        return rebuilt, corrected, cannot

    @staticmethod
    def _take_corrections(ctx: PipelineContext, found: list[dict], result: dict,
                          scenarios: list[dict]) -> list[dict]:
        """Where the tool service's reference check corrected the run's record for the
        failing input, the run takes it; its later records are no longer compared by value."""
        first = found[0]
        examples = ((result.get("requirement") or {}).get("examples")) or []
        match = next((e for e in examples if isinstance(e, dict) and e.get("input") == first["input"]
                      and isinstance(e.get("output"), dict) and first["record"] in e["output"]), None)
        if match is None or match["output"][first["record"]] == first["expected"]:
            return []
        for sc in scenarios:
            if sc.get("name") == first["scenario"]:
                record = sc["records"].get(first["record"])
                fixed = match["output"][first["record"]]
                sc["records"][first["record"]] = ({**record, **fixed} if isinstance(record, dict)
                                                  and isinstance(fixed, dict) else fixed)
                sc["stale"] = sorted(set(sc.get("stale") or [])
                                     | downstream_records(ctx.workflow_spec, first["record"]))
                return [{"scenario": sc["name"], "record": first["record"], "step": first["step"]}]
        return []
