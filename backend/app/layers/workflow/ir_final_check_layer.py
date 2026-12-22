"""
IRFinalCheckLayer — the compiled plan checked again once everything is built,
and the steps' data wiring taken from it (design §8.6, §8.8). Runs when
``IR_COMPILER`` is on, after the run inputs are decided and before the
workflow is validated.

At plan time most steps are only intentions: the SQL is not written, the API
actions are not chosen, the decision tables do not exist. Here the IR is lifted
again with what the build made (``lift.from_context(ctx, built=True)``) so the
checks that need it run:

* E2 — a write that cannot be repeated has a probe or a review before it;
* E3 — an API action with an external effect has a review before it, or the
  user approved it as automatic at plan review;
* C6 — a read cut at ``max_rows`` says what happens then;
* C8 — the decision tables are exhaustive;
* and every plan-time check again, on the built steps.

New problems go to ``build_issues`` (the validation report and the build
report show them) and to ``ctx.metadata["ir_final_diagnostics"]``.

With ``IR_LOWERING`` on, the data steps' arguments are then taken from the
lowered IR (``lower.lower``): the data edges of the contract, never a model's
guess. A step whose arguments differ is corrected and the change reported.
"""

from __future__ import annotations

import asyncio
import json
import logging

from app.core.context import PipelineContext
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

FINAL_DIAGNOSTICS_KEY = "ir_final_diagnostics"
#: Codes that only the built steps can show; plan-time ones were already shown.
_BUILT_CODES = {"E2", "E3", "C6", "C8", "C11"}


def accepted_arguments(tool_name: str) -> set:
    """The argument names a saved query takes ("" for anything else: not rewired)."""
    from app.db_connections import queries

    if not queries.is_query_tool(tool_name or ""):
        return set()
    q = queries.get(tool_name) or {}
    return set(((q.get("input_schema") or {}).get("properties") or {}).keys())


def rewire(steps: list[dict], lowered: dict, accepts=accepted_arguments) -> list[str]:
    """Set each saved-query step's arguments from the lowered definition. Only
    arguments the lowering wires (contract records) and the query takes are
    touched; returns ``"<step>.<argument>"`` for each one changed."""
    by_id = {s["id"]: s for s in lowered.get("steps") or []}
    changed: list[str] = []
    for step in steps:
        low = by_id.get(step.get("id"))
        if not low or low.get("type") != step.get("type") or step.get("type") != "tool":
            continue
        takes = accepts(str((step.get("config") or {}).get("tool_name") or ""))
        wanted = {k: v for k, v in ((low.get("config") or {}).get("arguments") or {}).items() if k in takes}
        if not wanted:
            continue
        config = step.setdefault("config", {})
        arguments = config.setdefault("arguments", {})
        for name, ref in wanted.items():
            if arguments.get(name) != ref:
                arguments[name] = ref
                changed.append(f"{step['id']}.{name}")
    return changed


class IRFinalCheckLayer(WorkflowStepLayer):
    name = "ir_final_check"
    label = "Check the built plan"
    detail = ("Checks the built steps against the plan — writes that can be retried safely, actions "
              "reviewed before they leave, decision tables complete — and wires each step's data "
              "from the plan.")
    phase = "compile"

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings

        return super().should_run(ctx) and bool(getattr(settings, "IR_COMPILER", False))

    async def process(self, ctx: PipelineContext, next):
        from app.config import settings
        from app.workflow_ir import check, lift, lower

        try:
            ir = await asyncio.to_thread(lift.from_context, ctx, built=True)
            ir, diags = await asyncio.to_thread(check.compile_ir, ir)
        except Exception as e:  # noqa: BLE001 — the check must not stop a build it cannot read
            logger.warning("Final IR check failed: %s", e, exc_info=True)
            ctx.set_layer_summary(self.name, f"Not checked: {type(e).__name__}: {e}"[:300])
            return await next(ctx)
        ctx.metadata[FINAL_DIAGNOSTICS_KEY] = [d.model_dump() for d in diags]
        issues = ctx.metadata.setdefault("build_issues", [])
        shown = {(i.get("code"), i.get("step_id")) for i in issues if isinstance(i, dict)}
        new = [d for d in diags if d.code in _BUILT_CODES and d.severity in ("blocker", "error", "warning")
               and (f"ir.{d.code}", d.node) not in shown]
        for d in new:
            issues.append(d.to_issue())
            ctx.emit("status", f"[{d.code}] {d.message}")

        rewired: list[str] = []
        steps = (ctx.workflow_spec.topology or {}).get("steps") or []
        if bool(getattr(settings, "IR_LOWERING", False)) and steps:
            bindings = {s["id"]: {k: v for k, v in (s.get("config") or {}).items()
                                  if k in ("tool_name", "agent_id", "connector_id")}
                        for s in steps if isinstance(s, dict) and s.get("id")}
            try:
                lowered = lower.lower(ir, bindings=bindings)
                rewired = await asyncio.to_thread(rewire, steps, lowered)
            except lower.LoweringError as e:
                logger.info("Not lowered: %s", e)
            if rewired:
                ctx.emit("ir_rewired", json.dumps({"arguments": rewired}))
        ctx.set_layer_summary(
            self.name, f"{len(new)} problem(s) in the built steps"
            + (f"; {len(rewired)} argument(s) wired from the plan" if rewired else "") + ".")
        return await next(ctx)
