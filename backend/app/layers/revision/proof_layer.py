"""
RevisionProofLayer — try the fix on the step that failed, before proposing it.

The failed step is run again on the values the failed run recorded for it
(``app.workflow_revisions.proof``). A fix that still fails goes back to the
editor once, with the new error; the correction replaces it only if it passes.
Whatever the result, the user is told: worked, still fails (with the error), or
not tried (with the reason).
"""

from __future__ import annotations

import logging

from app.core.context import PipelineContext
from app.layers.revision.base import RevisionStepLayer
from app.workflow_revisions import fix_plan, proof
from app.workflow_revisions.diff import diff_definitions

logger = logging.getLogger(__name__)


def _failed_steps(spec) -> list[str]:
    return [f["step_id"] for f in (spec.diagnosis or {}).get("failed_steps") or []
            if f.get("step_id") and f.get("failure_kind", "design") == "design"]


class RevisionProofLayer(RevisionStepLayer):
    name = "revision_proof"
    label = "Try the fix"
    detail = "Runs the step that failed again, with exactly what it was given, on the changed workflow."

    def should_run(self, ctx: PipelineContext) -> bool:
        spec = ctx.revision_spec
        return (super().should_run(ctx) and not spec.operations_given and spec.proposed is not None
                and fix_plan.about_a_fault(spec) and bool(_failed_steps(spec)))

    async def process(self, ctx: PipelineContext, next):
        spec = ctx.revision_spec
        failed = _failed_steps(spec)
        diff = diff_definitions(spec.base, spec.proposed)
        if not diff["changed"]:
            return await next(ctx)      # the next layer says so
        fix_plan.mark(ctx, spec, "proof", "in_progress", "Running the failed step again…")
        ctx.emit("status", f"Trying the fix on {', '.join(failed)} with what it was given…")
        spec.proof = await proof.try_fix(ctx.client, spec.proposed, diff, spec.recorded, failed)
        if spec.proof["status"] == "failed" and not spec.proof.get("transient"):
            await self._correct(ctx, failed)

        result = spec.proof
        if result["status"] == "passed":
            note, state = f"It works now: {', '.join(result['steps'])} ran without an error.", "completed"
        elif result["status"] == "failed":
            note, state = f"It still fails at '{result['step_id']}': {result['error']}", "failed"
        else:
            note, state = f"Not tried: {result['reason']}.", "skipped"
        fix_plan.mark(ctx, spec, "proof", state, note)
        ctx.set_layer_summary(self.name, note)
        return await next(ctx)

    async def _correct(self, ctx: PipelineContext, failed: list[str]) -> None:
        """One more answer from the editor, shown that its fix still fails; kept only if it works."""
        from app.layers.revision.fix_layers import rebuild_all
        from app.layers.revision.repair_layer import _introduced_errors, ask_again, prepare
        from app.layers.revision.review_layers import validation_of

        spec = ctx.revision_spec
        error = spec.proof["error"]
        logger.warning("The fix for %s still fails at %s: %s", spec.workflow_name, spec.proof["step_id"], error)
        ctx.emit("status", "The fix did not work — correcting it with the new error…")
        operations, fixes, summary = await ask_again(ctx, proof={
            "step_id": spec.proof["step_id"], "error": error,
            "code_fixes_already_built": [{k: f.get(k) for k in ("tool_name", "change", "version")}
                                         for f in spec.code_fixes if f.get("status") == "built"]})
        if not operations and not fixes:
            return
        proposed, outcomes, notes, applied = prepare(spec.base, operations or spec.operations)
        if operations and not applied:
            return
        kept = [f for f in spec.code_fixes if f.get("status") == "built"]
        for f in kept:
            pin(proposed, f)
        for f in fixes:
            # Built on the version the first fix made, with the error that one still gives.
            earlier = next((k for k in kept if k["tool_name"] == f["tool_name"]), None)
            if earlier:
                f.update(tool_id=earlier.get("tool_id"), error=error)
        if fixes:
            await rebuild_all(ctx, fixes)
            for f in fixes:
                if f.get("status") == "built":
                    pin(proposed, f)
        validation = await validation_of(spec.base_issues, proposed, ctx.client)
        if len(_introduced_errors(validation)) > len(_introduced_errors(spec.validation)):
            return
        result = await proof.try_fix(ctx.client, proposed, diff_definitions(spec.base, proposed),
                                     spec.recorded, failed)
        if result["status"] != "passed":
            logger.warning("The corrected fix does not work either: %s", result.get("error") or result.get("reason"))
            return
        spec.proof, spec.proposed, spec.validation = result, proposed, validation
        if operations:
            spec.operations, spec.outcomes, spec.notes = operations, outcomes, notes
        built = {f["tool_name"]: f for f in fixes if f.get("status") == "built"}
        spec.code_fixes = ([f for f in spec.code_fixes if f["tool_name"] not in built] + list(built.values()))
        if summary:
            spec.summary = summary
        # The plan the user sees is the one that worked.
        before = {i["id"]: i for i in spec.plan}
        spec.plan = fix_plan.build_plan(spec)
        for item in spec.plan:
            if item["kind"] == "workflow":
                outcome = next((o for o in spec.outcomes if o.get("index") == item.get("op_index")), {})
                item["status"] = "completed" if outcome.get("ok", True) else "failed"
                item["note"] = str(outcome.get("note") or "")
            elif item["kind"] == "code":
                fix = spec.code_fixes[item["fix_index"]]
                item["status"] = "completed" if fix.get("status") == "built" else "failed"
                item["note"] = str(fix.get("message") or "")
            elif item["id"] in before:
                item.update({k: before[item["id"]][k] for k in ("status", "note")})
        fix_plan.publish(ctx, spec)


def pin(proposed: dict, fix: dict) -> list[str]:
    from app.layers.revision.fix_layers import pin_query, pin_version

    if fix.get("query"):
        return pin_query(proposed, fix["tool_name"], fix["query"])
    return pin_version(proposed, fix["tool_name"], int(fix["version"]))
