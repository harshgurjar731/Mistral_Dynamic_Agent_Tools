"""
RequirementLedgerLayer — the request, read once into quoted requirements.

Runs before decomposition, so the plan is made against a list in which every
rule, number and exception of the request is its own item. Each item quotes
the request word for word, and the quote is checked by code: an item the model
did not read but invented is dropped. See :mod:`app.requirements.ledger`.

Not a model decision with one answer: a long request is read in parts at the
same time. When reading fails, the run carries on exactly as it did before
this layer existed — every prompt reads the whole request.
"""

from __future__ import annotations

import asyncio
import json
import logging

from app.core.context import PipelineContext
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)

#: On the context (never in metadata, which rewinds deep-copy): ``(goal, task)``.
_PREFETCH_ATTR = "_ledger_prefetch"


class RequirementPrefetchLayer(WorkflowStepLayer):
    """Starts reading the requirements while knowledge is looked up (PIPELINE_PARALLEL).

    Reading a long request is the slowest call of the Understand stage and
    needs only the request, so it starts first, in the background;
    ``RequirementLedgerLayer`` takes its result. It wraps the rest of the run
    only to cancel a read nobody took.
    """

    name = "requirement_prefetch"
    timeline = False

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings
        from app.requirements import ledger

        return (super().should_run(ctx) and ledger.enabled()
                and bool(getattr(settings, "PIPELINE_PARALLEL", True))
                and not ctx.workflow_spec.ledger and bool(ctx.workflow_spec.goal))

    async def process(self, ctx: PipelineContext, next):
        from app.requirements import ledger

        goal = ctx.workflow_spec.goal
        task = asyncio.ensure_future(ledger.extract(ctx.client, goal, source="request"))
        setattr(ctx, _PREFETCH_ATTR, (goal, task))
        try:
            return await next(ctx)
        finally:
            if not task.done():
                task.cancel()


def _take_prefetch(ctx: PipelineContext, goal: str):
    """The background read of ``goal``, if one was started for it."""
    found = getattr(ctx, _PREFETCH_ATTR, None)
    if found is None:
        return None
    try:
        delattr(ctx, _PREFETCH_ATTR)
    except AttributeError:
        pass
    started_for, task = found
    if started_for != goal:
        task.cancel()
        return None
    return task


class RequirementLedgerLayer(WorkflowStepLayer):
    name = "requirement_ledger"
    label = "List the requirements"
    detail = ("Turns your request into numbered requirements, each quoted word for word, so every "
              "rule, number and exception reaches the step that carries it out.")

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.requirements import ledger

        if not (super().should_run(ctx) and ledger.enabled()):
            return False
        # Already read (a rewind to an earlier stage, or a plan-review round):
        # the list — and any change requests added to it — is kept.
        return not ctx.workflow_spec.ledger

    async def process(self, ctx: PipelineContext, next):
        from app.requirements import ledger

        spec = ctx.workflow_spec
        ctx.emit("status", "Listing the requirements in your request…")
        try:
            started = _take_prefetch(ctx, spec.goal or "")
            found = await (started if started is not None
                           else ledger.extract(ctx.client, spec.goal or "", source="request"))
        except Exception as e:  # reading failed: plan from the whole request
            logger.warning("Requirements could not be listed: %s", e)
            ctx.set_layer_summary(self.name, "Could not list the requirements — every step reads "
                                             "your whole request instead.")
            return await next(ctx)

        spec.ledger = found["items"]
        spec.goal_summary = found["summary"]
        if found["dropped"]:
            logger.info("Requirements dropped: %s", found["dropped"])
        ctx.emit("requirements", json.dumps({
            "items": spec.ledger, "summary": spec.goal_summary, "dropped": found["dropped"],
        }, default=str))
        line = ledger.summary_line(spec.ledger)
        if found["dropped"]:
            line += f" ({len(found['dropped'])} dropped: not found in the request)"
        ctx.set_layer_summary(self.name, line)
        return await next(ctx)
