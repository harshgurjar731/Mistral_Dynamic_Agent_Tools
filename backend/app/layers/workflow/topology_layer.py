"""
StepTopologyLayer — Decides the shape of the execution graph.

The first half of what used to be one DAG completion. That call decided the
steps, their order, their concurrency, every query template, every tool
argument, the input schema and the variable wiring — all at once. The graph is
a structural problem and the templates are a writing problem, and interleaving
them meant neither got sustained attention; templates in particular came back
as bare variable references with no instruction around them.

This layer decides structure only: which steps exist, what each is, how they
connect, and which run concurrently. :class:`DataFlowLayer` writes the
templates against the structure this fixes.
"""

import json
import logging
from typing import Any

from app.core.context import PipelineContext
from app.core.decision import LONG_TIMEOUT_MS
from app.layers.workflow.base import WorkflowDecisionLayer
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

_VALID_TYPES = {"agent", "tool", "connector", "condition", "transform"}

#: Config keys that belong to the binding, not to the data flow. Kept apart so
#: the data-flow layer can write ``config`` freely without being able to
#: rebind a step to a different agent.
BINDING_KEYS = ("agent_id", "tool_name", "connector_id", "connector_name",
                "true_step", "false_step")

def _depends_on(a: str, b: str, deps: dict) -> bool:
    """True when capability ``a`` depends on ``b``, directly or transitively."""
    seen, stack = set(), list(deps.get(a, ()))
    while stack:
        current = stack.pop()
        if current == b:
            return True
        if current in seen:
            continue
        seen.add(current)
        stack.extend(deps.get(current, ()))
    return False


def _dependency_order(ids: list, deps: dict) -> list:
    """Order ids so each comes after the ones it depends on; stable otherwise."""
    ordered, remaining = [], list(ids)
    while remaining:
        ready = [i for i in remaining
                 if not any(_depends_on(i, j, deps) for j in remaining if j != i)]
        pick = ready[0] if ready else remaining[0]
        ordered.append(pick)
        remaining.remove(pick)
    return ordered


def _repair_fan_outs(steps: list, deps: dict) -> None:
    """Make a step with several continuations actually run all of them.

    Both executors follow only ``next_steps[0]`` from a step outside a parallel
    group, so the remaining continuations were silently dropped — the
    subsidence workflow lost its depreciation, underwriting and fraud steps
    this way. Independent targets become one parallel group; if any target
    depends on another, they are chained in dependency order instead.
    """
    by_id = {s["id"]: s for s in steps}
    for step in steps:
        if step["type"] == "condition" or len(step["next_steps"]) < 2:
            continue
        targets = [t for t in step["next_steps"] if t in by_id]
        groups = {by_id[t]["parallel_group"] for t in targets}
        if len(groups) == 1 and None not in groups:
            # Already one group: the engine runs the whole group from its first
            # member, so the step needs to name only that one.
            step["next_steps"] = [targets[0]]
            continue

        order = _dependency_order(targets, deps)
        independent = not any(
            _depends_on(a, b, deps) for a in targets for b in targets if a != b
        )
        if independent:
            group = f"{step['id']}_fanout"
            for t in targets:
                by_id[t]["parallel_group"] = group
            step["next_steps"] = [order[0]]
            logger.warning(
                "Step '%s' fanned out to %s outside a group — made them parallel group '%s'",
                step["id"], targets, group,
            )
        else:
            outside = [n for t in targets for n in by_id[t]["next_steps"] if n not in targets]
            successor = max(set(outside), key=outside.count) if outside else None
            step["next_steps"] = [order[0]]
            for a, b in zip(order, order[1:]):
                by_id[a]["next_steps"] = [b]
                by_id[a]["parallel_group"] = None
            by_id[order[-1]]["next_steps"] = [successor] if successor else []
            by_id[order[-1]]["parallel_group"] = None
            logger.warning(
                "Step '%s' fanned out to dependent steps %s — chained them in dependency order",
                step["id"], order,
            )


