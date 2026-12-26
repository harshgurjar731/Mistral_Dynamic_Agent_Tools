"""
Workflow Validation — structural checks on a WorkflowDefinition.

The visual builder lets a user assemble any graph they like, so this module is
the gate that stops a malformed DAG from reaching the compiler, the local
engine, or the Mistral server. It runs in three places:

- ``POST /api/workflows/validate``  — live feedback while editing (non-blocking)
- ``POST/PUT /api/workflows``       — on save (errors block, warnings don't)
- ``POST /api/workflows/{n}/publish`` — on publish (errors block)

Severity contract
-----------------
``error``   the workflow cannot execute correctly; save/publish is refused.
``warning`` the workflow will run, but something is probably not intended
            (an unreachable step, an agent step with no query, …).

Every issue carries a stable ``code`` so the frontend can attach a fix-it
affordance without string-matching on the message.
"""

from __future__ import annotations

import re
from typing import Iterable

from app.services.workflow_engine.models import (
    StepType,
    ValidationIssue,
    ValidationResponse,
    WorkflowDefinition,
    WorkflowStep,
)

# Workflow names become Python identifiers in the compiled module
# (``run_{workflow_name}_{step_id}`` and a generated class name), so they are
# restricted to what is safe to interpolate into source code.
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_STEP_ID_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")

MAX_STEPS = 50  # matches the engine's safety cap in execute_workflow()


def _issue(
    severity: str,
    code: str,
    message: str,
    step_id: str | None = None,
    field: str | None = None,
) -> ValidationIssue:
    return ValidationIssue(
        severity=severity, code=code, message=message, step_id=step_id, field=field
    )


# ── Per-step checks ────────────────────────────────────────────────────────


def lacks_agent(step: WorkflowStep) -> bool:
    """True for an agent step with nothing to run: no agent, and no inline model or instructions."""
    cfg = step.config or {}
    return (step.type == StepType.AGENT
            and not any(str(cfg.get(k) or "").strip() for k in ("agent_id", "model", "instructions")))


def missing_agent_message(step_ids: list[str]) -> str:
    """What to tell the user when these agent steps have no agent."""
    named = ", ".join(f"'{s}'" for s in step_ids)
    return (f"No agent is assigned to step{'s' if len(step_ids) > 1 else ''} {named}. Open the workflow "
            f"in the builder, choose or create an agent for {'each' if len(step_ids) > 1 else 'it'}, "
            "save, then run it again.")


def _validate_agent_step(step: WorkflowStep) -> Iterable[ValidationIssue]:
    cfg = step.config or {}

    if lacks_agent(step):
        yield _issue(
            "error", "agent.missing_binding",
            "Agent step must reference an existing agent, or define a model and instructions inline.",
            step.id, "agent_id",
        )

    query = cfg.get("query_template") or cfg.get("query")
    if not query or not str(query).strip():
        yield _issue(
            "warning", "agent.empty_query",
            "Agent step has no query template — the agent will receive an empty prompt.",
            step.id, "query_template",
        )

    # A typed answer: the run holds the agent to this schema, and later steps
    # and the argument checks read its fields. It must describe a record.
    schema = cfg.get("output_schema")
    if schema is not None and schema != {}:
        props = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(schema, dict) or schema.get("type", "object") != "object" \
                or (props is not None and not isinstance(props, dict)):
            yield _issue(
                "error", "agent.bad_output_schema",
                "The output schema must be a JSON Schema object "
                '(e.g. {"type": "object", "properties": {"decision": {"type": "string"}}}).',
                step.id, "output_schema",
            )
        elif not props:
            yield _issue(
                "warning", "agent.empty_output_schema",
                "The output schema declares no properties, so nothing in the answer is checked "
                "and later steps cannot reference its fields.",
                step.id, "output_schema",
            )
        else:
            missing = [r for r in schema.get("required") or [] if r not in props]
            if missing:
                yield _issue(
                    "warning", "agent.bad_output_schema",
                    f"The output schema requires fields it does not declare: {', '.join(map(str, missing))}.",
                    step.id, "output_schema",
                )


