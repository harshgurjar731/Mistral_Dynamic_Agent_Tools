"""
AgentHandoverLayer — after the build lanes: agents for the steps handed over.

Activities and agents are built at the same time (``app.core.concurrent``).
When an activity cannot be built and the user lets an agent do the step, the
agent lane may already have designed and created its agents. This layer runs
after both lanes and makes an agent for exactly those steps, through the same
three layers (design, rules, provisioning), run on a view of the plan that
lists only them. With nothing handed over it does nothing — and in sequence
(``PIPELINE_PARALLEL`` off) the agent lane runs last and makes them itself.

It also applies the chain check's corrections to the example runs, held apart
while the agent lane was reading them.
"""

from __future__ import annotations

import copy
import json
import logging

from app.core.context import PipelineContext
from app.layers.workflow.base import WorkflowStepLayer

logger = logging.getLogger(__name__)


async def _done(c: PipelineContext) -> PipelineContext:
    return c


class AgentHandoverLayer(WorkflowStepLayer):
    name = "agent_handover"
    label = "Agents for handed-over steps"
    detail = ("Designs and creates an agent for each step whose activity could not be built while "
              "the other agents were being made.")

    def __init__(self, design=None, rules=None, provisioning=None):
        from app.layers.workflow.design_layer import AgentDesignLayer
        from app.layers.workflow.provisioning_layer import AgentProvisioningLayer
        from app.layers.workflow.rule_layers import WorkflowAgentRulesLayer

        self.inner = [design or AgentDesignLayer(), rules or WorkflowAgentRulesLayer(),
                      provisioning or AgentProvisioningLayer()]

    async def process(self, ctx: PipelineContext, next):
        from app.layers.workflow.chain_check_layer import (
            CORRECTIONS_KEY, EXAMPLE_CORRECTIONS_KEY, apply_corrections)
        from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY
        from app.layers.workflow.tool_gap_layer import HANDED_TO_AGENT_KEY

        if CORRECTIONS_KEY in ctx.metadata:
            ctx.metadata[SCENARIO_BLUEPRINT_KEY] = ctx.metadata.pop(CORRECTIONS_KEY)
        # Corrections from the builds that no chain check applied.
        pending = ctx.metadata.pop(EXAMPLE_CORRECTIONS_KEY, None)
        if pending and ctx.metadata.get(SCENARIO_BLUEPRINT_KEY):
            apply_corrections(ctx.workflow_spec, ctx.metadata[SCENARIO_BLUEPRINT_KEY], pending)

        spec = ctx.workflow_spec
        made = {a.get("capability_id") for a in spec.provisioned_agents or []}
        handed = set(ctx.metadata.get(HANDED_TO_AGENT_KEY) or [])
        todo = [c for c in spec.capabilities
                if c.id in handed and c.kind == "agent" and not c.reuse_agent_id and c.id not in made]
        if not todo:
            ctx.set_layer_summary(self.name, "Nothing handed over.")
            return await next(ctx)

        ctx.emit("status", f"Making agents for {len(todo)} step(s) handed over from code…")
        ids = {c.id for c in todo}
        view = copy.copy(spec)
        view.capabilities = [c for c in spec.capabilities if c.kind != "agent" or c.id in ids]
        view.provisioned_agents = []
        before = list(spec.provisioned_agents or [])
        ctx.workflow_spec = view
        try:
            for layer in self.inner:
                if ctx.error or not layer.should_run(ctx):
                    continue
                await layer.process(ctx, _done)
        finally:
            ctx.workflow_spec = spec
        new = [a for a in view.provisioned_agents or [] if a.get("capability_id") in ids]
        spec.provisioned_agents = before + new
        ctx.emit("agents_handed_over", json.dumps({"steps": sorted(ids),
                                                   "agents": [a.get("agent_id") for a in new]}))
        ctx.set_layer_summary(self.name, f"{len(new)} of {len(todo)} handed-over step(s) now have "
                                         "an agent.")
        return await next(ctx)