def normalise_graph(steps: list, deps: dict) -> list[str]:
    """Fan-outs made runnable and parallel groups converged. Returns what was changed.

    Run on the planned topology and again just before validation, so a later
    layer (oversight inserting a review, data flow) cannot leave a step that
    lists several continuations the engine would never follow.
    """
    import copy

    before = copy.deepcopy([(s["id"], list(s.get("next_steps") or []), s.get("parallel_group"))
                            for s in steps])
    for s in steps:
        s.setdefault("next_steps", [])
        s.setdefault("parallel_group", None)
    _repair_fan_outs(steps, deps)
    groups: dict[str, list[dict]] = {}
    for step in steps:
        if step["parallel_group"]:
            groups.setdefault(step["parallel_group"], []).append(step)
    for group_name, members in groups.items():
        if len({tuple(m["next_steps"]) for m in members}) > 1:
            canonical = max((m["next_steps"] for m in members), key=len)
            for m in members:
                m["next_steps"] = list(canonical)
    after = [(s["id"], list(s["next_steps"]), s["parallel_group"]) for s in steps]
    return [f"{a[0]}: {a[1]} → {b[1]}" + (f" (group {b[2]})" if b[2] != a[2] else "")
            for a, b in zip(before, after) if a != b]


def _reachable(steps: list, entry: str) -> set:
    by_id = {s["id"]: s for s in steps}
    seen, stack = set(), [entry]
    while stack:
        current = stack.pop()
        if current in seen or current not in by_id:
            continue
        seen.add(current)
        step = by_id[current]
        stack.extend(step["next_steps"])
        config = step.get("config") or {}
        stack.extend(v for v in (config.get("true_step"), config.get("false_step")) if v)
        if step.get("parallel_group"):
            stack.extend(o["id"] for o in steps if o.get("parallel_group") == step["parallel_group"])
    return seen


def _wire_unreachable_conditions(steps: list, entry: str, deps: dict) -> None:
    """Route a condition nobody points at from the steps it depends on.

    An unreachable condition is not an inert leftover — it is a business rule
    that silently never runs. The subsidence workflow's fraud gate was one:
    every claim went straight to a settlement letter. The condition's own
    capability dependencies say what it reads, so those producers flow into it.
    """
    by_id = {s["id"]: s for s in steps}
    reachable = _reachable(steps, entry)
    for cond in steps:
        if cond["type"] != "condition" or cond["id"] in reachable:
            continue
        producers = [p for p in deps.get(cond["id"], ()) if p in by_id and p in reachable]
        if not producers:
            logger.warning("Condition '%s' is unreachable and names no reachable producer", cond["id"])
            continue
        for p in producers:
            group = by_id[p].get("parallel_group")
            members = [s for s in steps if group and s.get("parallel_group") == group] or [by_id[p]]
            for m in members:
                m["next_steps"] = [cond["id"]]
        logger.warning("Condition '%s' was unreachable — wired after %s", cond["id"], producers)
        reachable = _reachable(steps, entry)



def _depth(steps: list, entry: str) -> dict:
    """Steps from ``entry`` to each reachable step (breadth first)."""
    by_id = {s["id"]: s for s in steps}
    depth, frontier = {entry: 0}, [entry]
    while frontier:
        nxt = []
        for current in frontier:
            step = by_id.get(current)
            if not step:
                continue
            config = step.get("config") or {}
            following = [*step["next_steps"], *(v for v in (config.get("true_step"), config.get("false_step")) if v)]
            if step.get("parallel_group"):
                following += [o["id"] for o in steps if o.get("parallel_group") == step["parallel_group"]]
            for m in following:
                if m in by_id and m not in depth:
                    depth[m] = depth[current] + 1
                    nxt.append(m)
        frontier = nxt
    return depth