def _validate_tool_step(step: WorkflowStep) -> Iterable[ValidationIssue]:
    """Validate a standalone Activity step — an isolated unit of work the
    workflow calls directly, with no agent deciding how or whether to call it.
    """
    cfg = step.config or {}

    from app.step_makers import api as api_steps

    if api_steps.is_api_step(cfg) and not cfg.get("tool_name"):
        # An api or action step: one gateway operation with typed mappings.
        try:
            problems = api_steps.check(cfg)
        except Exception as e:  # noqa: BLE001 — the operation registry is unreachable
            problems = [f"could not be checked: {type(e).__name__}"]
        if cfg.get("step_kind") == "action" and not cfg.get("item_key"):
            problems.append("an action step needs item_key")
        for problem in problems:
            yield _issue("error", "api.invalid", f"The step's operation call: {problem}.", step.id, "operation")
        return

    if not cfg.get("tool_name"):
        yield _issue(
            "error", "tool.missing_name",
            "Activity step must specify which tool to call.",
            step.id, "tool_name",
        )

    # `arguments` is what `run_tool_step` reads at execution time
    # (step_runners.py); `arguments_template` is a legacy key some older saved
    # steps still carry, read here only as a fallback so they still validate.
    args = cfg.get("arguments", cfg.get("arguments_template"))
    if args is not None and not isinstance(args, dict):
        yield _issue(
            "error", "tool.bad_arguments",
            "Activity arguments must be an object mapping parameter names to values or {{variables}}.",
            step.id, "arguments",
        )


def _validate_connector_step(step: WorkflowStep) -> Iterable[ValidationIssue]:
    cfg = step.config or {}

    if not (cfg.get("connector_id") or cfg.get("connector_name")):
        yield _issue(
            "error", "connector.missing_connector",
            "Connector step must reference a connector.",
            step.id, "connector_id",
        )

    if not cfg.get("tool_name"):
        yield _issue(
            "error", "connector.missing_tool",
            "Connector step must specify which of the connector's tools to call.",
            step.id, "tool_name",
        )

    args = cfg.get("arguments", cfg.get("arguments_template"))
    if args is not None and not isinstance(args, dict):
        yield _issue(
            "error", "connector.bad_arguments",
            "Connector arguments must be an object mapping parameter names to values or {{variables}}.",
            step.id, "arguments",
        )

    # A connector step calls the tool directly with a hand-written argument
    # template. That is the right shape for a deterministic pipeline stage, but
    # when the arguments need to be *decided*, attaching the connector to an
    # agent and letting the model call it is usually what the author wants.
    if not args:
        yield _issue(
            "warning", "connector.no_arguments",
            "Connector step passes no arguments. If the call needs arguments derived from "
            "context, attach the connector to an agent instead and let it decide.",
            step.id, "arguments",
        )


def _validate_condition_step(
    step: WorkflowStep, step_ids: set[str]
) -> Iterable[ValidationIssue]:
    from app.services.workflow_engine.expression_sandbox import check_condition

    cfg = step.config or {}
    if not cfg.get("expression"):
        yield _issue(
            "error", "condition.missing_expression",
            "Condition step must define an expression to evaluate.",
            step.id, "expression",
        )
    else:
        problem = check_condition(str(cfg["expression"]))
        if problem:
            yield _issue(
                "error", "condition.cannot_evaluate",
                f"Condition expression cannot be evaluated: {problem}.",
                step.id, "expression",
            )

    # A condition routes via true_step/false_step rather than next_steps.
    branches = [("true_step", cfg.get("true_step")), ("false_step", cfg.get("false_step"))]
    if not any(target for _, target in branches):
        yield _issue(
            "error", "condition.no_branches",
            "Condition step must route to at least one branch (true or false).",
            step.id, "true_step",
        )

    for field, target in branches:
        if target and target not in step_ids:
            yield _issue(
                "error", "condition.dangling_branch",
                f"Condition branch '{field}' points at '{target}', which is not a step in this workflow.",
                step.id, field,
            )


