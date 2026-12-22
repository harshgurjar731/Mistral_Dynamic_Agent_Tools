"""
PlanReviewLayer — the user approves the plan before anything is built.

Placed after planning and before the build. It shows the blueprint (the graph
the workflow will run, who does each step, the records between steps, which
requirement each step carries out, what will be created) and asks:

* **approve** — the build goes ahead with exactly this plan;
* **change** — with what to change, in the user's words. The words become
  requirements (``source: "plan_review"``) like the original request, so the
  change reaches the code and not only the graph; a routing call picks the
  earliest planning decision the change affects; the run goes back there
  (its own budget, ``PLAN_REVIEW_MAX_ROUNDS``) and the plan is shown again,
  with what changed;
* **cancel** — stop. Nothing has been created; the plan stays in the report.

No answer before the deadline takes ``PLAN_REVIEW_ON_TIMEOUT`` (cancel by
default). A run nobody can be asked in (the plain streaming endpoint, API
callers) is approved, as before this layer existed — unless the compiled plan
has blockers (``PLAN_REVIEW_BLOCK_UNATTENDED``, on by default): then it stops,
listing them, instead of building a workflow its checks say will fail.
"""

from __future__ import annotations

import asyncio
import json
import logging

from app.core.context import PipelineContext
from app.core.stages import keep_across_rewinds, on_restore, request_rewind
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

#: Kept across rewinds: rounds, history, the last plan shown, the requirements
#: the user's changes added and the ones they replaced.
STATE_KEY = "_plan_review"
#: The budget of change rounds (``request_rewind``'s ``budget_key``).
ROUNDS_KEY = "_plan_review_rounds"
#: The blueprint the user approved (or last saw), for the report.
BLUEPRINT_KEY = "plan_blueprint"
#: Set when the user cancelled at review; the runner reports the run as cancelled.
CANCELLED_KEY = "plan_review_cancelled"
#: The blockers an unattended build stopped on (PLAN_REVIEW_BLOCK_UNATTENDED).
BLOCKED_KEY = "plan_review_blocked"
#: What the user accepted by approving a plan the checks flagged (design §8.6):
#: ``automatic_actions`` (E3), ``partial_completion`` (E5), ``unreviewed_writes`` (E2).
APPROVALS_KEY = "plan_review_approvals"


def record_approvals(ctx: PipelineContext) -> dict:
    """The flagged effects the user saw in the plan and approved anyway."""
    from app.layers.workflow.ir_compile_layer import DIAGNOSTICS_KEY

    diags = [d for d in ctx.metadata.get(DIAGNOSTICS_KEY) or [] if isinstance(d, dict)]
    approvals = dict(ctx.metadata.get(APPROVALS_KEY) or {})
    for code, key in (("E3", "automatic_actions"), ("E2", "unreviewed_writes")):
        nodes = sorted({d["node"] for d in diags if d.get("code") == code and d.get("node")})
        if nodes:
            approvals[key] = sorted(set(approvals.get(key) or []) | set(nodes))
    if any(d.get("code") == "E5" for d in diags):
        approvals["partial_completion"] = True
    if approvals:
        ctx.metadata[APPROVALS_KEY] = approvals
    return approvals

#: Where a change may send planning back to, earliest first.
RESTART_AT = ("goal_decomposition", "execution_mode", "data_contract", "plan_topology",
              "scenario_blueprint")

OPTIONS = ["approve", "change", "cancel"]

keep_across_rewinds(STATE_KEY, ROUNDS_KEY)


@on_restore
def _reapply_changes(ctx: PipelineContext) -> None:
    """Put back on the restored spec the requirements the user's changes added."""
    state = ctx.metadata.get(STATE_KEY) or {}
    spec = ctx.workflow_spec
    if spec is None or not (state.get("added") or state.get("superseded")):
        return
    known = {i["id"] for i in spec.ledger}
    spec.ledger.extend(dict(i) for i in state.get("added") or [] if i["id"] not in known)
    for item in spec.ledger:
        by = (state.get("superseded") or {}).get(item["id"])
        if by:
            item["superseded_by"] = by
    # A change routed past decomposition: its requirements go to the steps it
    # concerns (decomposition, when it runs again, assigns them itself).
    caps = {c.id: c for c in spec.capabilities}
    for ref, step_ids in (state.get("assign") or {}).items():
        for step_id in step_ids:
            cap = caps.get(step_id)
            if cap is not None and ref not in cap.requirement_refs:
                cap.requirement_refs.append(ref)


def _setting(name: str, default):
    from app.config import settings

    return getattr(settings, name, default)