def _wire_unreachable_steps(steps: list, entry: str, deps: dict) -> None:
    """Run a step nobody points at right after the latest step it depends on.

    The Receive-and-verify plan left its damage-notice agent in a parallel group of
    its own with nothing leading to it, so the notice was never drafted. Conditions
    are wired by :func:`_wire_unreachable_conditions`; this does the rest: the step
    is put in sequence after its deepest reachable producer (after the whole group
    when that producer runs in parallel), and keeps its own successors.
    """
    by_id = {s["id"]: s for s in steps}
    for step in steps:
        depth = _depth(steps, entry)
        if step["id"] in depth or step["type"] == "condition":
            continue
        producers = [p for p in deps.get(step["id"], ()) if p in by_id and p in depth and p != step["id"]]
        if not producers:
            logger.warning("Step '%s' is unreachable and names no reachable producer", step["id"])
            continue
        producer = by_id[max(producers, key=lambda p: depth[p])]
        group = producer.get("parallel_group")
        members = [s for s in steps if group and s.get("parallel_group") == group] or [producer]
        after = [n for n in producer["next_steps"] if n != step["id"]]
        if step.get("parallel_group") and not any(
                o is not step and o.get("parallel_group") == step["parallel_group"] for o in steps):
            step["parallel_group"] = None       # a group of one runs nothing in parallel
        for m in members:
            m["next_steps"] = [step["id"]]
        own = [n for n in step["next_steps"] if n != producer["id"] and n not in {m["id"] for m in members}]
        step["next_steps"] = own or after
        logger.warning("Step '%s' was unreachable — now runs after %s", step["id"], producer["id"])


#: ctx.metadata key: the graph planned before the build (``PlanTopologyLayer``),
#: with no agent or activity bound yet. ``StepTopologyLayer`` binds it.
PLANNED_TOPOLOGY_KEY = "planned_topology"

#: The step type each capability kind runs as.
_TYPE_FOR_KIND = {"agent": "agent", "activity": "tool", "connector": "connector", "human_review": "human_review"}

#: Binding hints a plan may carry for the build: a catalogue activity or a
#: connector the model chose. Agents are always bound from provisioning.
_HINT_KEYS = ("tool_name", "connector_id", "connector_name")


def _bind(ctx: PipelineContext, step_id: str, step_type: str, binding: dict) -> dict:
    """The binding config of one agent, tool or connector step.

    The provisioning record, the activity built for the capability and the
    connector execution mode chose win over whatever the model wrote.
    """
    spec = ctx.workflow_spec
    config: dict = {}
    if step_type == "agent":
        agent_ids = {a["agent_id"] for a in spec.provisioned_agents}
        by_capability = {a["capability_id"]: a["agent_id"] for a in spec.provisioned_agents}
        agent_id = str(binding.get("agent_id") or "").strip()
        # Prefer the provisioning record over whatever the model wrote. It
        # knows which agent was actually created for this capability; the model
        # is working from a list it may misquote.
        if step_id in by_capability:
            agent_id = by_capability[step_id]
        elif agent_id not in agent_ids:
            if agent_id:
                logger.warning("Step '%s' binds unknown agent '%s' — leaving unbound for validation",
                               step_id, agent_id)
            agent_id = ""
        if agent_id:
            config["agent_id"] = agent_id

    elif step_type == "tool":
        activity_names = {a["name"] for a in spec.inventory.get("activities", [])}
        tool_name = str(binding.get("tool_name") or "").strip()
        bound = (ctx.metadata.get("activity_bindings") or {}).get(step_id)
        if bound:
            tool_name = bound
        elif tool_name and step_id in (ctx.metadata.get("activity_unbuilt") or []):
            # Named while planning, before this step's own build failed. An activity of
            # another workflow takes and returns other fields: one failed build became
            # twenty errors about names nobody chose.
            logger.warning("Step '%s' — its activity could not be built; '%s' is not used instead",
                           step_id, tool_name)
            tool_name = ""
        if tool_name:
            config["tool_name"] = tool_name
            _pin_activity(ctx, step_id, tool_name, config)
            if tool_name not in activity_names:
                # Not an error here: an activity deferred by ActivityGapLayer
                # carries its checked requirement and is rebuilt on the first
                # run; one that could not be built at all is reported by
                # validation.
                logger.info("Step '%s' references activity '%s' not in the catalogue",
                            step_id, tool_name)

    elif step_type == "connector":
        for key in ("connector_id", "connector_name", "tool_name"):
            value = str(binding.get(key) or "").strip()
            if value:
                config[key] = value
        # The execution-mode decision already chose (and checked) the
        # connector; the topology model may omit or misquote it.
        chosen = next((c.connector_id for c in spec.capabilities
                       if c.id == step_id and c.connector_id), None)
        if chosen:
            config["connector_id"] = chosen
    return config


