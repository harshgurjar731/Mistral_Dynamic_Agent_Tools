"""
RevisionContextLayer — everything an instruction is interpreted against.

No LLM call. Loads the stored definition (the base every later layer diffs
against), what is wrong with it now and the earlier turns of the conversation.
``load_background`` — run by the diagnosis layer beside its own reading, only
when there is an instruction to interpret — adds the agents, activities and
connectors a new or changed step may bind to.
"""

import asyncio
import logging

from app.core.context import PipelineContext
from app.core.layer import Layer, NextFn

logger = logging.getLogger(__name__)

#: Earlier turns shown to the intent layer — enough for "undo that" and for an
#: answer to its own question, not a transcript.
_HISTORY_TURNS = 8


def definition_payload(definition) -> dict:
    """A definition as the revision layers handle it: plain JSON, no record columns."""
    data = definition.model_dump(mode="json", exclude={"created_at", "updated_at"})
    data.pop("has_unpublished_changes", None)
    return data


class RevisionContextLayer(Layer):
    """Load the workflow, its issues, the conversation and the bindable catalogue."""

    name = "revision_context"
    label = "Read the workflow"
    detail = "Loads the saved workflow, what is wrong with it, and what its steps can use."

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        from app.services.workflow_engine.engine import get_workflow
        from app.services.workflow_engine.rule_validation import validate_with_rules
        from app.workflow_revisions import store

        spec = ctx.revision_spec
        definition = await asyncio.to_thread(get_workflow, spec.workflow_name)
        if definition is None:
            ctx.set_error(f"Workflow '{spec.workflow_name}' not found.")
            return await next(ctx)
        if not definition.steps:
            ctx.set_error("This workflow exists only on the Mistral server — there is no "
                          "local definition to revise.")
            return await next(ctx)

        spec.base = definition_payload(definition)
        spec.base_hash = definition.semantic_hash()
        spec.saved_at = getattr(definition, "updated_at", None)
        # The proposal's inputs are made accurate after every edit
        # (RevisionNormaliseLayer); the base gets the same pass, so the diff
        # shows what the edits changed and not that tidying.
        from app.layers.revision.repair_layer import finalise_inputs

        finalise_inputs(spec.base)
        # The same checks the proposal gets (review_layers.validation_of). With the
        # structural ones alone, every rule the workflow already broke counted as an
        # error the edit introduced, and sent it to the repair rounds for nothing.
        issues, history = await asyncio.gather(
            validate_with_rules(definition, client=ctx.client),
            asyncio.to_thread(store.list_revisions, spec.workflow_name, limit=_HISTORY_TURNS))
        spec.base_issues = [i.model_dump() for i in issues.issues]
        spec.history = [
            {k: r.get(k) for k in ("instruction", "status", "summary", "clarification", "error") if r.get(k)}
            for r in history
        ]

        # The id given for a focus step must exist; a stale selection is dropped
        # rather than fed to the model as if it were real.
        known = {s["id"] for s in spec.base["steps"]}
        spec.focus_step_ids = [i for i in spec.focus_step_ids if i in known]

        ctx.set_layer_summary(
            self.name,
            f"{len(spec.base['steps'])} steps, {len(spec.base_issues)} open issue(s)"
            + (f", focused on {', '.join(spec.focus_step_ids)}" if spec.focus_step_ids else ""),
        )
        return await next(ctx)


async def load_background(ctx: PipelineContext) -> None:
    """What a new or changed step may use, and the knowledge the workflow was built with.

    Read side by side, while the failed run is read (``RevisionDiagnosisLayer``).
    The knowledge is a help: when it cannot be read the turn goes on without it."""
    spec = ctx.revision_spec

    async def knowledge() -> None:
        try:
            await _load_process_knowledge(ctx, spec.workflow_name)
        except Exception as e:  # noqa: BLE001
            logger.warning("Knowledge for '%s' could not be read; going on without it: %s", spec.workflow_name, e)

    spec.catalog, _ = await asyncio.gather(_catalog(ctx), knowledge())


