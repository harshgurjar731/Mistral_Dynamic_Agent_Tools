"""
IRCompileLayer — the planned workflow as a typed graph, checked before review
(design §8.4, §8.7). Runs when ``IR_COMPILER`` is on, after the example runs are
planned and before the user reviews the plan.

1. The systems the plan uses are discovered (``systems.discovery.ensure``).
2. The IR is lifted from the plan (``workflow_ir.lift``) and compiled
   (``workflow_ir.check``): record fields that are system fields take the
   catalog's types, and the checks report what would fail at run time.
3. The corrected record types are written back to the data contract, so the
   activities, saved queries and run inputs built next all use them.
4. The diagnostics go to plan review (``ctx.metadata["ir_diagnostics"]``);
   blockers — writes on a read-only connection (E1), a connection that does
   not exist (C3) — are shown as problems the user must fix.
"""

from __future__ import annotations

import asyncio
import logging

from app.core.context import PipelineContext
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

IR_KEY = "workflow_ir"
DIAGNOSTICS_KEY = "ir_diagnostics"


def _write_back(spec, ir) -> int:
    """Record schemas of the compiled IR into the data contract. Returns how many changed."""
    records = ((spec.data_contract or {}).get("records") or {})
    changed = 0
    ports = [*ir.inputs, *ir.outputs, *(p for n in ir.nodes for p in (*n.inputs, *n.outputs))]
    for port in ports:
        rec = records.get(port.name)
        if isinstance(rec, dict) and port.type and rec.get("schema") != port.type:
            rec["schema"] = port.type
            changed += 1
    return changed


class IRCompileLayer(WorkflowStepLayer):
    name = "ir_compile"
    label = "Check the plan"
    detail = ("Types every record from the connected systems and checks the plan — inputs fed, values "
              "allowed, access enough to write — before you review it.")
    phase = "compile"

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings

        return super().should_run(ctx) and bool(getattr(settings, "IR_COMPILER", False))

    async def process(self, ctx: PipelineContext, next):
        from app.build_prereqs.apply import DATABASE_STEPS_KEY
        from app.systems import discovery
        from app.workflow_ir import check, lift

        for connection in sorted(set((ctx.metadata.get(DATABASE_STEPS_KEY) or {}).values())):
            try:
                await asyncio.to_thread(discovery.ensure, connection)
            except Exception as e:  # noqa: BLE001 — checks that need the catalog are skipped
                logger.info("Discovery of %s failed: %s", connection, e)
        try:
            ir = lift.from_context(ctx)
            ir, diags = await asyncio.to_thread(check.compile_ir, ir)
        except Exception as e:  # noqa: BLE001 — the compiler must not stop a plan it cannot read
            logger.warning("IR compile failed: %s", e, exc_info=True)
            ctx.set_layer_summary(self.name, f"Not checked: {type(e).__name__}: {e}"[:300])
            return await next(ctx)
        changed = _write_back(ctx.workflow_spec, ir)
        ctx.metadata[IR_KEY] = ir.model_dump()
        ctx.metadata[DIAGNOSTICS_KEY] = [d.model_dump() for d in diags]
        blocking = check.blockers(diags)
        for d in diags:
            if d.severity in ("blocker", "error", "warning"):
                ctx.emit("status", f"[{d.code}] {d.message}")
        typed = sum(1 for d in diags if d.code == "C2" and d.severity == "info")
        ctx.set_layer_summary(self.name, f"{len(ir.nodes)} step(s); {typed} field(s) typed from the systems; "
                                         f"{changed} record(s) updated; {len(blocking)} problem(s) to fix.")
        return await next(ctx)