def _review_config(ctx: PipelineContext, title: Any, role: Any) -> dict:
    return {"title": str(title or "")[:200], "reviewer_role": str(role or "")[:120],
            "instructions": "Approve to continue, correct the values that are wrong, or reject.",
            "on_timeout": "fail", "workflow_name": ctx.workflow_spec.workflow_name}


def _expression_steps(ctx: PipelineContext, topology: dict) -> list:
    """Steps made as decision tables or transforms become ``transform`` steps;
    steps made as api or action steps become ``tool`` steps carrying their operation.

    Their config (program, arguments, types) was decided before data flow, so
    it is kept (``keep_config``). Returns the step ids changed.
    """
    from app.layers.workflow import api_step_layer, expression_step_layer

    made = ctx.metadata.get(expression_step_layer.EXPRESSION_STEPS_KEY) or {}
    api_made = ctx.metadata.get(api_step_layer.API_STEPS_KEY) or {}
    changed = []
    for step in topology.get("steps") or []:
        if step["type"] not in ("tool", "agent", "transform"):
            continue
        if step["id"] in api_made:
            # An api or action step: a tool step carrying its operation, no tool_name.
            step["type"] = "tool"
            step["config"] = api_step_layer.step_config(ctx.workflow_spec, step["id"], api_made[step["id"]])
            changed.append(step["id"])
            continue
        entry = made.get(step["id"])
        if not entry:
            continue
        step["type"] = "transform"
        step["config"] = expression_step_layer.step_config(ctx.workflow_spec, step["id"], entry)
        changed.append(step["id"])
    if changed:
        topology["keep_config"] = list(dict.fromkeys((topology.get("keep_config") or []) + changed))
    return changed


def _finish_graph(ctx: PipelineContext, steps: list, entry_step: str) -> tuple[str, int]:
    """Edges to unknown steps dropped, fan-outs and groups made runnable, an entry
    chosen and unreachable conditions wired. Returns ``(entry_step, groups)``."""
    spec = ctx.workflow_spec
    known_ids = {s["id"] for s in steps}
    for step in steps:
        dropped = [n for n in step["next_steps"] if n not in known_ids]
        if dropped:
            logger.warning("Step '%s' points at unknown steps %s — dropping", step["id"], dropped)
        step["next_steps"] = [n for n in step["next_steps"] if n in known_ids]

    # Repair fan-outs first, so the convergence pass below sees the groups
    # they create.
    deps = {c.id: set(c.depends_on) for c in spec.capabilities}
    _repair_fan_outs(steps, deps)

    # Every branch of a parallel group must converge on the same successor.
    # The execution engine advances a whole group from its first member's
    # next_steps, so divergent branches silently lose their successors.
    groups: dict[str, list[dict]] = {}
    for step in steps:
        if step["parallel_group"]:
            groups.setdefault(step["parallel_group"], []).append(step)
    for group_name, members in groups.items():
        targets = {tuple(m["next_steps"]) for m in members}
        if len(targets) > 1:
            canonical = max((m["next_steps"] for m in members), key=len)
            logger.warning(
                "Parallel group '%s' had divergent successors %s — converging on %s",
                group_name, targets, canonical,
            )
            for m in members:
                m["next_steps"] = list(canonical)

    if entry_step not in known_ids:
        entry_step = steps[0]["id"]
        logger.warning("Entry step missing or unknown — defaulting to '%s'", entry_step)

    _wire_unreachable_conditions(steps, entry_step, deps)
    _wire_unreachable_steps(steps, entry_step, deps)
    return entry_step, len({s["parallel_group"] for s in steps if s.get("parallel_group")})


