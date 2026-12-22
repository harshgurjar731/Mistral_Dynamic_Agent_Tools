"""
The plan as the user reviews it, before anything is built.

Assembled without a model call from what planning decided: the planned graph
(``PlanTopologyLayer``), with the human review the oversight would add placed
on a copy of it; who does each step; the records passed between steps (the
data contract); which requirement each step carries out; what the build needs
from the user; and what will be created. A change round also carries what
changed since the plan the user last saw.
"""

from __future__ import annotations

import copy
from typing import Any, Optional

#: How a step is carried out, for the graph's colour and the step's label.
PERFORMERS = ("agent", "code", "database", "integration", "human", "condition", "transform")


def _performer(step: dict, cap: Any, database_steps: dict) -> str:
    kind = step.get("type")
    if kind == "human_review":
        return "human"
    if kind in ("condition", "transform"):
        return kind
    if kind == "connector":
        return "integration"
    if kind == "tool":
        return "database" if step["id"] in database_steps else "code"
    return "agent"


def _origin(step: dict, cap: Any, inventory: dict) -> dict:
    """New, or reused — and what is reused."""
    if cap is not None and getattr(cap, "reuse_agent_id", None):
        agents = {a.get("agent_id") or a.get("id"): a for a in inventory.get("all_agents") or []
                  if isinstance(a, dict)}
        name = (agents.get(cap.reuse_agent_id) or {}).get("name") or cap.reuse_agent_id
        return {"status": "reuse", "reuses": name}
    tool = (step.get("hint") or {}).get("tool_name")
    if tool and tool in {a.get("name") for a in inventory.get("activities") or []}:
        return {"status": "reuse", "reuses": tool}
    if step.get("type") in ("agent", "tool"):
        return {"status": "new"}
    return {"status": "none"}


def _edges(steps: list[dict]) -> list[dict]:
    edges = []
    for step in steps:
        config = step.get("config") or {}
        branches = {config.get("true_step"): "yes", config.get("false_step"): "no"}
        for target in step.get("next_steps") or []:
            edges.append({"from": step["id"], "to": target,
                          **({"label": branches[target]} if target in branches else {})})
        for target, label in branches.items():
            if target and target not in (step.get("next_steps") or []):
                edges.append({"from": step["id"], "to": target, "label": label})
    return edges


def _records(spec: Any) -> list[dict]:
    contract = spec.data_contract if isinstance(spec.data_contract, dict) else {}
    bindings = contract.get("bindings") or {}
    out = []
    for name, record in (contract.get("records") or {}).items():
        schema = record.get("schema") if isinstance(record.get("schema"), dict) else {}
        fields = [{"name": f, "type": (d or {}).get("type"), "description": (d or {}).get("description")}
                  for f, d in (schema.get("properties") or {}).items()]
        out.append({
            "name": name,
            "description": record.get("description") or "",
            "origin": record.get("origin") or "",
            "fields": fields,
            "produced_by": [cid for cid, b in bindings.items() if b.get("produces") == name],
            "read_by": [cid for cid, b in bindings.items() if name in (b.get("consumes") or [])],
        })
    return out


def _requirements(spec: Any) -> dict:
    from app.requirements import ledger

    items = ledger.items(spec)
    if not items:
        return {"items": [], "total": 0, "covered": 0, "uncovered": []}
    cov = ledger.coverage(spec)
    rows = []
    for item in items:
        rows.append({k: item.get(k) for k in ("id", "type", "text", "quote", "source", "status",
                                               "reason", "superseded_by") if item.get(k)}
                    | {"steps": cov["by_requirement"].get(item["id"], [])})
    return {"items": rows, "total": cov["total"], "covered": cov["covered"],
            "out_of_scope": cov["out_of_scope"], "uncovered": [u["id"] for u in cov["uncovered"]]}


def _needs(ctx: Any) -> list[dict]:
    from app.build_prereqs.models import METADATA_KEY

    record = ctx.metadata.get(METADATA_KEY) or {}
    keep = ("key", "category", "label", "service", "status", "used_by", "connector_name",
            "connection_name", "secret_name")
    return [{k: i.get(k) for k in keep if i.get(k)} for i in record.get("items") or []
            if i.get("status") != "not_needed"]


def _build_summary(spec: Any, steps: list[dict]) -> dict:
    caps = [c for c in spec.capabilities if not c.expanded_from]
    return {
        "activities_to_build": sum(1 for s in steps if s["performer"] in ("code", "database")
                                   and s["origin"]["status"] == "new"),
        "agents_to_create": sum(1 for c in spec.capabilities
                                if c.kind == "agent" and not c.reuse_agent_id),
        "agents_reused": sum(1 for c in caps if c.kind == "agent" and c.reuse_agent_id),
        "sub_agents": sum(1 for c in spec.capabilities if c.expanded_from),
        "integrations": sum(1 for s in steps if s["performer"] == "integration"),
        "approvals": sum(1 for s in steps if s["performer"] == "human"),
    }


