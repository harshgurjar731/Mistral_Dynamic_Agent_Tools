"""
ActivityGapLayer — Resolves the workflow's deterministic steps to activities.

An adapter onto the code-requirement pipeline (``app.layers.codegen``). Each
capability routed to "activity" becomes a ``CodeNeed`` carrying what the
activity must fit: the capability's named inputs and outputs, the steps that
feed it and the steps that read it. The pipeline decides reuse, authors a
specification with an output contract and worked examples, and builds it.

This layer used to author the specifications itself in one batched decision,
with prose output shapes and no examples — so a built activity could return
field names no later step expected, and nothing noticed until a run failed.

What it records for later layers, keyed by capability id:

    metadata["activity_bindings"]      → activity name   (topology binds steps)
    metadata["activity_versions"]      → version number  (steps pin it)
    metadata["activity_requirements"]  → the requirement (runtime recovery)
    metadata["build_issues"]           → validation issues (finalize layer)
    metadata["activity_rules"]         → per rule: proven by a test, or not and why

Activities are built in the order data flows (``BUILD_IN_ORDER``). As soon as
the ones before it are built they are run on the example runs, and the next is
written knowing what they really returned, and must run on it.

Building is tried properly first: an activity that fails is built once more,
on its own, before giving up. Every new build is smoke-tested by the pipeline
and a broken one is rolled back, so what binds here actually runs.

If anything still fails, planning stops and asks the user (``plan_control``):

* retry    — build the failed activities again (and ask again if they still fail)
* rollback — remove everything this plan has created so far, and stop
* manual   — finish the workflow without them; they are built, or their code
  written by hand, after the workflow is saved

Choosing manual (also the default when nobody can be asked) leaves each failed
activity one of two ways:

* deferred — its specification passed every check and only the build failed
  (tool service down or slow, or the code kept coming out broken). The step is
  bound with that specification, so the first run rebuilds it; validation
  warns.
* unbuilt — the specification itself could not be made sound, or the safety
  policy blocked it. Nothing at run time can fix that; validation reports an
  error, so the workflow is saved but not registered until it is rebuilt or
  re-planned.
"""

import json
import logging

from app.config import settings
from app.core.context import PipelineContext
from app.core.layer import NextFn
from app.layers.workflow import plan_control
from app.layers.workflow.base import WorkflowStepLayer
from app.layers.workflow.scenario_blueprint_layer import (
    SCENARIO_BLUEPRINT_KEY, corrections_from, slices as scenario_slices)
from app.requirements import ledger
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

#: Capability id → the tool-service id of the activity version bound to it.
ACTIVITY_TOOL_IDS_KEY = "activity_tool_ids"
#: Capability ids whose activity this plan built (not reused from the catalogue).
ACTIVITY_BUILT_KEY = "activity_built"
#: Capability ids handed to an agent after their activity could not be built.
HANDED_TO_AGENT_KEY = "handed_to_agent"

# TOOL_SYNTHESIS_CONCURRENCY (Settings page): the tool service builds by
# generating and sandboxing real code. Three at a time keeps it responsive for
# everything else using it.

#: Statuses a second attempt cannot change.
_FINAL_FAILURES = ("blocked",)

#: Capability id → what its build proved about each rule it carries out.
ACTIVITY_RULES_KEY = "activity_rules"
#: Metadata key: the ids of the steps no activity could be built for.
ACTIVITY_UNBUILT_KEY = "activity_unbuilt"


