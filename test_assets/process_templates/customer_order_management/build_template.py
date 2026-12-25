"""
Build the process template (a JSON Schema) for L1 process knowledge documents
such as Customer & Order Management, and convert a source document to it.

    python build_template.py                 # writes the template
    python build_template.py source.json     # also converts source.json

Upload the template on Settings → Process templates, then the converted
document on the Processes page. The schema is inlined (no $ref) because the
app's "blank" download does not resolve references.

The template keeps the source format except where the app needs something else:
* process.level is "process" or "subprocess" (the L1/L2/L3 levels stay in `hierarchy`);
* every stage has an actor_type and actor;
* controls apply to stages; activity ids go in `applies_to_activities`;
* a decision outcome that ends the process names an `end_state`, not a `next_stage`;
* triggers and data-entity fields are one line of text each, as the planner prints them.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
TEMPLATE = HERE / "customer_order_management_process_template_v1_1.schema.json"
DOCUMENT = HERE.parents[1] / "process_documents" / "customer_order_management_v1_1.json"

# ── Building blocks ─────────────────────────────────────────────────────────


def S(description: str = "", **extra) -> dict:
    return {"type": "string", "minLength": 1, **({"description": description} if description else {}), **extra}


def E(*values, description: str = "") -> dict:
    kind = ["string", "null"] if None in values else "string"
    return {"type": kind, "enum": list(values), **({"description": description} if description else {})}


def ID(description: str = "lower_snake_case identifier") -> dict:
    return {"type": "string", "pattern": "^[a-z0-9][a-z0-9_.-]*$", "description": description}


def BOOL(description: str = "") -> dict:
    return {"type": "boolean", **({"description": description} if description else {})}


def L(item: dict, minimum: int = 0, description: str = "") -> dict:
    return {"type": "array", "items": item, **({"minItems": minimum} if minimum else {}),
            **({"description": description} if description else {})}


def IDS(what: str, minimum: int = 0) -> dict:
    return L(ID(what), minimum, what)


def O(required: str, properties: dict, description: str = "") -> dict:
    return {"type": "object", "required": required.split(), "properties": properties,
            **({"description": description} if description else {})}


STAGES = "Stage ids from `stages`"
PLACES = "Stage or activity ids"
RATING = ("low", "medium", "high")
ACTOR_TYPE = ("agent", "human", "system")
OVERSIGHT = ("human_in_the_loop", "human_on_the_loop", "automated")
AUTOMATION = ("manual", "workflow_enabled", "partially_automated", "fully_system_automated")
MANUAL = ("data_entry", "review", "approval", "exception_handling", "communication",
          "decision_making", "none")

# ── Stages ──────────────────────────────────────────────────────────────────

ACTIVITY = O("id name sequence description actor automation_type", {
    "id": ID("Activity id, e.g. a_1_2_1_1_receive_order"),
    "name": S("Task name"),
    "sequence": {"type": "integer", "minimum": 1},
    "description": S("What is done, in one or two sentences"),
    "actor": ID("Actor id from `actors`"),
    "system_operations": IDS("Operation ids from `systems[].operations`"),
    "business_rules": IDS("Rule ids from `business_rules`"),
    "automation_type": E(*AUTOMATION),
    "manual_activity_type": E(*MANUAL),
    "evidence": S("Source document, section or row"),
})

OUTCOME = O("label condition", {
    "label": S("Outcome name"),
    "condition": S("When this outcome applies, with any threshold"),
    "next_stage": ID("Stage id the work goes to. Leave out when the outcome ends the process"),
    "end_state": ID("End state id from `end_states`. Only when the outcome ends the process"),
})

AGENT_DESIGN = O("applicable", {
    "applicable": BOOL("Whether an agent performs this stage in the target state"),
    "goal": S("What the agent must achieve"),
    "instructions": L(S("One instruction, in order")),
    "tools": IDS("Operation ids from `systems[].operations`"),
    "knowledge_sources": L(S("Policy, rule or register the agent relies on")),
    "guardrails": L(S("Something the agent must never do")),
    "confidence_threshold": S("Threshold, and what happens below it"),
    "escalate_to": ID("Actor id from `actors`"),
    "escalation_triggers": L(S("When the agent hands over to a person")),
    "output_schema": S("Name of the data entity it produces"),
})

STAGE = O("id name purpose sequence depends_on actor_type actor inputs outputs activities controls", {
    "id": ID("Stage id, e.g. stage_1_2_2_validate_order"),
    "name": S("Stage name", minLength=2),
    "level": S("Level in the hierarchy, e.g. L3"),
    "purpose": S("What the stage achieves", minLength=5),
    "sequence": {"type": "integer", "minimum": 1},
    "depends_on": IDS("Stage ids that must finish first"),
    "actor_type": E(*ACTOR_TYPE, description="Who performs the stage in the workflow being built"),
    "actor": ID("Actor id from `actors`"),
    "is_oversight_point": BOOL("A person reviews here before the work continues"),
    "current_state": O("actor_type actor automation_type", {
        "actor_type": E(*ACTOR_TYPE),
        "actor": ID("Actor id from `actors`"),
        "automation_type": E(*AUTOMATION),
        "manual_activity_type": E(*MANUAL),
        "manual_activity_description": S("How the work is done today"),
        "effort": S("Time or FTE, or 'Not stated in source'"),
    }, "How the stage runs today"),
    "target_state": O("actor_type actor oversight_mode", {
        "actor_type": E(*ACTOR_TYPE),
        "actor": ID("Actor id from `actors`"),
        "oversight_mode": E(*OVERSIGHT),
        "opportunity": ID("Opportunity id from `transformation_opportunities`"),
    }, "How the stage should run"),
    "systems": IDS("System ids from `systems`"),
    "inputs": L(S("Data entity name from `data_entities`")),
    "outputs": L(S("Data entity name from `data_entities`")),
    "activities": L(ACTIVITY, 1, "The tasks of the stage, in order"),
    "decision": O("question outcomes", {
        "question": S("The decision made at the end of the stage"),
        "decided_by": E("human", "rule", "agent"),
        "outcomes": L(OUTCOME, 2),
    }),
    "controls": IDS("Control ids from `controls`"),
    "exceptions": IDS("Exception ids from `exceptions`"),
    "kpis": IDS("KPI ids from `kpis`"),
    "sla": S("Time limit, or 'Not stated in source'"),
    "agent_design": AGENT_DESIGN,
    "notes": S("RACI, framework mapping and other remarks"),
})

# ── The document ────────────────────────────────────────────────────────────

SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "L1 process knowledge template",
    "description": "One L1 business process: who runs it, on which systems, its stages with their tasks "
                   "and decisions, the rules, controls, exceptions and risks that govern it, and where "
                   "it can be improved.",
    **O("template_version process hierarchy classification objective scope triggers end_states actors "
        "systems business_rules stages controls exceptions risks regulations data_entities kpis", {
        "template_version": S("Template version, e.g. 1.0"),
        "process": O("id name level version owner", {
            "id": ID("Process id"),
            "name": S("Display name", minLength=3),
            "level": E("process", "subprocess", description="Must match where the document is filed"),
            "parent_process": ID("Parent process id"),
            "version": S("Version of this document"),
            "status": E("draft", "reviewed", "approved"),
            "owner": O("business_owner", {
                "business_owner": S("Accountable role"), "department": S("Department")}),
            "last_reviewed": S("Date, YYYY-MM-DD", pattern=r"^\d{4}-\d{2}-\d{2}$"),
        }),
        "hierarchy": O("l0 l1", {
            "l0": S("End-to-end process, e.g. Order to Cash (O2C)"),
            "l1": S("This process"),
            "l2": S("Activities, separated by semicolons"),
            "l3": S("Sub-activities, separated by semicolons"),
            "hierarchy_source": E("explicit", "inferred"),
        }),
        "reference_framework": O("framework", {
            "framework": S("e.g. APQC PCF v8.0 (cross-industry)"),
            "reference_id": S("e.g. 3.5.4"),
            "reference_name": S("Name in the framework"),
        }),
        "classification": O("industry domain", {
            "industry": S("Industry label as it appears on the Processes page"),
            "domain": S("Domain label"),
            "subdomain": S("Subdomain label"),
            "process": S("Process label"),
            "subprocess": S("Subprocess labels"),
        }, "Where the process is filed"),
        "objective": S("What the process achieves, in one or two sentences", minLength=10),
        "description": S("How the process works, in one paragraph"),
        "jurisdiction": S("Countries in scope and the legal limits that apply"),
        "scope": O("in_scope out_of_scope", {
            "in_scope": L(S("Something this process covers"), 1),
            "out_of_scope": L(S("Something handled elsewhere, and where")),
        }),
        "triggers": L(S("What starts the process (type; source)"), 1),
        "end_states": L(O("id description type", {
            "id": ID(), "description": S("The state of the work when the process ends here"),
            "type": E("success", "rejected", "escalated", "cancelled")}), 1),
        "actors": L(O("id name type", {
            "id": ID(), "name": S("Display name"),
            "type": E("human", "system", "agent", "external"),
            "role": S("Role title"), "department": S("Department"),
            "responsibilities": L(S("One responsibility")),
            "authority_limits": L(S("What this actor may or may not decide")),
        }), 1),
        "systems": L(O("id name is_system_of_record integration operations", {
            "id": ID(), "name": S("System name"),
            "is_system_of_record": BOOL(),
            "records": L(S("Data entity name from `data_entities`")),
            "integration": S("How it is reached, e.g. api, file, email"),
            "operations": L(O("id description type", {
                "id": ID("Operation id, e.g. create_sales_order"),
                "description": S("What the operation does"),
                "type": E("read", "write", "execute"),
                "inputs": L(S("Input name")), "outputs": L(S("Output name"))})),
        }), 1),
        "segments": L(O("id name", {
            "id": ID(), "name": S("Channel, variant or jurisdiction"),
            "baseline_risk": E(*RATING), "notes": S("How the process differs here")})),
        "document_requirements": L(O("id purpose accepted_documents mandatory", {
            "id": ID(), "purpose": S("Why the document is needed"),
            "accepted_documents": L(S("Document type"), 1), "formats": L(S("e.g. PDF, EDI")),
            "mandatory": BOOL(),
            "max_age_days": {"type": ["number", "null"], "description": "null when not stated"},
            "segments": IDS("Segment ids it applies to; empty for all")})),
        "business_rules": L(O("id description type logic applies_to", {
            "id": ID("Rule id, e.g. br_1_7b_price_tolerance"), "description": S("The rule in words"),
            "type": E("validation", "eligibility", "threshold", "routing", "scheduling", "calculation"),
            "logic": S("The rule as a condition"),
            "parameters": {"type": "object", "description": "Named thresholds, e.g. price_tolerance_pct: 5"},
            "applies_to": IDS(PLACES, 1), "source": S("Where the rule comes from")}), 1),
        "stages": L(STAGE, 1, "The stages of the process, in order"),
        "controls": L(O("id description mandatory applies_to", {
            "id": ID("Control id, e.g. ctl_duplicate_po_check"),
            "description": S("What must hold", minLength=5),
            "type": E("preventive", "detective", "corrective"),
            "enforcement": E("system_enforced", "manual"),
            "mandatory": BOOL("true: a workflow with no step covering it is flagged"),
            "applies_to": IDS(STAGES, 1),
            "applies_to_activities": IDS("Activity ids where it is carried out"),
            "regulation": ID("Regulation id from `regulations`")}), 1),
        "exceptions": L(O("id condition handling applies_to", {
            "id": ID(), "condition": S("What goes wrong", minLength=3),
            "handling": S("What to do about it", minLength=3),
            "route_to": ID("Actor id from `actors`"), "applies_to": IDS(STAGES, 1)}), 1),
        "risks": L(O("id description severity mitigation", {
            "id": ID(), "description": S("What could happen", minLength=5),
            "category": E("compliance", "fraud", "financial", "operational", "ai_model"),
            "severity": E(*RATING, "critical"),
            "mitigation": S("How it is reduced"),
            "controls": IDS("Control ids from `controls`")}), 1),
        "regulations": L(O("id name requirement", {
            "id": ID(), "name": S("Regulation or standard"),
            "requirement": S("What it demands of this process")})),
        "data_entities": L(O("name description fields", {
            "name": ID("Entity name, as used in stage inputs and outputs"),
            "description": S("What the record is"),
            "fields": L(S("name (type, required or optional): meaning or allowed values"), 1),
            "system_of_record": ID("System id from `systems`"),
            "classification": E("public", "internal", "confidential", "restricted")}), 1),
        "retention": O("period", {"period": S("How long records are kept, by type and country"),
                                  "basis": S("Legal basis")}),
        "kpis": L(O("id name description unit target", {
            "id": ID(), "name": S("KPI name"),
            "category": E("cycle_time", "quality", "productivity", "throughput", "cost"),
            "description": S("What is measured"), "unit": S("e.g. %, days"),
            "baseline": S("Current value or benchmark, or 'Not stated in source'"),
            "target": S("Target value, or 'TBD'")}), 1),
        "gap_analysis": L(O("id applies_to gap_type description", {
            "id": ID(), "applies_to": IDS(PLACES, 1),
            "gap_type": S("e.g. excessive_manual_work, rework_loop, data_quality"),
            "description": S("What falls short today"), "impact": S("What it costs"),
            "reference_benchmark": S("What good looks like"), "evidence": S("Source")})),
        "transformation_opportunities": L(O("id applies_to description category", {
            "id": ID(), "applies_to": IDS(PLACES, 1),
            "addresses_gaps": IDS("Gap ids from `gap_analysis`"),
            "business_pain_point": S("The problem it solves"),
            "category": S("e.g. artificial_intelligence, intelligent_document_processing, process_mining"),
            "mode": E("assist", "augment", "automate", None),
            "type": S("e.g. agentic_ai_enabled, copilot_enabled"),
            "description": S("What would change"), "expected_benefits": S("Benefits"),
            "kpis_impacted": IDS("KPI ids from `kpis`"),
            "feasibility": E(*RATING), "priority": E(*RATING),
            "responsible_ai_controls": L(S("e.g. transparency, reliability")),
            "risk_tier": E(*RATING), "oversight_mode": E(*OVERSIGHT),
            "assumptions": L(S("What must be true")),
            "evidence": O("source", {"source": S("Source"), "type": E("explicit", "derived", "inferred"),
                                     "confidence": E(*RATING)})})),
        "subprocesses": L(O("id name stage", {
            "id": ID(), "name": S("Subprocess name"), "level": S("e.g. L3"),
            "stage": ID("Stage id it expands")})),
        "related_processes": L(O("id relationship description", {
            "id": ID(), "relationship": E("upstream", "downstream", "shared_data", "shared_control"),
            "description": S("What passes between them")})),
        "evidence": O("sources", {"sources": L(S("Source document"), 1), "confidence": E(*RATING),
                                  "confidence_explanation": S("Why")}),
        "assumptions": L(S("An assumption made while documenting")),
        "open_questions": L(S("A question still to be answered")),
        "glossary": {"type": "object", "additionalProperties": {"type": "string"}},
    }),
}

# ── Conversion ──────────────────────────────────────────────────────────────


def convert(source: dict) -> dict:
    """``source`` in the shape the template and the app's fixed checks need."""
    doc = json.loads(json.dumps(source))
    stage_ids = {s["id"] for s in doc["stages"]}
    stage_of = {a["id"]: s["id"] for s in doc["stages"] for a in s["activities"]}

    doc["process"]["level"] = "process"
    doc["triggers"] = [f"{t['description']} (id: {t['id']}; type: {t['type']}; source: {t['source']})"
                       for t in doc["triggers"]]

    stages = []
    for stage in doc["stages"]:
        target = stage["target_state"]
        for outcome in stage["decision"]["outcomes"]:
            if outcome["next_stage"] not in stage_ids:
                outcome["end_state"] = outcome.pop("next_stage")
        out = {}
        for key, value in stage.items():
            out[key] = value
            if key == "depends_on":
                out["actor_type"], out["actor"] = target["actor_type"], target["actor"]
                out["is_oversight_point"] = target["oversight_mode"] == "human_in_the_loop"
        stages.append(out)
    doc["stages"] = stages

    for control in doc["controls"]:
        refs = control["applies_to"]
        control["applies_to"] = list(dict.fromkeys(stage_of.get(r, r) for r in refs))
        activities = [r for r in refs if r in stage_of]
        if activities:
            control["applies_to_activities"] = activities

    for entity in doc["data_entities"]:
        entity["fields"] = [
            f"{f['name']} ({f['type']}, {'required' if f['required'] else 'optional'}): {f['description']}"
            for f in entity["fields"]]
    return doc


def write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {path.name} ({path.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    write(TEMPLATE, SCHEMA)
    if len(sys.argv) > 1:
        write(DOCUMENT, convert(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))))