def _plan_text(blueprint: dict) -> str:
    from app.core.decision import fit_json

    return fit_json({
        "steps": [{k: s.get(k) for k in ("id", "name", "performer", "purpose", "next_steps",
                                          "parallel_group", "reads", "writes")}
                  for s in blueprint.get("steps") or []],
        "records": [{"name": r["name"], "fields": [f["name"] for f in r.get("fields") or []]}
                    for r in blueprint.get("records") or []],
    }, 9000)


class PlanReviewLayer(WorkflowStepLayer):
    name = "plan_review"
    label = "Review the plan"
    detail = ("Shows you the planned workflow — its graph, data and requirements — before anything "
              "is built. Approve it, ask for changes, or cancel.")

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.layers.workflow.topology_layer import PLANNED_TOPOLOGY_KEY

        return (super().should_run(ctx) and bool(_setting("PLAN_REVIEW", True))
                and bool(ctx.metadata.get(PLANNED_TOPOLOGY_KEY)))

    async def process(self, ctx: PipelineContext, next):
        from app.layers.workflow import plan_control
        from app.plan_review import blueprint as bp

        state = ctx.metadata.setdefault(STATE_KEY, {"history": []})
        rounds = int(ctx.metadata.get(ROUNDS_KEY) or 0)
        max_rounds = int(_setting("PLAN_REVIEW_MAX_ROUNDS", 5))
        plan = bp.build(ctx, round_no=rounds + 1, previous=state.get("previous"))
        if plan is None:
            return await next(ctx)
        ctx.metadata[BLUEPRINT_KEY] = plan
        ctx.emit("plan_blueprint", json.dumps(plan, default=str))

        if not plan_control.can_ask(ctx):
            blockers = list(plan.get("blockers") or [])
            if blockers and bool(_setting("PLAN_REVIEW_BLOCK_UNATTENDED", True)):
                # Nobody can approve a plan the checks say will fail: stop before building it.
                return await self._blocked(ctx, plan, blockers, next)
            state["history"].append({"round": rounds + 1, "choice": "approve", "by": "auto"})
            ctx.emit("plan_approved", json.dumps({"round": rounds + 1, "by": "auto"}))
            ctx.set_layer_summary(self.name, "Approved automatically: nobody could be asked.")
            return await next(ctx)

        problem = ""
        while True:
            options = OPTIONS if rounds < max_rounds else ["approve", "cancel"]
            question = {
                "title": ("Review the plan before it is built" if rounds == 0 else
                          f"Review the changed plan (round {rounds + 1})"),
                "blueprint": plan, "round": rounds + 1, "max_rounds": max_rounds,
                **({"problems": ([problem] if problem else []) + list(plan.get("blockers") or [])}
                   if problem or plan.get("blockers") else {}),
            }
            choice, message = await plan_control.ask_user_with_message(
                ctx, "plan_review", question, options=options, default="approve",
                message_options=["change"],
                timeout=float(_setting("PLAN_REVIEW_TIMEOUT_SECONDS", 1800)),
                on_timeout=str(_setting("PLAN_REVIEW_ON_TIMEOUT", "cancel")))
            if choice == "change" and not message:
                problem = "Say what to change in the text box, or approve the plan as it is."
                continue
            break

        state["history"].append({"round": rounds + 1, "choice": choice,
                                 **({"message": message} if message else {})})
        if choice == "cancel":
            return await self._cancel(ctx, plan, next)
        if choice == "change":
            if await self._change(ctx, plan, message, rounds, max_rounds):
                return ctx          # the pipeline goes back; this layer asks again
            ctx.emit("status", "The plan could not be changed again — building it as shown.")
        state["previous"] = plan
        record_approvals(ctx)
        ctx.emit("plan_approved", json.dumps({"round": rounds + 1, "by": "user"}))
        ctx.set_layer_summary(self.name, "Approved" + (f" after {rounds} change(s)." if rounds else "."))
        return await next(ctx)

    async def _cancel(self, ctx: PipelineContext, plan: dict, next):
        message = "Cancelled at plan review — nothing was built."
        ctx.metadata[CANCELLED_KEY] = True
        ctx.emit("status", message)
        ctx.emit("fatal_error", json.dumps({"error": message, "reason": "plan_review_cancel"}))
        ctx.set_layer_summary(self.name, message)
        # Not set_error: that announces a failure. The error still stops every
        # later layer (``workflow_ready``).
        ctx.error = message
        return await next(ctx)

    async def _blocked(self, ctx: PipelineContext, plan: dict, blockers: list, next):
        shown = "; ".join(str(b) for b in blockers[:5]) + (f" (and {len(blockers) - 5} more)"
                                                           if len(blockers) > 5 else "")
        message = (f"Stopped before building: the plan has {len(blockers)} problem(s) that would make it "
                   f"fail, and nobody could be asked to approve it — {shown}. Fix them (for example, "
                   "give the connection the access the plan needs) and build again, or build it where "
                   "you can review the plan.")
        ctx.metadata[CANCELLED_KEY] = True
        ctx.metadata[BLOCKED_KEY] = blockers
        ctx.metadata[STATE_KEY]["history"].append({"choice": "blocked", "by": "auto", "blockers": blockers})
        ctx.emit("status", message)
        ctx.emit("fatal_error", json.dumps({"error": message, "reason": "plan_blocked", "blockers": blockers}))
        ctx.set_layer_summary(self.name, message)
        ctx.error = message
        return await next(ctx)

    async def _change(self, ctx: PipelineContext, plan: dict, message: str, rounds: int,
                      max_rounds: int) -> bool:
        """Record the change, route it, and ask the pipeline to go back. False when it cannot."""
        from app.requirements import ledger

        spec = ctx.workflow_spec
        state = ctx.metadata[STATE_KEY]
        ctx.emit("status", "Reading your change…")
        taken = {i["id"] for i in spec.ledger}
        found, route = await asyncio.gather(
            ledger.extract(ctx.client, message, source="plan_review", taken=taken),
            self._route(ctx, plan, message), return_exceptions=True)
        items = found["items"] if isinstance(found, dict) else []
        if not items:
            # Read or not, the change reaches every step it concerns, verbatim.
            ident = f"req:change_{rounds + 1}"
            items = [{"id": ident, "type": "rule", "text": message[:400], "quote": message[:400],
                      "source": "plan_review"}]
        route = route if isinstance(route, dict) else {}
        target = route.get("restart_at") if route.get("restart_at") in RESTART_AT else "goal_decomposition"
        if target == "data_contract" and not spec.data_contract:
            target = "execution_mode"
        if target == "scenario_blueprint" and "scenario_blueprint" not in ctx.metadata:
            target = "plan_topology"
        # The change's requirements must reach the steps that carry them out.
        # Decomposition assigns them when it runs again; a later restart gives
        # them to the steps the change concerns — and without any, starts
        # from decomposition after all.
        cap_ids = {c.id for c in spec.capabilities}
        concerned = [s for s in route.get("steps") or [] if s in cap_ids]
        if target != "goal_decomposition" and not concerned:
            target = "goal_decomposition"

        new_ids = {i["id"] for i in items}
        superseded = {r: items[0]["id"] for r in ledger.known_refs(spec, route.get("supersedes"))
                      if r not in new_ids}
        state["added"] = (state.get("added") or []) + items
        state["superseded"] = {**(state.get("superseded") or {}), **superseded}
        if target != "goal_decomposition":
            state["assign"] = {**(state.get("assign") or {}), **{i: concerned for i in new_ids}}
        state["previous"] = plan

        checklist = [str(c).strip() for c in route.get("checklist") or [] if str(c).strip()][:10]
        issues = [f"The user reviewed the plan and asked for this change: \"{message}\"",
                  *[f"Change: {c}" for c in checklist],
                  "Change only what this asks. Keep every other step, its id, its order and what "
                  "it does as in the plan below.",
                  "The plan the user saw: " + _plan_text(plan)]
        if superseded:
            issues.append("These requirements are replaced by the change and no longer apply: "
                          + ", ".join(superseded))
        state["history"][-1].update({"restart_at": target, "checklist": checklist,
                                     "requirements": [i["id"] for i in items]})
        ctx.emit("plan_change", json.dumps({"round": rounds + 1, "message": message,
                                            "restart_at": target, "checklist": checklist,
                                            "requirements": items,
                                            "superseded": list(superseded)}, default=str))
        return request_rewind(
            ctx, from_layer=self.name, issues_by_layer={target: issues},
            reason="plan_review_change", budget_key=ROUNDS_KEY, budget_max=max_rounds,
            status=f"Re-planning with your change (round {rounds + 1} of {max_rounds})…")

    async def _route(self, ctx: PipelineContext, plan: dict, message: str) -> dict:
        from app.config import settings
        from app.core.decision import decide, parse_json
        from app.plan_review.prompts import PLAN_CHANGE_SYSTEM_PROMPT, PLAN_CHANGE_USER_PROMPT
        from app.requirements import ledger

        requirements = "\n".join(f"{i['id']} — {i['text']}" for i in ledger.in_scope(ctx.workflow_spec))
        raw = await decide(
            ctx.client, model=settings.MISTRAL_ORCHESTRATOR_MODEL, system=PLAN_CHANGE_SYSTEM_PROMPT,
            user=PLAN_CHANGE_USER_PROMPT.format(message=message, plan=_plan_text(plan),
                                                requirements=requirements or "(none listed)"),
            phase="plan change routing", temperature=0.0)
        data = parse_json(raw, None)
        return data if isinstance(data, dict) else {}