class ActivityGapLayer(WorkflowStepLayer):
    """Resolve activity capabilities against the catalogue, building what is missing."""

    name = "activity_gap"
    #: Its lane (app.core.concurrent). "capabilities.plan" — every step's name,
    #: purpose, inputs, outputs and dependencies — is read by both build lanes and
    #: written by neither; handing a failed activity to an agent changes that one
    #: activity's step ("capabilities.activity"), settled by AgentHandoverLayer.
    reads = ("capabilities.plan", "capabilities.activity", "data_contract", "ledger",
             "meta.scenario_blueprint", "knowledge", "inventory.activities", "meta.prerequisites",
             "meta.database_query_bindings", "meta.database_steps", "meta.workflow_ir",
             "meta.expression_steps", "meta.api_steps")
    writes = ("capabilities.activity", "inventory.activities", "meta.activity_bindings",
              "meta.activity_versions", "meta.activity_requirements", "meta.activity_tool_ids",
              "meta.activity_built", "meta.activity_unbuilt", "meta.activity_build_stats", "meta.handed_to_agent",
              "meta.example_corrections", "meta.activity_rules")
    appends = ("meta.build_issues", "meta.created", "meta.process_usage", "meta.industry_usage")
    label = "Resolve activities"
    detail = (
        "Reuses or builds the activities — deterministic code that runs as its own "
        "step in the workflow graph, with no LLM."
    )

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        # ``next`` is the pipeline continuation, shadowing the builtin.
        from app.build_prereqs import guidance as prerequisites
        from app.build_prereqs.code_check import CodeCheck
        from app.core.specs import CodeNeed, CodeRequirement
        from app.layers.codegen import resolve_code_needs

        spec = ctx.workflow_spec
        # Steps already bound to a database query (DatabaseQueryLayer) are not code.
        on_database = set(ctx.metadata.get("database_query_bindings") or {})
        # Steps made as decision tables or transforms (ExpressionStepLayer) are not code either.
        on_database |= set(ctx.metadata.get("expression_steps") or {})
        on_database |= set(ctx.metadata.get("api_steps") or {})
        activity_caps = [c for c in spec.capabilities if c.kind == "activity" and c.id not in on_database]

        if not activity_caps:
            logger.info("No deterministic capabilities — nothing to resolve")
            ctx.emit("activity_plan", json.dumps({
                "reused": [], "built": [], "failed": [],
                "note": "Every step needs judgement — no activities to build.",
            }))
            return await next(ctx)

        ctx.emit("status", f"Resolving {len(activity_caps)} activity(ies)…")
        by_id = {c.id: c for c in spec.capabilities}

        from app.knowledge import industry_pipeline
        from app.process import pipeline as process_knowledge

        needs = []
        for cap in activity_caps:
            upstream = [
                {"id": u.id, "name": u.name, "kind": u.kind, "outputs": u.outputs}
                for u in (by_id.get(d) for d in cap.depends_on) if u is not None
            ]
            downstream = [
                {"id": c.id, "name": c.name, "kind": c.kind, "inputs": c.inputs}
                for c in spec.capabilities if cap.id in c.depends_on
            ]
            from app.layers.workflow.data_contract_layer import input_schema_for, output_schema_for

            contract = {k: v for k, v in (("input_schema", input_schema_for(spec, cap.id)),
                                          ("output_schema", output_schema_for(spec, cap.id))) if v}
            needs.append(CodeNeed(
                contract=contract,
                purpose="activity",
                origin="workflow",
                intent=cap.purpose,
                name_hint=cap.name,
                goal=goal_text(spec, capability_id=cap.id),
                capability={"id": cap.id, "name": cap.name, "purpose": cap.purpose,
                            "inputs": cap.inputs, "outputs": cap.outputs},
                upstream=upstream,
                downstream=downstream,
                # What was settled with the user before building: the vault names
                # to read, the services to do without, the facts to rely on.
                guidance=prerequisites.code_guidance(ctx, cap.id),
                # The industry's rules, formulas and standards for this step.
                industry_knowledge=industry_pipeline.code_items(ctx, f"{cap.name} {cap.purpose}"),
                # The rules of the process stage this step performs.
                process_stage=process_knowledge.code_text(ctx, cap.process_stage),
                # The user's own requirements this step carries out, word for word.
                requirements=ledger.items_for(spec, cap.id) if ledger.active(ctx) else [],
                # Its part of the approved example runs: fixed worked examples.
                examples=scenario_slices(spec, cap.id, ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or []),
                # Contract v3: a step on a linked database whose SQL could not be
                # written reaches it through ports — never with a credential.
                ports=_ports(ctx, cap.id),
                workflow_context=workflow_context(spec, cap),
            ))

        from app.core.stages import emit_sublayer

        names = {c.id: c.name for c in activity_caps}
        for cap in activity_caps:
            emit_sublayer(ctx, self.name, f"build:{cap.id}", "pending", label=f"Build {cap.name}")

        def relay(event: dict) -> None:
            stage = event.get("stage")
            message = str(event.get("message", ""))[:240]
            cap_id = event.get("capability_id")
            if cap_id:
                # Every stage of every activity's build, live, on its own row.
                emit_sublayer(ctx, self.name, f"build:{cap_id}", "active",
                              label=f"Build {names.get(cap_id, cap_id)}",
                              summary=f"{stage}: {message}" if stage else message)
            if stage in ("reuse", "author", "submit", "contract", "preflight", "credentials", "smoke",
                         "rollback"):
                ctx.emit("status", message[:200])

        code_check = CodeCheck(ctx)
        # In dependency order: an activity that consumes another's output is
        # authored after it, shown its real output schema, so the two agree on
        # field names and nesting instead of each assuming its own.
        waves = activity_waves(activity_caps, with_data_dependencies(spec))
        in_order = bool(getattr(settings, "BUILD_IN_ORDER", True))
        if not in_order and needs and all(n.contract.get("input_schema") or n.contract.get("output_schema") for n in needs):
            # BUILD_IN_ORDER off: the data contract already fixes every activity's
            # fields, so all are built at once — faster, and disagreements are
            # found by the chain check after the build.
            waves = [0] * len(needs)
        resolutions: list = [None] * len(needs)
        wave_ids = sorted(set(waves))
        real = RealOutputs(ctx, activity_caps, needs) if in_order and len(wave_ids) > 1 else None
        for n, wave in enumerate(wave_ids):
            at = [i for i, w in enumerate(waves) if w == wave]
            share_upstream_schemas(needs, at, activity_caps, resolutions)
            if len(wave_ids) > 1:
                ctx.emit("status", f"Building activities — stage {n + 1} of {len(wave_ids)} "
                                   f"({len(at)} activit{'y' if len(at) == 1 else 'ies'})…")
            built = await resolve_code_needs([needs[i] for i in at], client=ctx.client, on_event=relay,
                                             concurrency=max(1, settings.TOOL_SYNTHESIS_CONCURRENCY),
                                             code_check=code_check)
            for i, resolution in zip(at, built):
                resolutions[i] = resolution
            if real is not None and n + 1 < len(wave_ids):
                later = [i for i, w in enumerate(waves) if w > wave]
                await real.share(resolutions, later)

        # How the builds went, for the planner benchmark and the run report.
        stats = ctx.metadata["activity_build_stats"] = {
            "total": len(needs),
            "first_pass": sum(1 for r in resolutions if _resolved(r)),
        }

        # A second attempt, one at a time, for what failed. Most failures here
        # are the tool service being restarted or saturated by the concurrent
        # first pass, which a sequential retry gets past.
        attempts = 1
        retry_at = [i for i, r in enumerate(resolutions)
                    if not _resolved(r) and r.status not in _FINAL_FAILURES]
        if retry_at:
            ctx.emit("status", f"Retrying {len(retry_at)} activity(ies) that could not be built…")
            await _retry(resolutions, needs, retry_at, ctx, relay, code_check)
            attempts += 1
        stats["after_auto_retry"] = sum(1 for r in resolutions if _resolved(r))

        # Still failing after every automatic attempt: the user decides.
        recorded: set[int] = set()
        choice = "manual"
        while True:
            _record_new(ctx, resolutions, recorded)
            failing = [i for i, r in enumerate(resolutions) if not _resolved(r)]
            if not failing:
                break
            choice, message = await plan_control.ask_build_failed(ctx, "activity", plan_control.failure_rows([
                {"id": activity_caps[i].id, "name": resolutions[i].name or activity_caps[i].name,
                 "step": activity_caps[i].name, "error": resolutions[i].message,
                 "rolled_back": resolutions[i].rolled_back}
                for i in failing]), attempts=attempts,
                recommend=plan_control.recommended_for_activities(
                    [resolutions[i] for i in failing], attempts, _FINAL_FAILURES,
                    must_be_code=tuple(needs_code(spec, activity_caps[i]) for i in failing)))
            if choice == "retry":
                if message:
                    # What the user wants changed: the spec author follows it,
                    # and the safety screen sees it.
                    for i in failing:
                        needs[i].guidance.append(message)
                ctx.emit("status", f"Retrying {len(failing)} activity(ies) at your request"
                                   + (" with your changes…" if message else "…"))
                await _retry(resolutions, needs, failing, ctx, relay, code_check)
                attempts += 1
                continue
            if choice == "rollback":
                await plan_control.roll_back_plan(ctx, "activities could not be built")
                return await next(ctx)
            if choice == "agent":
                # No code could be built for these steps: an agent does each one.
                # AgentDesignLayer (next) designs it like any other agent, and the
                # data contract still fixes what it reads and must return.
                # Not what the safety screen refused (that is not worked around),
                # and not a build with a sound specification, which is kept.
                for i in failing:
                    r = resolutions[i]
                    if r.status not in _FINAL_FAILURES and not r.retry_requirement:
                        hand_to_agent(ctx, activity_caps[i], r)
            break  # agent, or manual

        stats["final"] = sum(1 for r in resolutions if _resolved(r))

        # Fixed examples a build's reference check corrected: the runs take the
        # corrected values (applied by the chain check, or after the build lanes).
        from app.layers.workflow.chain_check_layer import EXAMPLE_CORRECTIONS_KEY

        runs = ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or []
        found = [{**c, "step": cap.id} for cap, need in zip(activity_caps, needs)
                 for c in corrections_from(spec, cap.id, runs, need.examples)]
        if found:
            ctx.metadata[EXAMPLE_CORRECTIONS_KEY] = found
            ctx.emit("status", f"{len(found)} example run record(s) corrected by the activities' "
                               f"reference checks")
        stats["attempts"] = attempts
        bindings = ctx.metadata.setdefault("activity_bindings", {})
        versions = ctx.metadata.setdefault("activity_versions", {})
        requirements = ctx.metadata.setdefault("activity_requirements", {})
        catalogue = spec.inventory.setdefault("activities", [])
        build_issues = ctx.metadata.setdefault("build_issues", [])
        reused, built, failed = [], [], []

        handed = {c.id for c in activity_caps if c.kind == "agent"}
        for cap, resolution in zip(activity_caps, resolutions):
            if cap.id in handed:
                emit_sublayer(ctx, self.name, f"build:{cap.id}", "skipped", label=f"Build {cap.name}",
                              summary="No code could be built — an agent does this step instead.")
                failed.append({"capability": cap.id, "capability_name": cap.name,
                               "tool_name": resolution.name, "version": None,
                               "why_activity": cap.mode_rationale, "reason": resolution.message,
                               "status": "handed_to_agent", "error": resolution.message,
                               "issues": resolution.issues, "deferred": False,
                               "rolled_back": resolution.rolled_back, "manual": False})
                continue
            emit_sublayer(ctx, self.name, f"build:{cap.id}",
                          "completed" if _resolved(resolution) else "failed",
                          label=f"Build {cap.name}",
                          summary=(f"{resolution.status}: {resolution.name}"
                                   + (f" v{resolution.version}" if resolution.version else "")
                                   if _resolved(resolution) else str(resolution.message or "")[:240]))
            row = {
                "capability": cap.id,
                "capability_name": cap.name,
                "tool_name": resolution.name,
                "version": resolution.version,
                "why_activity": cap.mode_rationale,
                "reason": resolution.reason or resolution.message,
            }
            if _resolved(resolution):
                bindings[cap.id] = resolution.name
                if resolution.version is not None:
                    versions[cap.id] = resolution.version
                # The version's id, for a rebuild after the chain check, and
                # whether this plan made it (a shared, reused one is not rebuilt).
                _note_rules(ctx, cap, resolution, build_issues)
                if resolution.tool_id is not None:
                    ctx.metadata.setdefault(ACTIVITY_TOOL_IDS_KEY, {})[cap.id] = resolution.tool_id
                if resolution.created or resolution.status == "built":
                    ctx.metadata.setdefault(ACTIVITY_BUILT_KEY, [])
                    if cap.id not in ctx.metadata[ACTIVITY_BUILT_KEY]:
                        ctx.metadata[ACTIVITY_BUILT_KEY].append(cap.id)
                if resolution.requirement is not None:
                    requirements[cap.id] = resolution.requirement.as_request()
                _catalogue(catalogue, resolution.name, resolution.requirement,
                           resolution.output_schema, resolution.version)
                if resolution.status == "reused":
                    reused.append(row)
                else:
                    req = resolution.requirement
                    if req is not None and req.industry_refs:
                        industry_pipeline.record_items(ctx, self.name, req.industry_refs, target=cap.id,
                                                       how=f"applied in the code of {resolution.name}")
                    if req is not None and req.process_refs:
                        process_knowledge.record(ctx, self.name, [
                            {"ref": r, "how": f"applied in the code of {resolution.name}", "target": cap.id}
                            for r in req.process_refs])
                    built.append({
                        **row,
                        "status": resolution.status,
                        "description": req.description if req else "",
                        "parameters": list(((req.input_schema or {}).get("properties") or {}).keys()) if req else [],
                        "required": list((req.input_schema or {}).get("required") or []) if req else [],
                        "outputs": list(((resolution.output_schema or {}).get("properties") or {}).keys()),
                        "examples": len(req.examples) if req else 0,
                        "rules_proven": sum(1 for r in resolution.rules if r.get("status") == "proven"),
                        "rules_total": len(resolution.rules),
                    })
                continue

            logger.warning("Activity for '%s' not available: %s", cap.id, resolution.message)
            deferred = bool(resolution.retry_requirement)
            if deferred:
                # Bind the step to the specification that passed every check;
                # the step runner rebuilds it on the first run.
                retry = resolution.retry_requirement
                req = CodeRequirement.from_dict(retry)
                bindings[cap.id] = req.name
                requirements[cap.id] = retry
                _catalogue(catalogue, req.name, req, req.output_schema, None)
                row["tool_name"] = req.name
                build_issues.append({
                    "severity": "warning", "code": "activity.deferred", "step_id": cap.id,
                    "field": "tool_name",
                    "message": (f"Activity '{req.name}' for '{cap.name}' could not be built "
                                f"now ({_short(resolution.message)}); it will be built from its "
                                f"checked specification on the first run."),
                })
            else:
                # The step has nothing to run, and nothing else may be put in its place
                # (topology_layer): an older activity takes and returns other fields.
                unbuilt = ctx.metadata.setdefault(ACTIVITY_UNBUILT_KEY, [])
                if cap.id not in unbuilt:
                    unbuilt.append(cap.id)
                build_issues.append({
                    "severity": "error", "code": "activity.unbuilt", "step_id": cap.id,
                    "field": "tool_name",
                    "message": (f"No activity could be built for '{cap.name}': "
                                f"{_short(resolution.message)}. Retry the build or write its "
                                f"code, then register the workflow."),
                })
            failed.append({**row, "status": resolution.status,
                           "error": resolution.message, "issues": resolution.issues,
                           "deferred": deferred, "rolled_back": resolution.rolled_back,
                           "manual": choice == "manual"})

        logger.info("Activities: %d reused, %d built, %d failed (%d deferred to run time)",
                    len(reused), len(built), len(failed), sum(1 for f in failed if f["deferred"]))
        ctx.emit("activity_plan", json.dumps({
            "reused": reused, "built": built, "failed": failed,
        }, default=str))
        return await next(ctx)


