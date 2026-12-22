"""
The IR from the planner's results (design §8.7).

Phase 3 lifts the IR from what the planning layers already produce, rather
than having ``PlanTopologyLayer`` emit it:

* nodes — the capabilities, with the kind chosen by ``step_makers.kind`` and
  the planned graph's extra steps (``human_review``, ``condition``);
* ports and data edges — the data contract: a capability consumes records
  (input ports) and produces one (output port); a record's origin is a
  capability or ``run_input``;
* ordering edges — the planned graph's ``next_steps``;
* systems — the database steps' connections, their tables and the access the
  work needs (the build prerequisites), and the business system each serves.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Optional

from app.step_makers import kind as step_kind
from app.workflow_ir.model import EffectDecl, Edge, Node, Port, SystemUse, WorkflowIR

RUN_INPUT = "run_input"

#: Words in a capability's name or purpose that mean it changes data.
_WRITE_WORDS = re.compile(r"\b(record|records|recording|insert|inserts|update|updates|updating|write|writes|"
                          r"save|saves|create|creates|mark|marks|set|sets|post|posts|log|logs|register|"
                          r"registers|store|stores|delete|deletes|raise|raises|open|opens|close|closes)\b", re.I)


def _attr(obj: Any, name: str, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _snake(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (text or "workflow").lower()).strip("_") or "workflow"


def from_plan(*, name: str, description: str = "", capabilities: list, data_contract: Optional[dict],
              topology: Optional[dict] = None, database_steps: Optional[dict] = None,
              database_tables: Optional[dict] = None, agent_database_steps: Optional[dict] = None,
              prerequisites: Optional[list] = None, sql: Optional[dict] = None) -> WorkflowIR:
    """``sql``: ``{capability id: statement}`` when the data steps are already written."""
    database_steps = dict(database_steps or {})
    database_tables = dict(database_tables or {})
    agent_database_steps = dict(agent_database_steps or {})
    records = copy.deepcopy((data_contract or {}).get("records") or {})
    bindings = (data_contract or {}).get("bindings") or {}
    planned = {s.get("id"): s for s in (topology or {}).get("steps") or [] if isinstance(s, dict)}

    # Which business system each connection serves, what access the work needs,
    # and which systems are still unconnected (K0).
    business: dict[str, str] = {}
    access: dict[str, str] = {}
    unlinked: dict[str, str] = {}
    for item in prerequisites or []:
        if _attr(item, "category") != "database":
            continue
        label = _attr(item, "label") or _attr(item, "name") or ""
        conn = _attr(item, "connection_name")
        status = _attr(item, "status")
        if conn and status == "database":
            business.setdefault(conn, label)
            if _attr(item, "access") == "read_write":
                access[conn] = "read_write"
        elif status in ("pending", "deferred"):
            for cap_id in _attr(item, "used_by") or []:
                unlinked[cap_id] = label

    nodes: list[Node] = []
    edges: list[Edge] = []
    produced_by: dict[str, str] = {}
    for cap in capabilities:
        cap_id = _attr(cap, "id")
        binding = bindings.get(cap_id) or {}
        conn = database_steps.get(cap_id)
        choice = step_kind.select(
            capability_kind=_attr(cap, "kind") or "agent",
            step_type=(planned.get(cap_id) or {}).get("type"),
            database=conn, unlinked_system=unlinked.get(cap_id),
            connector=_attr(cap, "connector_id"), agent_reads_database=agent_database_steps.get(cap_id))
        inputs = [Port(name=r, type=(records.get(r) or {}).get("schema") or {})
                  for r in binding.get("consumes") or [] if r]
        produces = binding.get("produces")
        outputs = [Port(name=produces, type=(records.get(produces) or {}).get("schema") or {})] if produces else []
        if produces:
            produced_by[produces] = cap_id
        node = Node(id=cap_id, kind=choice.kind, label=_attr(cap, "name") or cap_id,
                    purpose=_attr(cap, "purpose") or "", inputs=inputs, outputs=outputs,
                    requirement_refs=list(_attr(cap, "requirement_refs") or []),
                    process_refs=[f"stage:{_attr(cap, 'process_stage')}"] if _attr(cap, "process_stage") else [],
                    kind_reason=f"{choice.rule}: {choice.reason}",
                    parallel_group=(planned.get(cap_id) or {}).get("parallel_group"),
                    depends_on=[d for d in (_attr(cap, "depends_on") or []) if d and d != cap_id])
        if conn:
            node.uses = [f"{conn}.query"]
            node.config["connection"] = conn
            node.config["entities"] = list(database_tables.get(cap_id) or [])
            if sql and sql.get(cap_id):
                node.config["sql"] = sql[cap_id]
            text = f"{node.label} {node.purpose}"
            if node.config.get("sql") or (access.get(conn) == "read_write" and _WRITE_WORDS.search(text)):
                node.config["writes"] = True
        nodes.append(node)

    # Planned steps that are not capabilities: approvals and conditions.
    known = {n.id for n in nodes}
    for step_id, step in planned.items():
        if step_id in known or not step_id:
            continue
        choice = step_kind.select(capability_kind="agent", step_type=step.get("type"))
        nodes.append(Node(id=step_id, kind=choice.kind, label=step.get("description") or step_id,
                          purpose=step.get("description") or "", kind_reason=f"{choice.rule}: {choice.reason}",
                          parallel_group=step.get("parallel_group"),
                          config={k: v for k, v in {
                              **{k: v for k, v in (step.get("config") or {}).items()
                                 if k in ("true_step", "false_step")},
                              **(step.get("binding") or {})}.items() if v}))

    # Data edges from the contract.
    run_inputs: dict[str, Port] = {}
    consumed: set[str] = set()
    for node in nodes:
        for port in node.inputs:
            consumed.add(port.name)
            rec = records.get(port.name) or {}
            origin = rec.get("origin")
            if origin == RUN_INPUT:
                run_inputs.setdefault(port.name, Port(name=port.name, type=rec.get("schema") or {}))
                edges.append(Edge(source=f"input.{port.name}", target=f"{node.id}.{port.name}"))
            elif origin:
                edges.append(Edge(source=f"{origin}.{port.name}", target=f"{node.id}.{port.name}"))
    outputs = []
    for rec_name, cap_id in produced_by.items():
        if rec_name not in consumed:
            outputs.append(Port(name=rec_name, type=(records.get(rec_name) or {}).get("schema") or {}))
            edges.append(Edge(source=f"{cap_id}.{rec_name}", target=f"output.{rec_name}"))

    # Ordering edges from the planned graph, else from depends_on.
    if planned:
        for step_id, step in planned.items():
            for nxt in step.get("next_steps") or []:
                edges.append(Edge(source=step_id, target=nxt, order_only=True))
            # A condition's branches: in "binding" from the blueprint, in "config"
            # from the planned topology.
            binding = step.get("binding") or {}
            config = step.get("config") or {}
            for outcome in ("true_step", "false_step"):
                target = binding.get(outcome) or config.get(outcome)
                if target:
                    edges.append(Edge(source=step_id, target=target, order_only=True,
                                      when=outcome.split("_")[0]))
    else:
        for cap in capabilities:
            for dep in _attr(cap, "depends_on") or []:
                edges.append(Edge(source=dep, target=_attr(cap, "id"), order_only=True))

    systems: dict[str, SystemUse] = {}
    for node in nodes:
        conn = node.config.get("connection")
        if not conn:
            continue
        use = systems.setdefault(conn, SystemUse(business_system=business.get(conn, ""), connection=conn))
        use.entities = sorted(set(use.entities) | set(node.config.get("entities") or []))
        if node.config.get("writes"):
            use.access_needed = "read_write"
            node.uses = [f"{conn}.execute"]
            node.effects = write_effects(node, conn, node.config.get("sql") or "")
    for conn, need in access.items():
        if need == "read_write" and conn in systems:
            systems[conn].access_needed = "read_write"

    entry = (topology or {}).get("entry_step")
    if not entry and nodes:
        targets = {e.target for e in edges if e.order_only}
        entry = next((n.id for n in nodes if n.id not in targets), nodes[0].id)
    return WorkflowIR(name=_snake(name), description=description or "", inputs=list(run_inputs.values()),
                      outputs=outputs, nodes=nodes, edges=edges, systems=list(systems.values()), entry=entry)


def _first_example(md: dict) -> dict:
    from app.layers.workflow.scenario_blueprint_layer import SCENARIO_BLUEPRINT_KEY

    for scenario in md.get(SCENARIO_BLUEPRINT_KEY) or []:
        value = scenario.get("input") if isinstance(scenario, dict) else None
        if isinstance(value, dict) and value:
            return value
    return {}


_ACTIONS = {"insert": "insert", "update": "update", "delete": "delete", "merge": "upsert"}


def sql_writes(sql: str, engine: str = "") -> list[tuple[str, str]]:
    """``[(table, action)]`` the statements of ``sql`` write ([] for a read or
    an unreadable statement)."""
    from app.gateway.adapters import sql_guard

    if not str(sql or "").strip():
        return []
    try:
        parts = sql_guard.split(sql, engine) or [sql]
    except Exception:  # noqa: BLE001 — read it as one statement
        parts = [sql]
    out = []
    for part in parts:
        for w in sql_guard.inspect_one(part, engine).writes or []:
            if w.get("table"):
                out.append((w["table"], _ACTIONS.get(w.get("action"), "update")))
    return list(dict.fromkeys(out))


def _named_tables(node: Node, tables: list[str]) -> list[str]:
    """The tables a step names in its id, label or purpose (``write_customer_receipts``
    → ``customer_receipts``): before its SQL exists, the best guess of what it writes."""
    ident = node.id.lower()
    text = f"{node.label} {node.purpose}".lower()
    spaced = re.sub(r"[_\W]+", " ", f"{ident} {text}")
    return [t for t in tables
            if t.lower() in ident or t.lower() in text or f" {t.lower().replace('_', ' ')} " in f" {spaced} "]


def write_effects(node: Node, conn: str, sql: str = "") -> list[EffectDecl]:
    """What a writing database step writes: the tables of its SQL when written;
    before that, the tables it names out of those planned for it (marked
    ``inferred``), or all of them when it names none."""
    written = sql_writes(sql)
    if written:
        return [EffectDecl(connection=conn, entity=t, action=a) for t, a in written]
    tables = list(node.config.get("entities") or [])
    named = _named_tables(node, tables)
    return [EffectDecl(connection=conn, entity=t, inferred=True) for t in (named or tables)]


def _with_build(ir: WorkflowIR, md: dict) -> WorkflowIR:
    """What the build made for each node, for the checks that need it: the saved
    query's idempotency, probe and row limit (E2, C6), a decision table (C8), an
    API action's effect (E3), a v3 activity's grant (C11)."""
    bound = md.get("database_query_bindings") or {}
    expressions = md.get("expression_steps") or {}
    api_steps = md.get("api_steps") or {}
    for node in ir.nodes:
        name = bound.get(node.id)
        if name:
            try:
                from app.db_connections import queries
                from app.gateway import operations

                q = queries.get(name) or {}
                op = operations.resolve(name)
            except Exception:  # noqa: BLE001 — checked without the saved query's facts
                q, op = {}, None
            node.config["tool_name"] = name
            if q.get("max_rows"):
                node.config["max_rows"] = q["max_rows"]
            if q.get("returns"):
                node.config["returns"] = q["returns"]
            if op is not None and op.effect in ("write", "external"):
                node.config["writes"] = True
                node.config["idempotency"] = op.idempotency
                node.config["probe"] = op.probe or ""
                if op.compensation:
                    node.config["compensation"] = op.compensation
                conn = node.config.get("connection") or op.connection
                sql = q.get("sql") or ""
                if sql or not node.effects:
                    node.effects = write_effects(node, conn, sql) or [
                        EffectDecl(connection=conn, entity="*", inferred=True)]
        entry = expressions.get(node.id)
        if isinstance(entry, dict) and entry.get("kind") in ("decision", "transform"):
            node.kind = entry["kind"]
            if entry["kind"] == "decision":
                node.config["decision_table"] = entry.get("definition") or {}
        api = api_steps.get(node.id)
        if isinstance(api, dict) and api.get("kind") == "action":
            ref = (api.get("config") or {}).get("operation") or ""
            try:
                from app.gateway import operations

                op = operations.resolve(ref) if ref else None
            except Exception:  # noqa: BLE001
                op = None
            action = "send" if op is not None and op.effect == "external" else "put"
            node.effects = [EffectDecl(connection=api.get("connection") or ref.partition(".")[0],
                                       entity=ref.partition(".")[2] or ref, action=action, operation=ref)]
            if op is not None:
                node.config["idempotency"] = op.idempotency
                node.config["probe"] = op.probe or ""
    return ir


def from_context(ctx, *, built: bool = False) -> WorkflowIR:
    """The IR of the workflow being planned in ``ctx``; ``built``: with what the
    build made for each node (saved queries, tables, API actions)."""
    from app.build_prereqs.apply import (AGENT_DATABASE_STEPS_KEY, DATABASE_STEPS_KEY,
                                         DATABASE_TABLES_KEY)
    from app.build_prereqs.models import METADATA_KEY
    from app.layers.workflow.topology_layer import PLANNED_TOPOLOGY_KEY

    spec = ctx.workflow_spec
    md = ctx.metadata
    ir = from_plan(name=spec.workflow_name or spec.goal_summary or "workflow",
                   description=spec.description or spec.goal_summary or "",
                   capabilities=list(spec.capabilities), data_contract=spec.data_contract,
                   topology=md.get(PLANNED_TOPOLOGY_KEY), database_steps=md.get(DATABASE_STEPS_KEY),
                   database_tables=md.get(DATABASE_TABLES_KEY),
                   agent_database_steps=md.get(AGENT_DATABASE_STEPS_KEY),
                   prerequisites=(md.get(METADATA_KEY) or {}).get("items"))
    example = _first_example(md)
    ir.examples = {p.name: example[p.name] for p in ir.inputs if p.name in example}
    from app.plan_review.layer import APPROVALS_KEY

    ir.approvals = dict(md.get(APPROVALS_KEY) or {})
    return _with_build(ir, md) if built else ir
