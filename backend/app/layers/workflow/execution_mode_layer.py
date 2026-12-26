"""
ExecutionModeLayer — Decides how each capability is executed, and prunes.

Split out of ``GoalDecompositionLayer``, which used to decide what work a goal
required *and* whether each unit needed an agent in the same completion. Those
are different questions answered against different evidence: decomposition
reasons about the goal, execution mode reasons about the platform's inventory
and about cost. Asked together, the mode question loses — a planner listing
capabilities reaches for "agent" as the default and every deterministic step
becomes an LLM call that runs on every execution, forever.

This layer also prunes. A capability whose whole output feeds one successor
that could produce it itself, or a duplicate of another capability, is removed
and its dependents rewired. That is the cheapest optimisation available,
because the step that never runs costs nothing and cannot fail.

Pruning is deliberately conservative: foundation-tier capabilities are never
removed (merging a safety gate into the step it guards defeats the gate), and
merges across a parallel boundary are rejected because concurrent steps cannot
absorb one another.
"""

import json
import logging
import re

from app.core.context import PipelineContext
from app.core.decision import LONG_TIMEOUT_MS
from app.layers.workflow.base import WorkflowDecisionLayer
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

_VALID_MODES = {"agent", "activity", "connector", "human_review"}

#: Why a step may be an agent. Anything else is work a function does.
AGENT_REASONS = ("reads_documents", "judgement", "writes_text", "interprets_text", "user_asked")

#: A sentence that may say which steps are agents ("Only step 1 is an agent.
#: Everything else is code or SQL."). The model says what it means.
_STEP_TYPE_WORDS = re.compile(
    r"\bonly\b[^.\n]{0,80}\bagents?\b|\bagents?\b[^.\n]{0,40}\bonly\b"
    r"|\b(?:everything|all|every|any)\s+(?:the\s+)?(?:else|others?|other\s+steps?)\b[^.\n]{0,60}"
    r"\b(?:code|sql|activit(?:y|ies)|functions?)\b"
    r"|\b(?:the\s+)?(?:rest|remaining\s+steps)\b[^.\n]{0,40}\b(?:code|sql|activit(?:y|ies)|functions?)\b"
    r"|\bno\s+(?:other\s+|more\s+|further\s+)?(?:ai\s+|llm\s+)?agents?\b"
    r"|\bwithout\s+(?:any\s+)?(?:ai\s+|llm\s+)?agents?\b", re.IGNORECASE)

_RULE_KEY = "user_step_types"


def step_type_sentences(goal: str) -> list[str]:
    """The user's sentences that may say which steps are agents, word for word."""
    found = [s.strip(" -*\t") for s in re.split(r"(?<=[.!?])\s+|\n+", str(goal or ""))]
    return [s for s in dict.fromkeys(found) if s and _STEP_TYPE_WORDS.search(s)][:5]


def _plain(text: str) -> str:
    return " ".join(str(text or "").lower().split())


