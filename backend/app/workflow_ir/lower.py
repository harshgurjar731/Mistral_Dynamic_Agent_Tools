"""
Lowering the IR to the ``WorkflowDefinition`` the engine runs (design §8.8).

* a node → one step: ``data`` → ``tool`` (the saved query, ``config.gateway``),
  ``code`` → ``tool``, ``api`` → ``connector``, ``agent``, ``human_review``,
  ``condition`` and ``transform`` keep their type;
* arguments come from the data edges, never from a model: a run input is
  ``{{name}}``, another step's record ``{{step_<id>_output.<record>}}``;
* each argument's type goes in ``config.param_types`` so the engine never
  guesses (a string ``"1"`` given for an integer ``line_no`` is coerced at the
  run-input boundary only);
* ``next_steps`` from the ordering edges; condition outcomes from ``when``;
* run inputs become ``input_schema`` with the catalog's types.

A node of kind ``blocked``, or an IR with blocker/error diagnostics, is not
lowered.
"""

from __future__ import annotations

from typing import Optional

from app.workflow_ir.model import WorkflowIR

_STEP_TYPE = {"data": "tool", "code": "tool", "api": "connector", "action": "tool", "agent": "agent",
              "human_review": "human_review", "condition": "condition", "transform": "transform",
              "decision": "transform", "connector": "connector"}


class LoweringError(ValueError):
    pass


def _input_type(schema: dict) -> str:
    t = schema.get("type")
    t = next((x for x in t if x != "null"), "string") if isinstance(t, list) else (t or "string")
    return {"integer": "integer", "number": "number", "boolean": "boolean", "array": "array",
            "object": "object"}.get(t, "string")


def lower(ir: WorkflowIR, *, bindings: Optional[dict] = None) -> dict:
    """The definition, as a dict ``WorkflowDefinition(**…)`` accepts.

    ``bindings``: ``{node id: config}`` — what the build made for each node
    (``tool_name`` of the saved query or activity, ``agent_id``, ``connector_id``).
    """
    bindings = bindings or {}
    blocked = [n.id for n in ir.nodes if n.kind == "blocked"]
    if blocked:
        raise LoweringError(f"Steps {', '.join(blocked)} are blocked: connect the systems they use first.")
    run_inputs = {p.name for p in ir.inputs}
    steps = []
    for node in ir.nodes:
        step_type = _STEP_TYPE.get(node.kind)
        if step_type is None:
            raise LoweringError(f"{node.id}: kind {node.kind} cannot be lowered yet.")
        arguments: dict = {}
        param_types: dict = {}
        for edge in ir.edges:
            if edge.order_only or edge.target.partition(".")[0] != node.id:
                continue
            port = edge.target.partition(".")[2]
            src_node, _, src_port = edge.source.partition(".")
            if src_node == "input" and src_port in run_inputs:
                arguments[port] = f"{{{{{src_port}}}}}"
            else:
                arguments[port] = f"{{{{step_{src_node}_output.{src_port}}}}}"
            schema = next((p.type for p in node.inputs if p.name == port), None)
            if schema:
                param_types[port] = schema
        config: dict = {**{k: v for k, v in node.config.items()
                           if k not in ("sql", "writes", "entities", "constants")},
                        **(bindings.get(node.id) or {})}
        if step_type == "tool":
            config.setdefault("tool_name", f"dbq_{node.id}" if node.kind == "data" else node.id)
            config["arguments"] = arguments
            if node.kind == "data":
                config["gateway"] = True
        elif step_type == "agent":
            if arguments:
                config.setdefault("query_template", "\n".join(f"{k}: {v}" for k, v in arguments.items()))
        elif step_type == "connector":
            config.setdefault("arguments", arguments)
        if param_types:
            config["param_types"] = param_types
        next_steps = []
        for edge in ir.edges:
            if edge.order_only and edge.source == node.id and edge.when is None and edge.target not in next_steps:
                next_steps.append(edge.target)
            if edge.order_only and edge.source == node.id and edge.when in ("true", "false"):
                config[f"{edge.when}_step"] = edge.target
        steps.append({"id": node.id, "type": step_type, "description": node.purpose or node.label,
                      "config": config, "next_steps": next_steps, "parallel_group": node.parallel_group})
    input_schema = [{"name": p.name, "type": _input_type(p.type), "required": p.required,
                     "description": str(p.type.get("description") or ""),
                     **({"schema": p.type} if _input_type(p.type) in ("object", "array") else {})}
                    for p in ir.inputs]
    return {"name": ir.name, "description": ir.description, "steps": steps,
            "entry_step": ir.entry or (steps[0]["id"] if steps else ""), "input_schema": input_schema,
            "variables": {}}