def _topology_event(ctx: PipelineContext, topology: dict, reasoning: str) -> None:
    ctx.emit("topology", json.dumps({
        "entry_step": topology["entry_step"],
        "steps": [
            {
                "id": s["id"],
                "type": s["type"],
                "description": s["description"],
                "next_steps": s["next_steps"],
                "parallel_group": s["parallel_group"],
            }
            for s in topology["steps"]
        ],
        "reasoning": reasoning,
    }))


class StepTopologyLayer(WorkflowDecisionLayer):
    """Decide steps, types, edges, parallel groups and bindings.

    With an approved plan (``PlanTopologyLayer``) there is nothing left to
    decide: the planned graph is bound to what the build produced, step by
    step, without a model call. The model is asked only when a later check
    sends the run back here — then from the approved plan, to change only what
    the problems require.
    """

    #: Side-effect free: a later check may send the run back here.
    rewindable = True

    name = "step_topology"
    requirements_view = "structure"
    uses_prerequisites = True
    process_view = "topology"
    label = "Shape the graph"
    detail = "Decides which steps exist, how they connect, and which run concurrently."
    phase = "step topology"
    status_message = "Designing the workflow graph…"
    timeout_ms = LONG_TIMEOUT_MS
    #: Bind agents, activities and connectors (``PlanTopologyLayer``: not yet).
    binds = True
    #: ``human_review`` only arrives in an approved plan (its prompt offers it);
    #: this layer's own prompt never asks for one.
    valid_types = _VALID_TYPES | {"human_review"}

    async def process(self, ctx: PipelineContext, next):
        planned = ctx.metadata.get(PLANNED_TOPOLOGY_KEY)
        if self.binds and planned and not (ctx.metadata.get("_repair_issues") or {}).get(self.name):
            self._bind_planned(ctx, planned)
            return await next(ctx)
        return await super().process(ctx, next)

    def _bind_planned(self, ctx: PipelineContext, planned: dict) -> None:
        """The approved graph, bound to the agents and activities the build produced."""
        import copy

        spec = ctx.workflow_spec
        caps = {c.id: c for c in spec.capabilities}
        steps = copy.deepcopy(planned["steps"])
        changed = []
        for step in steps:
            hint = step.pop("hint", None) or {}
            cap = caps.get(step["id"])
            if cap is not None and step["type"] in ("agent", "tool", "connector"):
                wanted = _TYPE_FOR_KIND.get(cap.kind or "agent", "agent")
                if wanted != step["type"]:
                    # An activity that could not be built was handed to an agent.
                    changed.append(f"{step['id']}: {step['type']} → {wanted}")
                    step["type"], hint = wanted, {}
            step["config"] = {**(step.get("config") or {}),
                              **_bind(ctx, step["id"], step["type"], hint)}
        entry, groups = _finish_graph(ctx, steps, planned.get("entry_step") or "")
        spec.topology = {
            "name": spec.workflow_name or planned.get("name") or "generated_workflow",
            "description": spec.description or planned.get("description") or spec.goal,
            "entry_step": entry,
            "steps": steps,
            **({"keep_config": list(planned["keep_config"])} if planned.get("keep_config") else {}),
        }
        spec.rationale["topology"] = planned.get("reasoning") or ""
        changed += [f"{i}: made without code" for i in _expression_steps(ctx, spec.topology)]
        _topology_event(ctx, spec.topology, spec.rationale["topology"])
        unbound = [s["id"] for s in steps if s["type"] in ("agent", "tool") and not
                   (s["config"].get("agent_id") or s["config"].get("tool_name") or s["config"].get("operation"))]
        ctx.set_layer_summary(self.name, "Bound the approved plan: "
                              f"{len(steps)} step(s), {groups} parallel group(s)"
                              + (f"; changed {', '.join(changed)}" if changed else "")
                              + (f"; nothing to run for {', '.join(unbound)}" if unbound else "") + ".")

    def _capabilities(self, ctx: PipelineContext) -> list[dict]:
        spec = ctx.workflow_spec
        return [
            {
                "id": c.id,
                "name": c.name,
                "purpose": c.purpose,
                "tier": c.tier,
                "kind": c.kind,
                "depends_on": c.depends_on,
                "parallelisable": c.parallelisable,
                "bound_activity": (ctx.metadata.get("activity_bindings") or {}).get(c.id),
            }
            # Sub-agents added by PatternExpansionLayer are reached by handoff
            # from their parent, never as steps of their own.
            for c in spec.capabilities if not c.expanded_from
        ]

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        from app.prompts_decisions import (
            STEP_TOPOLOGY_SYSTEM_PROMPT,
            STEP_TOPOLOGY_USER_PROMPT,
        )

        spec = ctx.workflow_spec
        inv = spec.inventory
        user = STEP_TOPOLOGY_USER_PROMPT.format(
            goal=goal_text(spec),
            capabilities=json.dumps(self._capabilities(ctx), indent=2),
            agents=json.dumps(spec.provisioned_agents, indent=2),
            activities=json.dumps(inv.get("activities", []), indent=2),
            connector_descriptions=inv.get("connector_descriptions", ""),
        )
        planned = ctx.metadata.get(PLANNED_TOPOLOGY_KEY)
        if planned:
            from app.core.decision import fit_json

            user += ("\n\nAPPROVED PLAN (the user approved this graph; keep its steps, ids and "
                     "order, and change only what the problems below require):\n"
                     + fit_json({"entry_step": planned.get("entry_step"),
                                 "steps": [{k: s.get(k) for k in ("id", "type", "next_steps",
                                                                  "parallel_group", "config")}
                                           for s in planned.get("steps") or []]}, 8000))
        return STEP_TOPOLOGY_SYSTEM_PROMPT, user

    def _steps_from_answer(self, ctx: PipelineContext, data: dict) -> list[dict]:
        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise ValueError("topology returned no steps")

        steps: list[dict] = []
        seen: set[str] = set()
        approval_ids = {c.id for c in ctx.workflow_spec.capabilities if c.kind == "human_review"}
        for index, raw in enumerate(raw_steps):
            if not isinstance(raw, dict):
                continue
            step_id = str(raw.get("id") or f"step_{index}").strip()
            if step_id in seen:
                continue
            seen.add(step_id)

            step_type = str(raw.get("type") or "").strip().lower()
            if step_type not in self.valid_types:
                step_type = "agent"
            if step_id in approval_ids:
                step_type = "human_review"

            binding = raw.get("binding") if isinstance(raw.get("binding"), dict) else {}
            config: dict = {}
            hint: dict = {}
            if step_type == "condition":
                for key in ("true_step", "false_step"):
                    value = str(binding.get(key) or "").strip()
                    if value:
                        config[key] = value
            elif step_type == "human_review":
                config = _review_config(ctx, raw.get("description") or step_id, binding.get("reviewer_role"))
            elif self.binds:
                config = _bind(ctx, step_id, step_type, binding)
            else:
                hint = {k: str(binding[k]).strip() for k in _HINT_KEYS if binding.get(k)}

            next_steps = raw.get("next_steps")
            next_steps = [str(s).strip() for s in next_steps] if isinstance(next_steps, list) else []

            parallel_group = raw.get("parallel_group")
            parallel_group = str(parallel_group).strip() if parallel_group else None

            step = {
                "id": step_id,
                "type": step_type,
                "tier": raw.get("tier"),
                "description": str(raw.get("description") or "")[:500],
                "next_steps": next_steps,
                "parallel_group": parallel_group or None,
                "config": config,
            }
            if hint:
                step["hint"] = hint
            steps.append(step)
        return steps

    def apply(self, ctx: PipelineContext, data: dict) -> None:
        spec = ctx.workflow_spec
        steps = self._steps_from_answer(ctx, data)
        entry_step, groups = _finish_graph(ctx, steps, str(data.get("entry_step") or "").strip())
        topology = {
            "name": spec.workflow_name or str(data.get("name") or "generated_workflow"),
            "description": spec.description or str(data.get("description") or spec.goal),
            "entry_step": entry_step,
            "steps": steps,
        }
        reviews = [s["id"] for s in steps if s["type"] == "human_review"]
        for review in reviews:
            # What a planned approval reviews: the step that leads into it.
            before = next((s["id"] for s in steps if review in s["next_steps"]), None)
            step = next(s for s in steps if s["id"] == review)
            if before:
                step["config"].setdefault("review_of", before)
            step["parallel_group"] = None
        if reviews:
            topology["keep_config"] = reviews
        _expression_steps(ctx, topology)
        logger.info("Topology: %d steps, entry='%s', %d parallel group(s)",
                    len(steps), entry_step, groups)
        self._store(ctx, topology, str(data.get("reasoning") or ""))

    def _store(self, ctx: PipelineContext, topology: dict, reasoning: str) -> None:
        spec = ctx.workflow_spec
        spec.topology = topology
        spec.rationale["topology"] = reasoning
        _topology_event(ctx, topology, reasoning)

    def _fallback_steps(self, ctx: PipelineContext) -> list[dict]:
        spec = ctx.workflow_spec
        ordered = sorted((c for c in spec.capabilities if not c.expanded_from),
                         key=lambda c: len(c.depends_on))
        steps = []
        for index, cap in enumerate(ordered):
            step_type = _TYPE_FOR_KIND.get(cap.kind or "agent", "agent")
            steps.append({
                "id": cap.id,
                "type": step_type,
                "tier": cap.tier,
                "description": cap.purpose,
                "next_steps": [ordered[index + 1].id] if index + 1 < len(ordered) else [],
                "parallel_group": None,
                "config": _review_config(ctx, cap.name, "") if step_type == "human_review"
                else _bind(ctx, cap.id, step_type, {}) if self.binds else {},
            })
        return steps

    def fallback(self, ctx: PipelineContext) -> None:
        """Build a linear chain from the capability dependency order.

        The capabilities already carry a dependency order, so a chain through
        them is a real workflow rather than a placeholder — worse than a
        designed graph, but genuinely runnable.
        """
        spec = ctx.workflow_spec
        logger.warning("Topology decision failed — falling back to a linear chain")
        steps = self._fallback_steps(ctx)
        if not steps:
            ctx.emit("fatal_error", json.dumps(
                {"error": "Could not build a workflow graph from the goal."}
            ))
            ctx.set_error("Topology construction failed")
            return
        self._store(ctx, {
            "name": spec.workflow_name or "generated_workflow",
            "description": spec.description or spec.goal,
            "entry_step": steps[0]["id"],
            "steps": steps,
        }, "Linear fallback — the topology decision could not be made.")