class ExecutionModeLayer(WorkflowDecisionLayer):
    """Route each capability to an agent, an activity, or a connector."""

    #: Side-effect free: a plan-review change may send the run back here.
    rewindable = True
    name = "execution_mode"
    requirements_view = "execution_mode"
    process_view = "execution_mode"
    label = "Choose how each step runs"
    detail = "Decides agent vs activity vs integration for each unit of work, and removes what is redundant."
    phase = "execution mode"
    status_message = "Deciding how each step should run…"
    timeout_ms = LONG_TIMEOUT_MS

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        from app.prompts_decisions import (
            EXECUTION_MODE_SYSTEM_PROMPT,
            EXECUTION_MODE_USER_PROMPT,
        )

        spec = ctx.workflow_spec
        inv = spec.inventory

        capabilities = [
            {
                "id": c.id,
                "name": c.name,
                "purpose": c.purpose,
                "tier": c.tier,
                "inputs": c.inputs,
                "outputs": c.outputs,
                "depends_on": c.depends_on,
                "parallelisable": c.parallelisable,
            }
            for c in spec.capabilities
        ]

        return (
            EXECUTION_MODE_SYSTEM_PROMPT,
            EXECUTION_MODE_USER_PROMPT.format(
                goal=goal_text(spec),
                capabilities=json.dumps(capabilities, indent=2),
                activities=json.dumps(inv.get("activities", []), indent=2),
                tool_descriptions=inv.get("tool_descriptions", ""),
                connector_descriptions=inv.get("connector_descriptions", "")
                or "None are attachable.",
            ) + self._user_words(spec),
        )

    @staticmethod
    def _user_words(spec) -> str:
        # From the request itself: a long one is given to prompts as a summary.
        said = step_type_sentences(spec.goal)
        if not said:
            return ""
        return ("\n\nWHAT THE USER WROTE ABOUT STEP TYPES (their words decide; answer in "
                "\"user_step_types\"):\n" + "\n".join(f'- "{s}"' for s in said))

    def apply(self, ctx: PipelineContext, data: dict) -> None:
        spec = ctx.workflow_spec
        by_id = {c.id: c for c in spec.capabilities}

        decisions = data.get("decisions")
        if not isinstance(decisions, list) or not decisions:
            raise ValueError("execution mode returned no decisions")

        rule = self._user_rule(ctx, data)
        unexplained: list[str] = []
        pruned: dict[str, str] = {}   # removed capability id -> id it merged into

        for raw in decisions:
            if not isinstance(raw, dict):
                continue
            cap = by_id.get(str(raw.get("capability_id") or "").strip())
            if cap is None:
                continue

            mode = str(raw.get("mode") or "").strip().lower()
            if mode not in _VALID_MODES:
                mode = "agent"

            # Connector mode must name a connector that is attachable here.
            # Checking only that *some* connector exists let a call to a public
            # API (an exchange-rate feed) through as a connector step with
            # nothing bound, which failed at run time with "Connector step is
            # missing 'connector_id'". Without a usable connector, the work is
            # an HTTP activity: code that calls the API, built and verified by
            # the tool service like any other activity.
            connector_id = str(raw.get("connector_id") or "").strip()
            attachable = set(spec.inventory.get("connector_ids") or [])
            if mode == "connector" and connector_id not in attachable:
                logger.info(
                    "Capability '%s' routed to connector %r, which is not attachable — "
                    "building it as an activity instead", cap.id, connector_id or None,
                )
                mode = "activity"
                connector_id = ""

            rationale = str(raw.get("rationale") or "")
            cap.code_only = rule is not None and cap.id not in rule["agents"] and mode != "human_review"
            if cap.code_only and mode == "agent":
                logger.info("Capability '%s' is code: the user wrote \"%s\"", cap.id, rule["quote"])
                mode = "activity"
                rationale = f'You wrote: "{rule["quote"]}"'
            elif mode == "agent" and rule is None \
                    and str(raw.get("agent_reason") or "").strip().lower() not in AGENT_REASONS:
                unexplained.append(cap.id)

            cap.kind = mode
            cap.connector_id = connector_id or None
            cap.mode_rationale = rationale
            cap.agent_needs_tools = bool(raw.get("agent_needs_tools"))

            merge_into = raw.get("merge_into")
            merge_into = str(merge_into).strip() if merge_into and merge_into != "null" else None
            if raw.get("redundant") and merge_into and merge_into in by_id:
                if cap.tier == "foundation":
                    logger.info(
                        "Refusing to prune foundation capability '%s' — a safety gate "
                        "merged into the step it guards is not a gate", cap.id,
                    )
                elif merge_into == cap.id:
                    logger.warning("Capability '%s' cannot merge into itself", cap.id)
                elif cap.parallelisable and by_id[merge_into].parallelisable:
                    logger.info(
                        "Refusing to merge '%s' into '%s' — concurrent steps cannot absorb one another",
                        cap.id, merge_into,
                    )
                else:
                    pruned[cap.id] = merge_into

        if pruned:
            self._prune(spec, pruned)
        kept = {c.id for c in spec.capabilities}
        ctx.metadata["_unexplained_agents"] = [c for c in unexplained if c in kept]

        counts = {"agent": 0, "activity": 0, "connector": 0}
        for c in spec.capabilities:
            counts[c.kind] = counts.get(c.kind, 0) + 1

        spec.rationale["execution_mode"] = str(data.get("reasoning") or "")
        logger.info(
            "Execution modes: %d agent, %d activity, %d connector (%d pruned)",
            counts["agent"], counts["activity"], counts["connector"], len(pruned),
        )

        ctx.emit("execution_modes", json.dumps({
            "counts": counts,
            "pruned": [
                {"capability": cid, "merged_into": into} for cid, into in pruned.items()
            ],
            "decisions": [
                {
                    "id": c.id,
                    "name": c.name,
                    "mode": c.kind,
                    "tier": c.tier,
                    "agent_needs_tools": c.agent_needs_tools,
                    "rationale": c.mode_rationale,
                }
                for c in spec.capabilities
            ],
            "reasoning": spec.rationale["execution_mode"],
        }))

    def _user_rule(self, ctx: PipelineContext, data: dict) -> dict | None:
        """``{"quote", "agents"}`` when the user limits which steps are agents.

        The model reads the sentence; it counts only when the user really wrote
        it and it is about step types, so a misread request cannot turn steps
        that need judgement into code.
        """
        spec = ctx.workflow_spec
        raw = data.get(_RULE_KEY)
        ctx.metadata["_step_types_answered"] = isinstance(raw, dict) and isinstance(raw.get("limits_agents"), bool)
        if not ctx.metadata["_step_types_answered"] or not raw["limits_agents"]:
            return None
        quote = str(raw.get("quote") or "").strip().strip('"')
        if not quote or _plain(quote) not in _plain(spec.goal) or not _STEP_TYPE_WORDS.search(quote):
            logger.warning("Ignoring a step-type rule the request does not state: %.200r", quote)
            ctx.metadata["_step_types_answered"] = not step_type_sentences(spec.goal)
            return None
        named = {str(a) for a in raw.get("agent_steps") or []}
        agents = named & {c.id for c in spec.capabilities}
        if not agents and (named or re.search(r"\bonly\b", quote, re.IGNORECASE)):
            # It leaves some step an agent, and the answer does not say which one:
            # asked again, not taken as "no agents at all".
            ctx.metadata["_step_types_answered"] = False
            return None
        return {"quote": quote, "agents": agents}

    def postconditions(self, ctx: PipelineContext) -> list[str]:
        problems = []
        said = step_type_sentences(ctx.workflow_spec.goal)
        if said and not ctx.metadata.get("_step_types_answered"):
            problems.append(
                f'the user wrote "{said[0]}" — return "user_step_types" with that sentence as "quote", '
                '"limits_agents" true or false, and "agent_steps": the ids of the steps it lets be agents')
        for cid in ctx.metadata.get("_unexplained_agents") or []:
            problems.append(
                f"'{cid}' is an agent without a valid \"agent_reason\" ({', '.join(AGENT_REASONS)}) — "
                "when none of them is true of the step, its mode is \"activity\"")
        return problems

    def _prune(self, spec, pruned: dict[str, str]) -> None:
        """Drop merged capabilities and rewire everything that depended on them.

        A dependent pointing at a removed id would become an unreachable-step
        validation failure several layers later, where the cause is no longer
        visible.
        """
        # Resolve chains: A merges into B, B merges into C — A must land on C.
        def _resolve(cap_id: str, seen: set[str]) -> str:
            target = pruned.get(cap_id)
            if target is None or target in seen:
                return cap_id
            seen.add(cap_id)
            return _resolve(target, seen)

        survivors = []
        for cap in spec.capabilities:
            if cap.id in pruned:
                logger.info(
                    "Pruned capability '%s' — merged into '%s'", cap.id, pruned[cap.id]
                )
                continue
            cap.depends_on = list(dict.fromkeys(
                _resolve(dep, set()) for dep in cap.depends_on
            ))
            # A capability that ended up depending on itself after rewiring
            # would be a self-loop the topology layer cannot express.
            cap.depends_on = [d for d in cap.depends_on if d != cap.id]
            survivors.append(cap)

        # Absorb the removed capability's outputs into its target, so the
        # data-flow layer still knows those items are produced somewhere.
        by_id = {c.id: c for c in survivors}
        for removed_id, target_id in pruned.items():
            target = by_id.get(_resolve(target_id, set()))
            original = next((c for c in spec.capabilities if c.id == removed_id), None)
            if target and original:
                target.outputs = list(dict.fromkeys(target.outputs + original.outputs))

        spec.capabilities = survivors

    def fallback(self, ctx: PipelineContext) -> None:
        """Leave every capability as an agent step.

        Non-fatal: a workflow of agent steps runs correctly, it is only more
        expensive than it needed to be. Failing the plan over an optimisation
        would trade a working workflow for none at all.
        """
        logger.warning("Execution mode decision failed — every capability stays an agent step")
        for cap in ctx.workflow_spec.capabilities:
            cap.kind = "agent"
            cap.mode_rationale = "Defaulted — the execution-mode decision could not be made."