def _validate_transform_step(step: WorkflowStep) -> Iterable[ValidationIssue]:
    from app.services.workflow_engine.expression_sandbox import check_transform

    cfg = step.config or {}
    from app.step_makers import expression as expression_steps

    if expression_steps.is_expression_step(cfg):
        field = "decision_table" if cfg.get("decision_table") else "expression_program"
        try:
            kind, compiled = expression_steps.compiled_for(cfg)
        except Exception as e:  # noqa: BLE001 — any compile failure is the finding
            yield _issue("error", "transform.does_not_compile",
                         f"The step's {field.replace('_', ' ')} does not compile: {e}", step.id, field)
            return
        if kind == "decision":
            for p in compiled.check():
                yield _issue("warning" if p.get("severity") == "warning" else "error",
                             f"decision.{p.get('code', 'problem').lower()}", p["message"], step.id, field)
        return
    if not cfg.get("transform_code") and not cfg.get("mappings"):
        yield _issue(
            "error", "transform.empty",
            "Transform step must define either transform code or field mappings.",
            step.id, "transform_code",
        )
        return
    code = cfg.get("transform_code")
    if code:
        problem = check_transform(str(code))
        if problem:
            yield _issue(
                "error", "transform.cannot_run",
                f"Transform code cannot run: {problem}.",
                step.id, "transform_code",
            )


def _validate_human_review_step(step: WorkflowStep, step_ids) -> Iterable[ValidationIssue]:
    cfg = step.config or {}
    if step.parallel_group:
        yield _issue(
            "error", "human_review.parallel",
            "A human review cannot run inside a parallel group — it waits, and the group would wait with it.",
            step.id, "parallel_group",
        )
    if cfg.get("review_of") and cfg["review_of"] not in step_ids:
        yield _issue(
            "error", "human_review.unknown_subject",
            f"The review is of '{cfg['review_of']}', which is not a step in this workflow.",
            step.id, "review_of",
        )
    if cfg.get("on_timeout") not in (None, "fail", "approve", "escalate"):
        yield _issue("error", "human_review.on_timeout",
                     "on_timeout must be fail, approve or escalate.", step.id, "on_timeout")
    if not cfg.get("reviewer_role"):
        yield _issue("warning", "human_review.no_reviewer",
                     "No reviewer role is named, so anyone with access may decide it.",
                     step.id, "reviewer_role")


def _validate_rejections(steps: list[WorkflowStep]) -> Iterable[ValidationIssue]:
    """A rejection may go on only into a condition that keeps it off the approved branch.

    Checked on every save: an edit of the condition must not quietly let a rejected
    case through.
    """
    from app.layers.workflow.approvals import separates_rejection

    by_id = {s.id: s for s in steps}
    for step in steps:
        if step.type != StepType.HUMAN_REVIEW or (step.config or {}).get("on_reject") != "continue":
            continue
        after = by_id.get((step.next_steps or [None])[0])
        expression = str((after.config or {}).get("expression") or "") if after is not None else ""
        if after is None or after.type != StepType.CONDITION or not separates_rejection(
                expression, {"id": step.id, "config": step.config}):
            yield _issue(
                "error", "human_review.rejection_not_routed",
                f"A rejection at '{step.id}' lets the workflow go on, but the step after it does not send rejected "
                "cases down another branch than approved ones. Put a condition directly after the review that "
                "tests the decision, or set on_reject to \"stop\".", step.id, "on_reject")


_STEP_VALIDATORS = {
    StepType.HUMAN_REVIEW: _validate_human_review_step,
    StepType.AGENT: lambda s, ids: _validate_agent_step(s),
    StepType.TOOL: lambda s, ids: _validate_tool_step(s),
    StepType.CONNECTOR: lambda s, ids: _validate_connector_step(s),
    StepType.CONDITION: _validate_condition_step,
    StepType.TRANSFORM: lambda s, ids: _validate_transform_step(s),
}