class PlanTopologyLayer(StepTopologyLayer):
    """The workflow's graph, planned before anything is built — so it can be reviewed.

    The same decision as :class:`StepTopologyLayer` — steps keep their
    capability ids, so the build can bind them later — but no agent exists yet
    and none is bound. Planned approval steps (``human_review``) may be added
    where the requirements ask for a sign-off. The result is kept in
    ``ctx.metadata[PLANNED_TOPOLOGY_KEY]``; ``StepTopologyLayer`` binds it
    after the build.
    """

    name = "plan_topology"
    label = "Plan the graph"
    detail = ("Decides which steps exist, how they connect, which run at the same time and where "
              "a person approves — before anything is built, so you can review it.")
    phase = "plan topology"
    status_message = "Planning the workflow graph…"
    binds = False

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings

        return super().should_run(ctx) and bool(getattr(settings, "PLAN_REVIEW", True))

    async def process(self, ctx: PipelineContext, next):
        return await WorkflowDecisionLayer.process(self, ctx, next)

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        from app.prompts_decisions import (
            STEP_TOPOLOGY_SYSTEM_PROMPT,
            STEP_TOPOLOGY_USER_PROMPT,
        )

        spec = ctx.workflow_spec
        inv = spec.inventory
        caps = self._capabilities(ctx)
        for c in caps:
            cap = next(x for x in spec.capabilities if x.id == c["id"])
            if cap.reuse_agent_id:
                c["reuses_agent"] = cap.reuse_agent_id
            if cap.connector_id:
                c["connector_id"] = cap.connector_id
        user = STEP_TOPOLOGY_USER_PROMPT.format(
            goal=goal_text(spec),
            capabilities=json.dumps(caps, indent=2),
            agents="[] — agents are created after this plan is approved; an agent step is bound "
                   "to its capability's agent by its id. Leave agent_id empty.",
            activities=json.dumps(inv.get("activities", []), indent=2),
            connector_descriptions=inv.get("connector_descriptions", ""),
        )
        user += ("\n\nThis graph is shown to the user for approval before anything is built. "
                 "One more step type is available here: \"human_review\" — a person approves, "
                 "corrects or rejects what the step before it produced before the workflow "
                 "continues. A capability of kind \"human_review\" IS such a step: give it that type, "
                 "and do not add another for the same approval. Add one yourself only where the "
                 "requirements ask for an approval no capability covers. Put the reviewer's role in "
                 "binding.reviewer_role. It never sits in a parallel group.\n"
                 "When the request says what happens after a rejection (return the reasons, notify "
                 "someone), put a \"condition\" step directly after the review: approved cases to the "
                 "next work, rejected ones to the step that reports them. Without it a rejection stops "
                 "the run. In the same way, when a failed check must end the run with a result rather "
                 "than an error, put a condition directly after the checking step. A final reporting "
                 "step may be reached from several branches.")
        return STEP_TOPOLOGY_SYSTEM_PROMPT, user

    def _store(self, ctx: PipelineContext, topology: dict, reasoning: str) -> None:
        from app.layers.workflow.data_contract_layer import mark_optional

        # Before anything is built: a step reached on a branch that skips a record's
        # producer is built to do without that record.
        mark_optional(ctx.workflow_spec, topology["steps"], topology.get("entry_step"))
        ctx.metadata[PLANNED_TOPOLOGY_KEY] = {**topology, "reasoning": reasoning}
        ctx.workflow_spec.rationale["plan_topology"] = reasoning
        reviews = sum(1 for s in topology["steps"] if s["type"] == "human_review")
        groups = len({s["parallel_group"] for s in topology["steps"] if s["parallel_group"]})
        ctx.set_layer_summary(self.name, f"{len(topology['steps'])} step(s), {groups} parallel "
                                         f"group(s), {reviews} approval step(s). " + reasoning)


def _pin_activity(ctx, step_id: str, tool_name: str, config: dict) -> None:
    """Pin the activity version a step was planned against, and keep its requirement.

    The pin keeps a published workflow running the exact code it was planned
    and validated with after a newer version of the activity ships. The
    requirement lets the step rebuild that activity if it has gone missing,
    instead of guessing a specification from the arguments it happens to pass.
    """
    versions = ctx.metadata.get("activity_versions") or {}
    requirements = ctx.metadata.get("activity_requirements") or {}
    bound = (ctx.metadata.get("activity_bindings") or {}).get(step_id)
    if bound and bound == tool_name:
        if versions.get(step_id) is not None:
            config["tool_version"] = versions[step_id]
        if requirements.get(step_id):
            config["code_requirement"] = requirements[step_id]
        return
    # Bound by the model to a catalogue activity rather than by ActivityGapLayer.
    for activity in (ctx.workflow_spec.inventory or {}).get("activities", []):
        if activity.get("name") == tool_name and activity.get("version") is not None:
            config["tool_version"] = activity["version"]
            return