def _resolved(resolution) -> bool:
    return resolution is not None and resolution.status in ("reused", "built", "pending_approval")


#: Added to the purpose of a step handed from code to an agent.
AGENT_HANDOVER_NOTE = (" This step was planned as code; carry it out exactly as specified: compute every "
                       "figure precisely (use the code interpreter for arithmetic, never estimate) and "
                       "apply every rule as written, returning exactly the fields of the output record.")


#: A record with this many lists of records is table data an agent would have to
#: write out row by row. One that built 16 tables ran out of time on every run.
_MAX_AGENT_ROW_LISTS = 3


def _row_lists(schema) -> int:
    if not isinstance(schema, dict):
        return 0
    items = schema.get("items")
    own = 1 if isinstance(items, dict) and isinstance(items.get("properties"), dict) else 0
    return own + _row_lists(items) + sum(_row_lists(v) for v in (schema.get("properties") or {}).values())


def needs_code(spec, cap) -> bool:
    """Whether an agent is no substitute for this step's code: the user ruled it
    out, or the step writes out the rows of several tables."""
    from app.layers.workflow.data_contract_layer import output_schema_for

    return bool(cap.code_only) or _row_lists(output_schema_for(spec, cap.id)) >= _MAX_AGENT_ROW_LISTS


def hand_to_agent(ctx: PipelineContext, cap, resolution) -> bool:
    """Re-route a capability whose activity could not be built to an agent.

    Refused (False) for a step the user said is not an agent: it stays without
    code, and the workflow says so, rather than running another way unasked."""
    if cap.code_only:
        ctx.emit("status", f"'{cap.name}' stays code, as you asked; its build has to be fixed")
        logger.warning("Capability '%s' not handed to an agent: the user said it is code", cap.id)
        return False
    cap.kind = "agent"
    # Noted, so an agent is made for it even when the agents were already being
    # made at the same time (AgentHandoverLayer).
    handed = ctx.metadata.setdefault(HANDED_TO_AGENT_KEY, [])
    if cap.id not in handed:
        handed.append(cap.id)
    cap.mode_rationale = ((cap.mode_rationale or "").rstrip() + " No activity could be built for it ("
                          + _short(getattr(resolution, "message", "") or "build failed")
                          + "), so an agent performs it.").strip()
    if AGENT_HANDOVER_NOTE.strip() not in (cap.purpose or ""):
        cap.purpose = (cap.purpose or "").rstrip() + AGENT_HANDOVER_NOTE
    ctx.emit("status", f"'{cap.name}' could not be built as code — an agent will do it")
    logger.warning("Capability '%s' handed to an agent: %s", cap.id, getattr(resolution, "message", ""))
    return True


