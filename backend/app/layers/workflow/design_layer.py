"""
AgentDesignLayer — Designs each new workflow agent in its own completion.

The old planner designed every agent a workflow needed inside the single
analysis call that also decided what the workflow was and which agents already
existed. An agent got a few lines of a much larger JSON document, and its
instructions showed it.

Here each new agent gets a completion to itself, with the capability it must
satisfy, what the steps before it produce, and what the steps after it expect.
That last pair is the point: an agent in a pipeline is defined as much by its
contract with its neighbours as by its own purpose, and a whole-workflow prompt
never states that contract for any individual agent.

Designs run concurrently — they are independent by construction, since each is
about one capability — bounded so a twelve-capability workflow does not open
twelve completions at once.
"""

import asyncio
import json
import logging

from app.config import resolve_agent_model, selectable_models_block, settings
from app.core.context import PipelineContext
from app.core.decision import LONG_TIMEOUT_MS, decide, parse_json
from app.core.specs import AgentSpec, GuardrailSpec
from app.layers.agent.guardrail_layer import (
    handles_personal_data, parse_guardrails, screens_for_attacks,
)
from app.layers.workflow.base import WorkflowStepLayer
from app.requirements import ledger
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

_VALID_TIERS = {"foundation", "domain", "use_case"}


def _database_sources(ctx: PipelineContext, cap_id: str) -> str:
    """For an agent step that reads the user's database: where each field of its
    records comes from, as agreed with the real tables; "" for any other agent."""
    from app.layers.workflow.database_contract_layer import AGENT_INTRO, database_steps, sources_block

    if database_steps(ctx).get(cap_id, ("", ""))[1] != "agent":
        return ""
    return sources_block(ctx, cap_id, intro=AGENT_INTRO)


def _example_runs(ctx: PipelineContext, cap_id: str) -> str:
    """This agent's part of the example runs approved with the plan."""
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY, agent_block

    return agent_block(ctx.workflow_spec, cap_id, ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or [])

def _kept(selected, valid: list[str]) -> list[str]:
    if not isinstance(selected, (list, tuple)):
        return []
    valid_set = set(valid)
    return [str(s).strip() for s in selected if str(s).strip() in valid_set]


def _str_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return []