async def _load_process_knowledge(ctx: PipelineContext, workflow_name: str) -> None:
    """Ground a revision in the process the workflow was built for, if any.

    Only workflows built with process knowledge carry an ``implements_process``
    annotation, so every other workflow revises exactly as before.
    """
    from app.process import context as pk_context, pipeline as pk, resolver

    try:
        docs = await asyncio.to_thread(resolver.documents_for_subject, "workflow", workflow_name)
    except Exception as e:
        logger.debug("No process knowledge for revision of %s: %s", workflow_name, e)
        return
    if docs:
        ctx.metadata[pk.CONTEXT_KEY] = pk_context.build(docs, mode="workflow")
        ctx.metadata[pk.USAGE_KEY] = {}

    # Build guidance follows the same rule as process knowledge: none in scope,
    # nothing set, and the revision prompt is unchanged.
    from app.knowledge.retrieval import facts_from
    from app.layers.knowledge_context_layer import resolve_guidance

    from app.layers.knowledge_context_layer import derived_requirements

    spec = ctx.revision_spec
    goal = " ".join(filter(None, [spec.instruction, (spec.base or {}).get("description", "")]))
    content = docs[0].get("content") if docs else None
    await resolve_guidance(
        ctx, goal=goal, concept_ids=[d.get("concept_id") for d in docs or []],
        facts=facts_from(content, derived_requirements(content)),
        subject="workflow", process=ctx.metadata.get(pk.CONTEXT_KEY))

    # Industry knowledge for the industry the workflow was filed under (its
    # domain annotations) and its process document's domain. None in scope:
    # nothing set, and the revision prompt is unchanged.
    from app.knowledge import industry, industry_pipeline

    concepts = [d.get("concept_id") for d in docs or [] if d.get("concept_id")]
    try:
        from app.catalog import store as catalog_store
        from app.catalog.vocab import Predicate

        concepts += catalog_store.annotations_for("workflow", workflow_name).get(
            Predicate.SERVES_DOMAIN.value, []) or []
    except Exception as e:
        logger.debug("No domain annotations for revision of %s: %s", workflow_name, e)
    industry_pipeline.attach(ctx, await industry.resolve(
        ctx.client, goal=goal, concept_ids=concepts, process=ctx.metadata.get(pk.CONTEXT_KEY),
        mode=industry_pipeline.industry_request(ctx).get("mode")))


async def _catalog(ctx: PipelineContext) -> dict:
    """Agents, activities and connectors a step may bind to. Never raises."""
    from app.layers.workflow.inventory_layer import summarise_instructions
    from app.services import agent_service, connector_service
    from app.services.tool_resolver import tool_resolver

    tools, agents_resp, connectors = await asyncio.gather(
        tool_resolver.list_tools(),
        agent_service.list_agents(ctx.client, page=0, page_size=100),
        connector_service.describe_for_prompt(None),
        return_exceptions=True,
    )

    activities = []
    for t in tools if isinstance(tools, list) else []:
        if t.get("purpose") != "activity":
            continue
        schema = t.get("schema") or {}
        fn = schema.get("function", {}) if isinstance(schema, dict) else {}
        name = fn.get("name") or t.get("name")
        if not name:
            continue
        params = fn.get("parameters", {}) or {}
        activities.append({
            "name": name,
            "description": fn.get("description") or "",
            "parameters": params.get("properties", {}),
            "required": params.get("required", []),
            "output_schema": t.get("output_schema"),
        })

    agents = [
        {
            "id": a.get("id"),
            "name": a.get("name"),
            "description": a.get("description") or "",
            "instructions": summarise_instructions(a.get("instructions", "")),
        }
        for a in (agents_resp.get("items", []) if isinstance(agents_resp, dict) else [])
        if a.get("id")
    ]

    if isinstance(connectors, Exception):
        logger.warning("Connectors unavailable for revision: %s", connectors)
        connector_text = "(none available)"
    else:
        connector_text = connectors[0]

    return {"agents": agents, "activities": activities, "connectors": connector_text}