#: How much of a really returned record the code writer is shown.
_SAMPLE_CHARS = 1500


def workflow_context(spec, cap) -> str:
    """Where ``cap`` sits, for the model that writes its code: what the workflow and
    the step are for, what the steps before it send, what the steps after it need."""
    goal = str(getattr(spec, "goal_summary", "") or spec.goal or "").strip()
    linked = {c.id: set(c.depends_on) for c in with_data_dependencies(spec)}
    before = [c for c in spec.capabilities if c.id in linked.get(cap.id, ()) and c.id != cap.id]
    after = [c for c in spec.capabilities if cap.id in linked.get(c.id, ()) and c.id != cap.id]
    lines = [f"The workflow: {goal[:600]}", f"This step: {cap.name} — {(cap.purpose or '')[:400]}"]
    lines += [f"Before it: {c.name} ({c.kind}) — {(c.purpose or '')[:200]} Sends: "
              f"{', '.join(map(str, c.outputs or [])) or 'its record'}." for c in before[:8]]
    lines += [f"After it: {c.name} ({c.kind}) — {(c.purpose or '')[:200]} Reads: "
              f"{', '.join(map(str, c.inputs or [])) or 'this output'}." for c in after[:8]]
    return "\n".join(lines)


def with_data_dependencies(spec) -> list:
    """The capabilities with every step whose record they read among their
    dependencies — the plan's own ``depends_on`` can leave one out."""
    from types import SimpleNamespace

    from app.layers.workflow.data_contract_layer import contract_of

    contract = contract_of(spec) or {}
    records, bindings = contract.get("records") or {}, contract.get("bindings") or {}
    out = []
    for cap in spec.capabilities:
        reads = [(records.get(r) or {}).get("origin") for r in (bindings.get(cap.id) or {}).get("consumes") or []]
        out.append(SimpleNamespace(id=cap.id, depends_on=list(dict.fromkeys(
            list(cap.depends_on or []) + [r for r in reads if r and r != cap.id]))))
    return out