class AgentDesignLayer(WorkflowStepLayer):
    """Produce a full configuration for every capability that needs a new agent."""

    name = "agent_design"
    reads = ("capabilities.plan", "capabilities.agent", "data_contract", "ledger",
             "meta.scenario_blueprint", "knowledge", "inventory.agents", "meta.prerequisites",
             "meta.database_query_bindings")
    writes = ("capabilities.agent", "meta.tool_rationale", "meta.output_contracts")
    appends = ("meta.build_issues", "meta.created", "meta.process_usage", "meta.industry_usage",
               "meta.requirement_usage")
    label = "Design each new agent"
    detail = (
        "Gives every new agent its own focused design pass, against its contract with "
        "its neighbours, and chooses the agent tools it may call."
    )

    async def process(self, ctx: PipelineContext, next):
        from app.config import map_model_name, settings
        from app.prompts_decisions import (
            AGENT_DESIGN_SYSTEM_PROMPT,
            AGENT_DESIGN_USER_PROMPT,
        )
        from app.services.tool_registry import describe_tool

        spec = ctx.workflow_spec
        inv = spec.inventory
        to_design = [
            c for c in spec.capabilities
            if c.kind == "agent" and not c.reuse_agent_id
        ]

        if not to_design:
            logger.info("Every agent capability is satisfied by an existing agent")
            return await next(ctx)

        ctx.emit("status", f"Designing {len(to_design)} agent(s)…")

        by_id = {c.id: c for c in spec.capabilities}
        # Bounded so a large workflow does not open a completion per capability
        # at once. Design calls are the longest in the chain after the DAG layers.
        semaphore = asyncio.Semaphore(max(1, settings.WORKFLOW_DESIGN_CONCURRENCY))

        def _upstream(cap) -> str:
            """What the steps this capability depends on will hand it."""
            items = []
            for dep_id in cap.depends_on:
                dep = by_id.get(dep_id)
                if dep:
                    items.append({"from": dep.id, "produces": dep.outputs, "purpose": dep.purpose})
            return json.dumps(items, indent=2) if items else "Nothing — this is an entry step."

        def _downstream(cap) -> str:
            """What the steps depending on this capability will need from it."""
            items = [
                {"to": other.id, "expects": other.inputs, "purpose": other.purpose}
                for other in spec.capabilities
                if cap.id in other.depends_on
            ]
            return json.dumps(items, indent=2) if items else "Nothing — this is a terminal step."

        from app.process import pipeline as process_knowledge
        from app.build_prereqs import guidance as prerequisites
        from app.knowledge import pipeline as guidance
        from app.layers.agent.archetype import design_block as archetype_block
        from app.safety import apply as safety

        design_system = safety.apply(AGENT_DESIGN_SYSTEM_PROMPT, "workflow_agent_design")

        from app.core.stages import emit_sublayer
        from app.layers.workflow.data_contract_layer import design_block, output_schema_for, row_rules

        for cap in to_design:
            emit_sublayer(ctx, self.name, f"design:{cap.id}", "pending", label=f"Design {cap.name}")

        async def _design_one(cap):
            async with semaphore:
                emit_sublayer(ctx, self.name, f"design:{cap.id}", "active", label=f"Design {cap.name}")
                # This capability's own stage, its controls and exceptions —
                # not the whole process. "" when the run has no process knowledge.
                process_block = process_knowledge.block(
                    ctx, "design", focus=cap.process_stage,
                    extra_instruction=" Write the controls and exceptions that apply into "
                                      "agent_instructions.",
                )
                guidance_text = guidance.block(ctx, "design", focus=cap.process_stage) + archetype_block(cap)
                # The industry facts for this agent's own part of the plan.
                from app.knowledge import industry_pipeline

                industry_text = industry_pipeline.block(ctx, "design", focus=f"{cap.name} {cap.purpose}")
                # The user's own requirements this agent carries out: a long request
                # reaches this prompt only as a summary.
                requirements_text = ledger.block(
                    ctx, "all", capability_id=cap.id, quotes=True,
                    extra_instruction=" Write every rule, formula, threshold and exception this agent "
                                      "applies into agent_instructions exactly as stated — same "
                                      "numbers, units, boundaries and outcomes.",
                )
                raw = await decide(
                    ctx.client,
                    model=settings.MISTRAL_ORCHESTRATOR_MODEL,
                    system=design_system,
                    user=AGENT_DESIGN_USER_PROMPT.format(
                        goal=goal_text(spec, capability_id=cap.id),
                        capability=json.dumps({
                            "id": cap.id,
                            "name": cap.name,
                            "purpose": cap.purpose,
                            "tier": cap.tier,
                            "inputs": cap.inputs,
                            "outputs": cap.outputs,
                        }, indent=2),
                        upstream_outputs=_upstream(cap),
                        downstream_inputs=_downstream(cap),
                        tool_descriptions=inv.get("tool_descriptions", ""),
                        tool_keys=json.dumps(inv.get("tool_keys", [])),
                        connector_descriptions=inv.get("connector_descriptions", ""),
                        connector_ids=json.dumps(inv.get("connector_ids", [])),
                        library_descriptions=inv.get("library_descriptions", ""),
                        library_ids=json.dumps(inv.get("library_ids", [])),
                    ) + requirements_text + process_block + guidance_text + industry_text
                    + prerequisites.block(ctx, cap.id)
                    + design_block(spec, cap) + _example_runs(ctx, cap.id) + _database_sources(ctx, cap.id)
                    + selectable_models_block(),
                    phase=f"agent design ({cap.id})",
                    timeout_ms=LONG_TIMEOUT_MS,
                    temperature=0.2,
                )
                data = parse_json(raw, None)
                if process_block:
                    process_knowledge.record_refs(ctx, self.name, data, target=cap.id)
                if guidance_text:
                    guidance.record_refs(ctx, self.name, data, target=cap.id)
                if industry_text:
                    industry_pipeline.record_refs(ctx, self.name, data, target=cap.id)
                if requirements_text:
                    ledger.record_refs(ctx, self.name, data)
                return cap, data

        results = await asyncio.gather(
            *[_design_one(c) for c in to_design], return_exceptions=True
        )

        designed = 0
        for wanted_cap, item in zip(to_design, results):
            if isinstance(item, Exception):
                # A step without a design gets no agent, and a run then stops at
                # it: the plain configuration is made from its contract instead.
                logger.error("Agent design for '%s' failed: %s", wanted_cap.id, item)
                item = (wanted_cap, None)
            cap, data = item
            if not isinstance(data, dict):
                logger.warning("Agent design for '%s' returned no usable JSON", cap.id)
                cap.spec = self._minimal_spec(cap)
                cap.spec.agent_instructions = (cap.spec.agent_instructions or "") + row_rules(spec, cap.id)
                continue

            model = resolve_agent_model(str(data.get("model") or ""))

            try:
                temperature = float(data.get("temperature"))
            except (TypeError, ValueError):
                temperature = 0.3
            temperature = max(0.0, min(1.0, temperature))

            tier = str(data.get("tier") or "").strip().lower()
            if tier not in _VALID_TIERS:
                tier = cap.tier

            instructions = str(data.get("agent_instructions") or "").strip()
            if len(instructions) < 200:
                logger.warning(
                    "Designed instructions for '%s' are only %d chars — composing a fallback",
                    cap.id, len(instructions),
                )
                instructions = self._compose_instructions(cap, data)

            # A step designed around the user's documents with no library to
            # read is worse than one that says so: its instructions tell it to
            # cite sources it cannot reach. Record the request; provisioning
            # creates it empty.
            requested_library = None
            wanted = data.get("create_library")
            if isinstance(wanted, dict) and wanted.get("name"):
                requested_library = {
                    "name": str(wanted.get("name"))[:100],
                    "description": str(wanted.get("description") or "")[:500],
                }

            agent_spec = AgentSpec(
                agent_name=str(data.get("agent_name") or cap.name)[:100],
                description=str(data.get("description") or cap.purpose)[:500],
                tier=tier,
                model=model,
                temperature=temperature,
                tools=_kept(data.get("tools"), inv.get("tool_keys", [])),
                connectors=_kept(data.get("connectors"), inv.get("connector_ids", [])),
                document_library_ids=_kept(
                    data.get("document_library_ids"), inv.get("library_ids", [])
                ),
                knowledge_graph=bool(data.get("knowledge_graph")),
                agent_instructions=instructions,
                requested_library=requested_library,
                # The capability's own purpose is this agent's subject, so the
                # topic-category guard can recognise it.
                guardrails=parse_guardrails(
                    data.get("guardrails") or {},
                    f"{cap.name} {cap.purpose} {spec.goal}",
                    # What it is handed, by the data contract: records about
                    # people make `pii` its own data, not a sign of harm.
                    personal_data=handles_personal_data(
                        f"{cap.name} {cap.purpose} {spec.goal} {cap.inputs} "
                        + design_block(spec, cap)),
                    # Its own purpose only: the goal speaks for every agent.
                    screens_attacks=screens_for_attacks(f"{cap.name} {cap.purpose}"),
                ),
            )
            agent_spec.rationale["design"] = str(data.get("reasoning") or "")
            # The user's choices before building: their connectors, their databases.
            from app.build_prereqs import apply as prerequisite_choices

            equipped = prerequisite_choices.equip_agent_spec(ctx, agent_spec, cap.id)
            if equipped:
                agent_spec.rationale["prerequisites"] = "Added by your choices: " + ", ".join(equipped)
            db_text = prerequisite_choices.database_instructions(ctx, cap.id)
            if db_text and "## Your databases" not in (agent_spec.agent_instructions or ""):
                agent_spec.agent_instructions = (agent_spec.agent_instructions or "") + db_text

            agent_spec.agent_instructions = (agent_spec.agent_instructions or "") + row_rules(spec, cap.id)

            # Why each kept tool is the agent's to call, rather than a step of
            # its own. Only tools that survived validation are explained.
            raw_tool_why = data.get("tool_rationale")
            tool_why = raw_tool_why if isinstance(raw_tool_why, dict) else {}
            tool_rationale = [
                {
                    "tool": key,
                    "why": str(tool_why.get(key) or ""),
                    "description": describe_tool(key),
                }
                for key in agent_spec.tools
            ]
            ctx.metadata.setdefault("tool_rationale", {})[cap.id] = tool_rationale

            # The output contract is what the data-flow layer writes templates
            # against, so it is carried on the capability rather than buried in
            # the agent's own configuration.
            cap.outputs = cap.outputs or _str_list(data.get("output_contract"))
            typed = output_schema_for(spec, cap.id)
            ctx.metadata.setdefault("output_contracts", {})[cap.id] = {
                "output_contract": str(data.get("output_contract") or ""),
                # With a data contract the structure is the record's schema, not prose.
                "output_contract_detail": (json.dumps(typed) if typed
                                           else str(data.get("output_contract_detail") or "")),
                **({"output_schema": typed} if typed else {}),
            }
            emit_sublayer(ctx, self.name, f"design:{cap.id}", "completed",
                          label=f"Design {cap.name}",
                          summary=f"{agent_spec.agent_name} on {agent_spec.model}"
                                  + (f", {len(agent_spec.tools)} tool(s)" if agent_spec.tools else ""))

            cap.spec = agent_spec
            designed += 1
            g = agent_spec.guardrails
            ctx.emit("agent_designed", json.dumps({
                "capability": cap.id,
                "agent_name": agent_spec.agent_name,
                "tier": agent_spec.tier,
                "model": agent_spec.model,
                "temperature": agent_spec.temperature,
                "tools": agent_spec.tools,
                "tool_rationale": tool_rationale,
                "why_agent": cap.mode_rationale,
                "agent_needs_tools": cap.agent_needs_tools,
                "connectors": agent_spec.connectors,
                "document_library_ids": agent_spec.document_library_ids,
                "knowledge_graph": agent_spec.knowledge_graph,
                "output_contract": str(data.get("output_contract") or ""),
                "instruction_chars": len(instructions),
                # The envelope decided for this specific agent. Shown per agent
                # in the timeline: a workflow's agents carry different risk from
                # one another, and one summary for the whole workflow hides that.
                "guardrails": g.describe() if g else None,
                "requested_library": agent_spec.requested_library,
                "reasoning": agent_spec.rationale["design"],
            }))

        # A capability left without a spec would be bound to nothing by the
        # topology layer, producing a step that cannot run.
        for cap in to_design:
            if cap.spec is None:
                cap.spec = self._minimal_spec(cap)

        logger.info("Designed %d of %d agents", designed, len(to_design))
        return await next(ctx)

    # ── Fallbacks ───────────────────────────────────────────────────────

    def _compose_instructions(self, cap, data: dict) -> str:
        """Build instructions from the capability when the design call was thin."""
        contract = str(data.get("output_contract_detail") or data.get("output_contract") or "")
        outputs = ", ".join(cap.outputs) if cap.outputs else "its result"
        inputs = ", ".join(cap.inputs) if cap.inputs else "the input it is given"
        return (
            f"ROLE:\n"
            f"You are {cap.name}, a specialist step inside an automated workflow.\n\n"
            f"TASK:\n{cap.purpose or 'Perform this step of the workflow.'}\n"
            f"You receive {inputs} and must produce {outputs}.\n\n"
            f"REASONING APPROACH:\n"
            f"Read the input in full before acting. Perform your step exactly as "
            f"described, without expanding your remit into neighbouring steps. "
            f"Where the input is incomplete, work with what is present and record "
            f"what was missing.\n\n"
            f"OUTPUT FORMAT:\n"
            f"{contract or 'Return your result as structured markdown with a clear heading per output item.'}\n"
            f"Another automated step consumes this output, so keep the structure "
            f"consistent and do not add commentary around it.\n\n"
            f"CONSTRAINTS:\n"
            f"- Do not fabricate values. Where a value is unavailable, say so explicitly.\n"
            f"- Do not perform work belonging to another step in the workflow.\n\n"
            f"FALLBACK:\n"
            f"If the input is unusable, return a clearly labelled error describing "
            f"what was wrong with it. Never return an empty response."
        )

    def _minimal_spec(self, cap) -> AgentSpec:
        spec = AgentSpec(
            agent_name=cap.name[:100],
            description=cap.purpose[:500] or f"Performs {cap.name}.",
            tier=cap.tier,
            model=settings.DEFAULT_AGENT_MODEL,
            temperature=0.3,
            tools=[],
            connectors=[],
            document_library_ids=[],
            knowledge_graph=False,
            agent_instructions=self._compose_instructions(cap, {}),
            guardrails=GuardrailSpec(),
        )
        spec.rationale["design"] = "Design call unavailable — composed from the capability."
        return spec
