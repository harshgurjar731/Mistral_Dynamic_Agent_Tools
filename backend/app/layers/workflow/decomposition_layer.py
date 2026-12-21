"""
GoalDecompositionLayer — Decides what work the goal requires.

The first judgement in the workflow chain, and deliberately blind to the
inventory: it decides what work must happen, not who does it. The old analysis
prompt answered both at once, which is how a planner ends up proposing to
create an agent that is already sitting in the inventory — asked to design and
to check for duplicates in the same breath, the design half dominates.

Reuse is now a separate decision in :mod:`~app.layers.workflow.reuse_layer`,
made against this layer's output.
"""

import json
import logging

from app.core.context import PipelineContext
from app.core.decision import LONG_TIMEOUT_MS, DecisionLayer
from app.core.specs import CapabilitySpec
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

_VALID_TIERS = {"foundation", "domain", "use_case"}


def _slug(text: str, fallback: str) -> str:
    """Coerce to a snake_case identifier usable as a step id."""
    cleaned = "".join(c if c.isalnum() else "_" for c in str(text or "").strip().lower())
    cleaned = "_".join(part for part in cleaned.split("_") if part)
    return cleaned[:64] or fallback


def _str_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return []


def _stage_ref(ctx: PipelineContext, value) -> str | None:
    """A capability's process stage, only if it names a real stage."""
    from app.process import pipeline as process_knowledge

    pc = process_knowledge.active(ctx)
    if not pc or not value:
        return None
    stage = str(value).strip().split(":", 1)[-1].strip().lower().replace(" ", "_")
    return stage if f"stage:{stage}" in (pc.get("refs") or {}) else None


def _record_stage_mapping(ctx: PipelineContext, layer: str, capabilities: list) -> None:
    """Which stage each capability covers — and which stages none covers."""
    from app.process import pipeline as process_knowledge

    pc = process_knowledge.active(ctx)
    if not pc:
        return
    covered = {c.process_stage for c in capabilities if c.process_stage}
    items = [{"ref": f"stage:{c.process_stage}", "how": f"performed by capability '{c.id}'"}
             for c in capabilities if c.process_stage]
    items += [{"ref": s["_ref"], "how": "no capability covers this stage"}
              for s in pc.get("stages") or [] if s["_ref"].split(":", 1)[1] not in covered]
    process_knowledge.record(ctx, layer, items)


def _coverage_event(spec) -> dict:
    from app.requirements import ledger

    cov = ledger.coverage(spec)
    return {k: cov[k] for k in ("total", "covered", "out_of_scope", "uncovered")}