class RealOutputs:
    """Runs what is built so far on the example runs, for the steps built next.

    The planned records were written by a model; what an activity returns is a
    fact. Each later step gets it twice: as inputs its code must run on without
    error, and as a sample its writer can read. Its worked examples stay the
    approved runs. Best effort: when nothing can be run, the steps are built from
    the plan alone, and the chain check after the build still compares them all.
    """

    def __init__(self, ctx: PipelineContext, activity_caps: list, needs: list):
        from types import SimpleNamespace

        from app.layers.workflow.chain_check_layer import ChainRunner

        self.ctx, self.caps, self.needs = ctx, activity_caps, needs
        self.view = SimpleNamespace(workflow_spec=ctx.workflow_spec, metadata={})
        self.runner = ChainRunner(self.view)
        self.contexts = [n.workflow_context for n in needs]

    async def share(self, resolutions: list, later: list[int]) -> None:
        import copy

        from app.layers.workflow.chain_check_layer import apply_corrections

        runs = self.ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or []
        done = [(cap, need, r) for cap, need, r in zip(self.caps, self.needs, resolutions)
                if r is not None and r.status in ("built", "reused") and r.version is not None]
        if not runs or not done:
            return
        try:
            spec = self.ctx.workflow_spec
            self.view.metadata = {
                "activity_bindings": {cap.id: r.name for cap, _, r in done},
                "activity_versions": {cap.id: r.version for cap, _, r in done},
                "activity_requirements": {cap.id: r.requirement.as_request() for cap, _, r in done
                                          if r.requirement is not None}}
            runs = copy.deepcopy(runs)
            # A planned value a build's reference check corrected is not a wrong result.
            apply_corrections(spec, runs, [
                {**c, "step": cap.id} for cap, need, _ in done
                for c in corrections_from(spec, cap.id, runs, need.examples)])
            report = await self.runner.run(runs)
        except Exception as e:  # noqa: BLE001 — a help, not a gate
            logger.warning("Built activities could not be run for the next steps: %s", e)
            return
        shared = 0
        for i in later:
            inputs = self.runner.real_inputs(self.caps[i].id)
            if not inputs:
                continue
            shared += 1
            self.needs[i].real_inputs = inputs
            sample = json.dumps(inputs[0], default=str)
            self.needs[i].workflow_context = (
                self.contexts[i] + "\nWhat it is really given, from a run of the activities already built"
                + (" (start only)" if len(sample) > _SAMPLE_CHARS else "") + ": " + sample[:_SAMPLE_CHARS])
        if shared:
            self.ctx.emit("status", f"Ran what is built so far on the example runs: {shared} later "
                                    f"activity(ies) will be written against its real output"
                          + (f"; {len(report['failures'])} result(s) to check after the build"
                             if report["failures"] else ""))