# ── Graph-level checks ─────────────────────────────────────────────────────


def _outgoing(step: WorkflowStep) -> list[str]:
    """All step IDs this step can hand control to, including condition branches."""
    targets = list(step.next_steps or [])
    if step.type == StepType.CONDITION:
        for key in ("true_step", "false_step"):
            target = (step.config or {}).get(key)
            if target:
                targets.append(target)
    return targets


def _find_cycle(steps: list[WorkflowStep], entry: str) -> list[str] | None:
    """Return one cycle as a path, or None. Iterative DFS with a colour map."""
    adjacency = {s.id: _outgoing(s) for s in steps}
    WHITE, GREY, BLACK = 0, 1, 2
    colour = {sid: WHITE for sid in adjacency}
    parent: dict[str, str | None] = {}

    def walk(root: str) -> list[str] | None:
        stack: list[tuple[str, int]] = [(root, 0)]
        parent[root] = None
        colour[root] = GREY
        while stack:
            node, index = stack.pop()
            neighbours = adjacency.get(node, [])
            if index < len(neighbours):
                stack.append((node, index + 1))
                nxt = neighbours[index]
                if nxt not in colour:
                    continue  # dangling edge — reported separately
                if colour[nxt] == GREY:
                    # Reconstruct the cycle from nxt back up through parents.
                    path = [nxt, node]
                    cursor = parent.get(node)
                    while cursor is not None and cursor != nxt:
                        path.append(cursor)
                        cursor = parent.get(cursor)
                    if cursor == nxt:
                        path.append(nxt)
                    return list(reversed(path))
                if colour[nxt] == WHITE:
                    colour[nxt] = GREY
                    parent[nxt] = node
                    stack.append((nxt, 0))
            else:
                colour[node] = BLACK
        return None

    for root in [entry] + [s.id for s in steps]:
        if colour.get(root) == WHITE:
            found = walk(root)
            if found:
                return found
    return None


def _reachable_from(steps: list[WorkflowStep], entry: str) -> set[str]:
    """Steps the engine can actually execute, starting from the entry step.

    Parallel-group members are mutually reachable: ``execute_workflow`` runs the
    *whole* group as soon as it lands on any one member, so a sibling with no
    inbound edge of its own still runs. Following explicit edges alone would
    flag every fan-out branch as unreachable.
    """
    adjacency = {s.id: _outgoing(s) for s in steps}

    group_members: dict[str, list[str]] = {}
    for step in steps:
        if step.parallel_group:
            group_members.setdefault(step.parallel_group, []).append(step.id)

    group_of = {s.id: s.parallel_group for s in steps if s.parallel_group}

    seen: set[str] = set()
    frontier = [entry]
    while frontier:
        node = frontier.pop()
        if node in seen or node not in adjacency:
            continue
        seen.add(node)
        frontier.extend(adjacency[node])
        group = group_of.get(node)
        if group:
            frontier.extend(group_members.get(group, []))
    return seen


def _validate_parallel_groups(steps: list[WorkflowStep]) -> Iterable[ValidationIssue]:
    """Parallel branches must fan back into a single shared join step.

    The engine advances past a group using ``group_steps[0].next_steps[0]``, so
    members that disagree about where to go would silently drop branches.
    """
    groups: dict[str, list[WorkflowStep]] = {}
    for step in steps:
        if step.parallel_group:
            groups.setdefault(step.parallel_group, []).append(step)

    for group_id, members in groups.items():
        if len(members) < 2:
            yield _issue(
                "warning", "parallel.single_member",
                f"Parallel group '{group_id}' has only one step — it will run sequentially.",
                members[0].id, "parallel_group",
            )
            continue

        joins = {tuple(m.next_steps or []) for m in members}
        if len(joins) > 1:
            yield _issue(
                "error", "parallel.divergent_join",
                f"All steps in parallel group '{group_id}' must continue to the same next step. "
                f"Found {len(joins)} different continuations.",
                members[0].id, "next_steps",
            )

        for member in members:
            if member.type == StepType.CONDITION:
                yield _issue(
                    "error", "parallel.condition_member",
                    f"Condition steps cannot be part of parallel group '{group_id}' — "
                    "branching inside a concurrent group has no defined join.",
                    member.id, "parallel_group",
                )