def _signature(step: dict) -> tuple:
    return (step.get("type"), step.get("performer"), tuple(step.get("next_steps") or []),
            step.get("parallel_group"), step.get("purpose"), tuple(step.get("requirements") or []),
            tuple(step.get("reads") or []), step.get("writes"))


def diff(previous: Optional[dict], current: dict) -> dict:
    """What changed since the plan the user last saw: step ids added, modified, removed."""
    if not previous:
        return {}
    old = {s["id"]: s for s in previous.get("steps") or []}
    new = {s["id"]: s for s in current.get("steps") or []}
    old_records = {r["name"]: r for r in previous.get("records") or []}
    new_records = {r["name"]: r for r in current.get("records") or []}
    return {
        "added": [i for i in new if i not in old],
        "removed": [i for i in old if i not in new],
        "modified": [i for i in new if i in old and _signature(new[i]) != _signature(old[i])],
        "records_added": [n for n in new_records if n not in old_records],
        "records_removed": [n for n in old_records if n not in new_records],
        "records_modified": [n for n in new_records if n in old_records
                             and new_records[n]["fields"] != old_records[n]["fields"]],
    }


def build(ctx: Any, *, round_no: int = 1, previous: Optional[dict] = None) -> Optional[dict]:
    """The blueprint of the planned workflow, or None when nothing was planned."""
    from app.build_prereqs.apply import DATABASE_STEPS_KEY
    from app.layers.workflow.oversight_layer import OversightPlacementLayer
    from app.layers.workflow.topology_layer import PLANNED_TOPOLOGY_KEY

    spec = ctx.workflow_spec
    planned = ctx.metadata.get(PLANNED_TOPOLOGY_KEY)
    if spec is None or not planned:
        return None
    # The human review the oversight will add, placed on a copy: the user
    # approves the graph that will actually run.
    graph = copy.deepcopy({k: planned[k] for k in ("entry_step", "steps") if k in planned})
    placed, _ = OversightPlacementLayer().place(ctx, graph)

    caps = {c.id: c for c in spec.capabilities}
    bindings = (spec.data_contract or {}).get("bindings") or {} if isinstance(spec.data_contract, dict) else {}
    database_steps = ctx.metadata.get(DATABASE_STEPS_KEY) or {}
    inventory = spec.inventory or {}
    steps = []
    for step in graph["steps"]:
        cap = caps.get(step["id"])
        binding = bindings.get(step["id"]) or {}
        config = step.get("config") or {}
        steps.append({
            "id": step["id"],
            "name": (cap.name if cap else None) or config.get("title") or step["id"].replace("_", " "),
            "purpose": (cap.purpose if cap else None) or step.get("description") or "",
            "type": step["type"],
            "performer": _performer(step, cap, database_steps),
            "origin": _origin(step, cap, inventory),
            "why": (cap.mode_rationale if cap else "") or "",
            "next_steps": list(step.get("next_steps") or []),
            "parallel_group": step.get("parallel_group"),
            "reads": list(binding.get("consumes") or []),
            "writes": binding.get("produces"),
            "requirements": list(getattr(cap, "requirement_refs", None) or []) if cap else [],
            **({"database": database_steps[step["id"]]} if step["id"] in database_steps else {}),
            **({"reviewer_role": config.get("reviewer_role")} if step["type"] == "human_review" else {}),
            **({"review_of": config.get("review_of")} if config.get("review_of") else {}),
            **({"expression": config.get("expression")} if config.get("expression") else {}),
        })
    blueprint = {
        "workflow_name": spec.workflow_name,
        "description": spec.description or "",
        "entry_step": graph.get("entry_step"),
        "steps": steps,
        "edges": _edges(graph["steps"]),
        "records": _records(spec),
        "requirements": _requirements(spec),
        "needs": _needs(ctx),
        "build_summary": _build_summary(spec, steps),
        "oversight": placed,
        "reasoning": planned.get("reasoning") or "",
        "round": round_no,
    }
    diagnostics = ctx.metadata.get("ir_diagnostics")
    if diagnostics:
        blueprint["checks"] = [d for d in diagnostics if d.get("severity") != "info"]
        blueprint["blockers"] = [d["message"] for d in diagnostics if d.get("severity") in ("blocker", "error")]
        blueprint["typed_fields"] = [d["message"] for d in diagnostics
                                     if d.get("code") == "C2" and d.get("severity") == "info"]
    scenarios = ctx.metadata.get("scenario_blueprint")
    if scenarios:
        blueprint["scenarios"] = [{k: v for k, v in s.items() if k != "unknown_records"}
                                  for s in scenarios]
    blueprint["diff"] = diff(previous, blueprint)
    return blueprint