def _note_rules(ctx: PipelineContext, cap, resolution, build_issues: list) -> None:
    """Record which of the step's rules its build proved, and say which it did not."""
    rules = list(getattr(resolution, "rules", None) or [])
    if not rules:
        return
    ctx.metadata.setdefault(ACTIVITY_RULES_KEY, {})[cap.id] = rules
    open_rules = [r for r in rules if r.get("status") != "proven"]
    if open_rules:
        build_issues.append({
            "severity": "warning", "code": "activity.rules_unproven", "step_id": cap.id, "field": "tool_name",
            "message": (f"{len(open_rules)} of {len(rules)} rule(s) in '{cap.name}' have no passing test of their "
                        "own: " + "; ".join(f"\"{_short(r.get('text'), 120)}\" ({_short(r.get('reason'), 160)})"
                                            for r in open_rules[:4]))[:900]})


def activity_waves(activity_caps: list, capabilities: list) -> list[int]:
    """For each activity capability, how many activities must be built before it.

    Dependencies are followed through every capability (an activity fed by an
    agent fed by an activity still waits for the first), and a cycle is cut
    rather than followed.
    """
    by_id = {c.id: c for c in capabilities}
    activity_ids = {c.id for c in activity_caps}
    memo: dict[str, int] = {}

    def depth(cid: str, seen: frozenset) -> int:
        if cid in memo:
            return memo[cid]
        best = 0
        for dep in getattr(by_id.get(cid), "depends_on", None) or []:
            if dep in seen or dep not in by_id:
                continue
            below = depth(dep, seen | {dep})
            best = max(best, below + (1 if dep in activity_ids else 0))
        memo[cid] = best
        return best

    return [depth(c.id, frozenset({c.id})) for c in activity_caps]