# ── Entry point ────────────────────────────────────────────────────────────


def _validate_input_schema(definition: WorkflowDefinition) -> Iterable[ValidationIssue]:
    """The declared run inputs — what the run form is built from and a run is checked against."""
    from app.workflow_inputs import schema

    seen: set[str] = set()
    for field in definition.input_schema or []:
        if not isinstance(field, dict):
            continue
        name = str(field.get("name") or "").strip()
        if not schema.valid_name(name):
            yield _issue(
                "error", "input.bad_name",
                f"Input name '{name}' is not valid — steps reference it as {{{{name}}}}, so use "
                "letters, digits and underscores, starting with a letter.",
                None, "input_schema",
            )
            continue
        if name in seen:
            yield _issue("error", "input.duplicate", f"Input '{name}' is declared twice.",
                         None, "input_schema")
        seen.add(name)

        kind = schema.normalise_type(field.get("type"))
        if kind not in schema.INPUT_TYPES:
            yield _issue(
                "warning", "input.bad_type",
                f"Input '{name}' has type '{field.get('type')}'; the run form treats it as text. "
                f"Use one of: {', '.join(schema.INPUT_TYPES)}.",
                None, "input_schema",
            )

        readers = schema.readers_of(definition, name)
        if not readers:
            yield _issue(
                "warning", "input.unused",
                f"Input '{name}' is asked for on the run form, but no step reads {{{{{name}}}}}.",
                None, "input_schema",
            )
        if kind != "file":
            continue

        unknown = schema.unknown_accept(field)
        if unknown:
            yield _issue(
                "error", "input.bad_accept",
                f"Document input '{name}' accepts unknown file kinds: {', '.join(unknown)}. "
                f"Use: {', '.join(schema.ACCEPT_GROUPS)}.",
                None, "input_schema",
            )
        if readers and not schema.consumer_agent_ids(definition, name):
            yield _issue(
                "warning", "input.document_no_agent",
                f"Document input '{name}' is read only by non-agent steps. They receive its text, "
                "but no agent has its library to search.",
                None, "input_schema",
            )

    for name in schema.implicit_inputs(definition):
        yield _issue(
            "warning", "input.undeclared",
            f"The entry step reads {{{{{name}}}}}, which is not a declared input. Declare it so "
            "the run form asks for it with the right control.",
            definition.entry_step, "input_schema",
        )