class GoalDecompositionLayer(DecisionLayer):
    """Break the goal into the ordered capabilities it requires."""

    #: Side-effect free: a plan-review change may send the run back here.
    rewindable = True
    name = "goal_decomposition"
    process_view = "decomposition"
    requirements_view = "decomposition"
    label = "Decompose the goal"
    detail = "Decides what work the goal requires, before deciding who does it."
    phase = "goal decomposition"
    status_message = "Decomposing the goal into capabilities…"
    timeout_ms = LONG_TIMEOUT_MS

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        from app.prompts_decisions import (
            GOAL_DECOMPOSITION_SYSTEM_PROMPT,
            GOAL_DECOMPOSITION_USER_PROMPT,
        )

        inv = ctx.workflow_spec.inventory
        return (
            GOAL_DECOMPOSITION_SYSTEM_PROMPT,
            GOAL_DECOMPOSITION_USER_PROMPT.format(
                goal=goal_text(ctx.workflow_spec),
                scope_description=inv.get("scope_description") or "no specific domain matched",
            ),
        )

    def process_block(self, ctx: PipelineContext) -> str:
        from app.process import pipeline as process_knowledge

        return process_knowledge.block(
            ctx, self.process_view,
            extra_instruction=(
                " Also give every capability a \"process_stage\" field: the id of the stage it "
                "performs (without the \"stage:\" prefix), or null — and when null, a "
                "\"process_deviation\" field saying in one sentence why this capability is not a "
                "process stage. Every stage the goal needs should be covered by a capability."
            ),
        )

    def requirements_block(self, ctx: PipelineContext) -> str:
        from app.requirements import ledger

        return ledger.block(
            ctx, self.requirements_view,
            extra_instruction=(
                " Instead of a top-level \"requirement_refs\", give every capability a "
                "\"requirement_refs\" field: the ids of the requirements it carries out. Every "
                "requirement must be carried out by at least one capability — a capability's "
                "purpose should say how it meets the rules and thresholds assigned to it. If the "
                "workflow deliberately will not carry out a requirement (it is background, or "
                "outside what a workflow can do), list it in a top-level \"out_of_scope\": "
                "[{\"ref\": \"req:…\", \"reason\": \"<one sentence>\"}]. Constraints that "
                "apply to the whole workflow go on every capability they constrain."
            ),
        )

    def postconditions(self, ctx: PipelineContext) -> list[str]:
        from app.requirements import ledger

        if not ledger.active(ctx):
            return []
        uncovered = ledger.coverage(ctx.workflow_spec)["uncovered"]
        issues = [f"Requirement {u['id']} ({u['type']}: \"{u['text'][:160]}\") is carried out by no "
                  "capability. Add it to the requirement_refs of the capability that does it (add "
                  "a capability if none does), or list it in out_of_scope with a reason."
                  for u in uncovered[:15]]
        if len(uncovered) > 15:
            issues.append(f"…and {len(uncovered) - 15} more requirements no capability carries out.")
        return issues

    def apply(self, ctx: PipelineContext, data: dict) -> None:
        from app.requirements import ledger

        spec = ctx.workflow_spec
        # Replace, never add: a repair answers again from the start.
        for item in spec.ledger:
            if item.get("marked_by") == self.name:
                for key in ("status", "reason", "marked_by"):
                    item.pop(key, None)

        spec.workflow_name = _slug(data.get("workflow_name"), "generated_workflow")
        spec.description = str(data.get("description") or spec.goal)[:1000]

        raw_caps = data.get("capabilities")
        if not isinstance(raw_caps, list) or not raw_caps:
            raise ValueError("decomposition returned no capabilities")

        capabilities: list[CapabilitySpec] = []
        seen: set[str] = set()
        for index, raw in enumerate(raw_caps):
            if not isinstance(raw, dict):
                continue
            cap_id = _slug(raw.get("id") or raw.get("name"), f"step_{index}")
            # Ids are the join key for every layer after this one — topology
            # keeps them as step ids and data flow matches on them — so a
            # duplicate would silently collapse two units of work into one.
            while cap_id in seen:
                cap_id = f"{cap_id}_{index}"
            seen.add(cap_id)

            tier = str(raw.get("tier") or "").strip().lower()

            capabilities.append(CapabilitySpec(
                id=cap_id,
                name=str(raw.get("name") or cap_id.replace("_", " ").title())[:100],
                purpose=str(raw.get("purpose") or "")[:500],
                tier=tier if tier in _VALID_TIERS else "domain",
                # ``kind`` is ExecutionModeLayer's decision, not this layer's.
                inputs=_str_list(raw.get("inputs")),
                outputs=_str_list(raw.get("outputs")),
                depends_on=[_slug(d, "") for d in _str_list(raw.get("depends_on"))],
                parallelisable=bool(raw.get("parallelisable")),
                process_stage=_stage_ref(ctx, raw.get("process_stage")),
                process_deviation=str(raw.get("process_deviation") or "")[:300] or None,
                requirement_refs=ledger.known_refs(spec, raw.get("requirement_refs")),
            ))

        # Drop dependencies on capabilities that were never emitted. The
        # topology layer treats these as edges, and an edge to a nonexistent
        # step becomes an unreachable-step validation failure much later.
        known = {c.id for c in capabilities}
        for cap in capabilities:
            unknown = [d for d in cap.depends_on if d not in known]
            if unknown:
                logger.warning(
                    "Capability '%s' depends on unknown ids %s — dropping those edges",
                    cap.id, unknown,
                )
            cap.depends_on = [d for d in cap.depends_on if d in known]

        spec.capabilities = capabilities
        spec.rationale["decomposition"] = str(data.get("reasoning") or "")
        _record_stage_mapping(ctx, self.name, capabilities)
        if ledger.active(ctx):
            for ref in ledger.mark_out_of_scope(spec, data.get("out_of_scope")):
                ledger.by_id(spec)[ref]["marked_by"] = self.name
            ctx.metadata.setdefault(ledger.USAGE_KEY, {})[self.name] = list(dict.fromkeys(
                r for c in capabilities for r in c.requirement_refs))

        logger.info(
            "Decomposed '%s' into %d capabilities: %s",
            spec.workflow_name, len(capabilities), [c.id for c in capabilities],
        )

        ctx.emit("capabilities", json.dumps({
            "workflow_name": spec.workflow_name,
            "description": spec.description,
            "capabilities": [
                {
                    "id": c.id,
                    "name": c.name,
                    "purpose": c.purpose,
                    "tier": c.tier,
                    "depends_on": c.depends_on,
                    "parallelisable": c.parallelisable,
                    **({"process_stage": c.process_stage} if c.process_stage else {}),
                    **({"process_deviation": c.process_deviation} if c.process_deviation else {}),
                    **({"requirement_refs": c.requirement_refs} if c.requirement_refs else {}),
                }
                for c in capabilities
            ],
            "reasoning": spec.rationale["decomposition"],
            **({"requirement_coverage": _coverage_event(spec)} if ledger.active(ctx) else {}),
        }))

    def fallback(self, ctx: PipelineContext) -> None:
        """Decomposition is load-bearing — without it there is nothing to plan.

        Every layer after this one iterates the capability list, so an empty
        list would produce a workflow with no steps rather than an error the
        user can act on. Fail the run here instead.
        """
        ctx.emit(
            "fatal_error",
            json.dumps({"error": "Could not decompose the goal into capabilities. "
                                 "Try stating the goal more concretely."}),
        )
        ctx.set_error("Goal decomposition failed")