def share_upstream_schemas(needs: list, at: list[int], activity_caps: list, resolutions: list) -> None:
    """Give each need in this wave the authored output schema of every activity it reads from."""
    schemas = {}
    for cap, resolution in zip(activity_caps, resolutions):
        if resolution is None:
            continue
        schema = resolution.output_schema or (resolution.requirement.output_schema
                                              if resolution.requirement else None)
        if isinstance(schema, dict) and schema.get("properties"):
            schemas[cap.id] = {"activity": resolution.name, "output_schema": schema}
    for i in at:
        for up in needs[i].upstream or []:
            found = schemas.get(up.get("id"))
            if found:
                up.update(found)


def _catalogue(catalogue: list, name: str, req, output_schema, version) -> None:
    """List an activity in the plan's inventory, for the data-flow layer."""
    if not name or name in {a.get("name") for a in catalogue}:
        return
    catalogue.append({
        "name": name,
        "description": req.description if req else "",
        "parameters": ((req.input_schema or {}).get("properties", {}) if req else {}),
        "required": ((req.input_schema or {}).get("required", []) if req else []),
        "output_schema": output_schema,
        "version": version,
    })


def _short(text: str, limit: int = 300) -> str:
    text = str(text or "unknown error").strip().rstrip(".")
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def _retry(resolutions: list, needs: list, at: list[int], ctx, relay,
                 code_check=None) -> None:
    """Build ``needs[at]`` again, one at a time, keeping any improvement."""
    from app.layers.codegen import resolve_code_needs

    retried = await resolve_code_needs([needs[i] for i in at], client=ctx.client,
                                       on_event=relay, concurrency=1,
                                       code_check=code_check)
    for i, again in zip(at, retried):
        if _resolved(again):
            resolutions[i] = again
        elif not _resolved(resolutions[i]) and (again.retry_requirement
                                                or not resolutions[i].retry_requirement):
            # The latest reason it failed — unless an earlier attempt kept a
            # checked specification this one lost.
            resolutions[i] = again