def validate_workflow(definition: WorkflowDefinition) -> ValidationResponse:
    """Run every structural check and return the collected issues."""
    issues: list[ValidationIssue] = []
    steps = definition.steps or []
    step_ids = {s.id for s in steps}

    # ── Identity ───────────────────────────────────────────────────────
    if not _NAME_RE.match(definition.name or ""):
        issues.append(_issue(
            "error", "workflow.bad_name",
            "Workflow name must be 3–64 characters, lowercase, starting with a letter, "
            "using only letters, digits and underscores.",
            None, "name",
        ))

    if not steps:
        issues.append(_issue(
            "error", "workflow.no_steps",
            "Workflow must contain at least one step.",
            None, "steps",
        ))
        return _finalise(issues)

    if len(steps) > MAX_STEPS:
        issues.append(_issue(
            "error", "workflow.too_many_steps",
            f"Workflow has {len(steps)} steps; the execution engine caps traversal at {MAX_STEPS}.",
            None, "steps",
        ))

    # ── Step IDs ───────────────────────────────────────────────────────
    seen: set[str] = set()
    for step in steps:
        if not _STEP_ID_RE.match(step.id or ""):
            issues.append(_issue(
                "error", "step.bad_id",
                f"Step id '{step.id}' is not a valid identifier — it is interpolated into "
                "generated Python function names.",
                step.id, "id",
            ))
        if step.id in seen:
            issues.append(_issue(
                "error", "step.duplicate_id",
                f"Duplicate step id '{step.id}'.",
                step.id, "id",
            ))
        seen.add(step.id)

    # ── Entry step ─────────────────────────────────────────────────────
    if not definition.entry_step:
        issues.append(_issue(
            "error", "workflow.no_entry",
            "Workflow must declare an entry step.",
            None, "entry_step",
        ))
    elif definition.entry_step not in step_ids:
        issues.append(_issue(
            "error", "workflow.bad_entry",
            f"Entry step '{definition.entry_step}' is not one of the workflow's steps.",
            None, "entry_step",
        ))

    # ── Edges ──────────────────────────────────────────────────────────
    for step in steps:
        for target in step.next_steps or []:
            if target not in step_ids:
                issues.append(_issue(
                    "error", "step.dangling_edge",
                    f"Step '{step.id}' continues to '{target}', which does not exist.",
                    step.id, "next_steps",
                ))
            elif target == step.id:
                issues.append(_issue(
                    "error", "step.self_loop",
                    f"Step '{step.id}' connects to itself.",
                    step.id, "next_steps",
                ))
        by_group = {s.id: s.parallel_group for s in steps}
        one_group = {by_group.get(t) for t in step.next_steps or []}
        if (len(step.next_steps or []) > 1 and step.type != StepType.CONDITION
                and not (len(one_group) == 1 and None not in one_group)):
            issues.append(_issue(
                "warning", "step.multiple_next",
                f"Step '{step.id}' lists {len(step.next_steps)} continuations, but the engine "
                "follows only the first. Use a parallel group to fan out.",
                step.id, "next_steps",
            ))

    # ── Per-step config ────────────────────────────────────────────────
    for step in steps:
        validator = _STEP_VALIDATORS.get(step.type)
        if validator:
            issues.extend(validator(step, step_ids))
    issues.extend(_validate_rejections(steps))

    # ── Parallel groups ────────────────────────────────────────────────
    issues.extend(_validate_parallel_groups(steps))

    # ── Reachability and cycles ────────────────────────────────────────
    if definition.entry_step in step_ids:
        reachable = _reachable_from(steps, definition.entry_step)
        for step in steps:
            if step.id not in reachable:
                issues.append(_issue(
                    "warning", "step.unreachable",
                    f"Step '{step.id}' cannot be reached from the entry step and will never run.",
                    step.id,
                ))

        cycle = _find_cycle(steps, definition.entry_step)
        if cycle:
            issues.append(_issue(
                "error", "workflow.cycle",
                # ASCII arrow on purpose: this string reaches Windows consoles
                # via logging, where cp1252 cannot encode U+2192.
                "Workflow contains a cycle: " + " -> ".join(cycle),
                cycle[0],
            ))

    # ── Run inputs ─────────────────────────────────────────────────────
    issues.extend(_validate_input_schema(definition))

    # ── Terminal steps ─────────────────────────────────────────────────
    terminals = [s for s in steps if not _outgoing(s)]
    if not terminals:
        issues.append(_issue(
            "error", "workflow.no_terminal",
            "Workflow has no terminal step — every step continues to another.",
        ))

    return _finalise(issues)


def _finalise(issues: list[ValidationIssue]) -> ValidationResponse:
    errors = sum(1 for i in issues if i.severity == "error")
    warnings = sum(1 for i in issues if i.severity == "warning")
    return ValidationResponse(
        valid=errors == 0,
        issues=issues,
        error_count=errors,
        warning_count=warnings,
    )


def format_errors(response: ValidationResponse) -> str:
    """Render error-severity issues as a single line for HTTP error details."""
    return "; ".join(
        f"[{i.code}]{f' {i.step_id}:' if i.step_id else ''} {i.message}"
        for i in response.issues
        if i.severity == "error"
    )