def _record_new(ctx, resolutions: list, recorded: set[int]) -> None:
    """Add newly built activities to the plan's created ledger (for rollback)."""
    for i, r in enumerate(resolutions):
        if i in recorded or not _resolved(r) or not r.created or not r.tool_id:
            continue
        plan_control.record_created(ctx, "activity", r.tool_id, r.name, version=r.version)
        recorded.add(i)


def _ports(ctx: PipelineContext, cap_id: str) -> list[dict]:
    """The gateway operations a v3 activity for ``cap_id`` may call (design §5.4)."""
    from app.layers.codegen import v3

    if not v3.enabled():
        return []
    from app.build_prereqs.apply import DATABASE_STEPS_KEY

    connection = (ctx.metadata.get(DATABASE_STEPS_KEY) or {}).get(cap_id)
    if not connection:
        return []
    ir = ctx.metadata.get("workflow_ir") or {}
    node = next((n for n in ir.get("nodes") or [] if n.get("id") == cap_id), None)
    writes = bool((node or {}).get("config", {}).get("writes")) if node else True
    try:
        return v3.ports_for(connection, writes=writes)
    except Exception as e:  # noqa: BLE001 — built without ports; it reports what it cannot reach
        logger.info("Ports for %s unavailable: %s", cap_id, e)
        return []
