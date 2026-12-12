"""
Build the process template (a JSON Schema) for "Enterprise ontology instance"
documents — industry-pack slices such as o2c_deliver_outbound_v0_1.json.

    python build_template.py            # writes enterprise_ontology_instance_v1_1.schema.json

Upload the output on Settings → Process templates (it is detected as a schema,
not an example). The schema is fully inlined — no $ref — because the app's
"blank" download (``skeleton_from_schema``) does not resolve references.

Rules of thumb used below:
* required = what every slice must carry to be usable; the rest is described
  but optional, so a thinner slice still matches;
* enums only for vocabularies that are closed by nature (confidence, severity,
  RACI, key role, …); open vocabularies get ``examples`` instead;
* unknown keys are left open — the app reports them as warnings, not errors.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

OUT = Path(__file__).with_name("enterprise_ontology_instance_v1_1.schema.json")

# ── Building blocks ─────────────────────────────────────────────────────────

SLUG_BODY = r"[a-z0-9][a-z0-9_.-]*"
SLUG = {"type": "string", "pattern": f"^{SLUG_BODY}$",
        "description": "lower_snake_case identifier; dots allowed for qualified names (concept.attribute)"}
TS_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$"
TIMESTAMP = {"type": "string", "format": "date-time", "pattern": TS_PATTERN,
             "description": "ISO-8601 timestamp, e.g. 2026-12-11T12:00:00Z"}
CONFIDENCE = {"type": "string", "enum": ["low", "medium", "high"]}
EVIDENCE_IDS = {"type": "array", "minItems": 1, "items": SLUG,
                "description": "Slugs of Evidence entities (package H) that support this record"}
TYPE_NAME = {"type": "string", "pattern": "^[A-Z][A-Za-z]*$", "description": "Metamodel entity type, PascalCase"}


def S(description: str = "", **extra) -> dict:
    out = {"type": "string", "minLength": 1, **extra}
    if description:
        out["description"] = description
    return out


def E(*values: str, description: str = "") -> dict:
    out: dict = {"type": "string", "enum": list(values)}
    if description:
        out["description"] = description
    return out


def INT(minimum: int | None = None, description: str = "") -> dict:
    out: dict = {"type": "integer"}
    if minimum is not None:
        out["minimum"] = minimum
    if description:
        out["description"] = description
    return out


def BOOL(description: str = "") -> dict:
    return {"type": "boolean", **({"description": description} if description else {})}


def STRS(description: str = "", min_items: int = 0) -> dict:
    out: dict = {"type": "array", "items": {"type": "string", "minLength": 1}}
    if min_items:
        out["minItems"] = min_items
    if description:
        out["description"] = description
    return out


def obj(properties: dict, required: tuple = (), description: str = "") -> dict:
    out: dict = {"type": "object", "properties": properties}
    if required:
        out["required"] = list(required)
    if description:
        out["description"] = description
    return out


# ── Record metadata ─────────────────────────────────────────────────────────

ENTITY_META = obj({
    "layer": S("Ontology layer the record belongs to", examples=["industry_pack"]),
    "pack_id": S("Industry pack the record ships in", examples=["manufacturing_o2c_pack_0.1"]),
    "industry": SLUG,
    "lifecycle_status": S("Governance state", examples=["draft", "in_review", "approved", "retired"]),
    "version_id": S(examples=["v1"]),
    "version": S("Semantic version of the record", examples=["0.1.0"]),
    "change_type": S(examples=["created", "updated", "deprecated"]),
    "change_reason": S(),
    "recorded_from": TIMESTAMP,
    "confidence": CONFIDENCE,
    "evidence": EVIDENCE_IDS,
    "created_at": TIMESTAMP,
    "created_by": S(),
    "updated_at": TIMESTAMP,
    "updated_by": S(),
    "tags": STRS("Free-form curation tags, e.g. merged_from_duplicate_rows"),
    "view": E("documented", "reference",
              description="Process view: as documented by the client, or from the reference framework"),
}, required=("layer", "lifecycle_status", "version_id", "version", "change_type",
             "recorded_from", "confidence", "created_at", "created_by"),
    description="Layer, lifecycle, version and provenance of one entity")

RELATIONSHIP_META = obj({
    "layer": S(examples=["industry_pack"]),
    "lifecycle_status": S(examples=["draft", "in_review", "approved", "retired"]),
    "confidence": CONFIDENCE,
    "assertion": E("confirmed", "proposed",
                   description="proposed = uses a relationship type not yet in the metamodel, or is unverified"),
    "version_id": S(examples=["v1"]),
    "change_type": S(examples=["created", "updated", "deprecated"]),
    "recorded_from": TIMESTAMP,
    "evidence": EVIDENCE_IDS,
}, required=("layer", "lifecycle_status", "confidence", "assertion", "version_id",
             "change_type", "recorded_from"))


def uri_for(entity_type: str | None) -> dict:
    if entity_type is None:
        return {"type": "string", "pattern": f"^onto:[a-zA-Z]+/{SLUG_BODY}$",
                "description": "onto:<entityType>/<slug>"}
    prefix = entity_type[0].lower() + entity_type[1:]
    return {"type": "string", "pattern": f"^onto:{prefix}/{SLUG_BODY}$",
            "description": f"onto:{prefix}/<slug> — the slug repeated"}


def entity(entity_type: str | None, attributes: dict | None = None, required_attrs: tuple = (),
           *, meta: dict | None = None, description: str = "") -> dict:
    """One entity: the shared envelope plus this type's attributes."""
    attr_schema: dict = {"type": "object"}
    if attributes:
        attr_schema["properties"] = attributes
    if required_attrs:
        attr_schema["required"] = list(required_attrs)
    if entity_type:
        type_schema: dict = {"type": "string", "const": entity_type}
    else:
        type_schema = TYPE_NAME
    item = obj({
        "entity_type": type_schema,
        "slug": SLUG,
        "uri": uri_for(entity_type),
        "name": S("Display name"),
        "alt_names": STRS("Synonyms and source spellings"),
        "description": S(),
        "attributes": attr_schema,
        "meta": meta or ENTITY_META,
    }, required=("entity_type", "slug", "uri", "name", "description", "attributes", "meta"))
    return {"type": "array", "items": item,
            **({"description": description} if description else {})}


def reserved(expected_type: str) -> dict:
    """A bucket the metamodel defines but this kind of slice may leave empty."""
    return entity(None, description=f"Entities of type {expected_type}. Attributes are not "
                                    f"constrained yet: no slice has populated this bucket.")


PROCESS_META = copy.deepcopy(ENTITY_META)
PROCESS_META["required"] = PROCESS_META["required"] + ["view"]

# ── Packages A–H ────────────────────────────────────────────────────────────

PACKAGES: dict[str, tuple[str, dict]] = {
    "A_strategy_value_capability": ("Strategy, value and capability", {
        "industries": entity("Industry", {"industry_code": S("Classification code", examples=["ISIC C28"])}),
        "reference_frameworks": entity("ReferenceFramework", {
            "publisher": S(examples=["ASCM"]),
            "framework_version": S(examples=["12.0"]),
            "industries": {"type": "array", "items": SLUG},
            "level_scheme": S("How framework levels map to process levels L0–L5"),
            "licence_terms": S(),
        }, ("publisher", "framework_version")),
        "business_domains": entity("BusinessDomain", {
            "domain_level": S(examples=["domain", "subdomain"])}, ("domain_level",)),
        "strategic_objectives": reserved("StrategicObjective"),
        "value_chains": entity("ValueChain", {"value_proposition": S()}),
        "value_chain_stages": entity("ValueChainStage", {"sequence": INT(1)}, ("sequence",)),
        "business_capabilities": entity("BusinessCapability", {
            "capability_level": INT(1),
            "capability_type": S(examples=["core", "supporting", "management"]),
        }, ("capability_level", "capability_type")),
        "kpis": entity("KPI", {
            "kpi_scope": E("business", "technical"),
            "kpi_category": S(examples=["time", "quality", "customer", "volume", "cost"]),
            "formula": S("Calculation, or 'to be defined'"),
            "unit": S(examples=["%", "Days", "Currency", "Numbers"]),
            "direction": E("higher_is_better", "lower_is_better"),
            "frequency": S(examples=["daily", "weekly", "monthly"]),
            "baseline_value": {"type": ["string", "number"]},
            "baseline_period": S(),
        }, ("kpi_scope", "kpi_category", "formula", "unit", "direction")),
        "kpi_observations": reserved("KPIObservation"),
    }),
    "B_business_semantics": ("Business semantics", {
        "business_concepts": entity("BusinessConcept", {
            "concept_kind": E("transaction", "document", "party", "location", "assessment",
                              "event", "agreement", "product", "other"),
            "owning_domain": {**SLUG, "description": "BusinessDomain slug"},
            "definition_source": S("Where the definition comes from"),
            "is_master_data": BOOL(),
        }, ("concept_kind", "owning_domain", "definition_source")),
        "concept_attributes": entity("ConceptAttribute", {
            "concept": {**SLUG, "description": "BusinessConcept slug the attribute belongs to"},
            "data_type": S("Logical type", examples=["string", "date", "decimal", "currency_amount",
                                                     "code", "percentage", "boolean"]),
            "technical_data_type": S("Physical type in the source", examples=["VARCHAR2(30)", "NUMBER", "DATE"]),
            "key_role": E("none", "primary_key", "foreign_key", "primary_and_foreign_key"),
            "is_identifier": BOOL(),
            "derivation": S("How a derived value is computed"),
            "classification": E("public", "internal", "confidential", "financial", "pii", "special_category"),
            "value_set": {**SLUG, "description": "ReferenceValueSet slug, for coded attributes"},
        }, ("concept", "data_type", "technical_data_type", "key_role")),
        "reference_value_sets": entity("ReferenceValueSet", {"is_extensible": BOOL()}),
        "reference_values": entity("ReferenceValue", {
            "code": S(), "label": S(), "sequence": INT(1)}, ("code", "label")),
    }),
    "C_process": ("Process", {
        "processes": entity("Process", {
            "process_level": INT(0, "0 value chain, 1 function, 2 process, 3 sub-process, 4 activity"),
            "level_label": S(examples=["Value chain", "Function", "Process", "Sub-process", "Activity"]),
            "reference_code": S("Reference-framework code, e.g. a SCOR element", examples=["sD1", "SCOR sD1.1"]),
            "objective": S(),
            "process_type": S(examples=["core", "support", "management"]),
            "is_approval_point": BOOL(),
            "automation_level": E("manual", "semi_automated", "automated"),
        }, ("process_level", "level_label"), meta=PROCESS_META),
        "execution_profiles": reserved("ExecutionProfile"),
        "process_variants": reserved("ProcessVariant"),
        "process_flows": reserved("ProcessFlow"),
        "decisions": entity("Decision", {
            "question": S(), "decision_type": S(examples=["rule_based", "judgement"]),
        }, ("question", "decision_type")),
        "decision_outcomes": entity("DecisionOutcome", {
            "label": S(), "condition": S(), "sequence": INT(1), "is_default": BOOL(),
        }, ("label",)),
        "triggers": entity("Trigger", {
            "trigger_type": S(examples=["system_event", "upstream_step", "schedule"]),
            "source": S(), "schedule": S(examples=["monthly"]),
        }, ("trigger_type",)),
        "exceptions": entity("Exception", {
            "condition": S(), "handling": S(), "frequency": S(examples=["occasional", "frequent"]),
        }, ("condition", "handling")),
    }),
    "D_governance_risk_compliance": ("Governance, risk and compliance", {
        "regulations": entity("Regulation", {"jurisdiction": STRS()}),
        "regulatory_requirements": entity("RegulatoryRequirement", {
            "requirement_text": S()}, ("requirement_text",)),
        "policies": reserved("Policy"),
        "controls": entity("Control", {
            "control_scope": E("business", "technical"),
            "control_type": E("preventive", "detective", "corrective"),
            "control_nature": S(examples=["manual", "it_dependent_manual", "automated"]),
            "frequency": S(examples=["per_transaction", "daily", "monthly"]),
        }, ("control_scope", "control_type")),
        "risks": entity("Risk", {
            "risk_category": S(examples=["operational", "compliance", "financial"]),
            "severity": E("low", "medium", "high"),
        }, ("risk_category", "severity")),
        "business_rules": entity("BusinessRule", {
            "rule_type": S(examples=["constraint", "validation", "derivation", "eligibility"]),
            "expression": S("The rule, stated precisely"),
            "enforcement": S(examples=["system_enforced", "manual"]),
        }, ("rule_type", "expression")),
    }),
    "E_organisation_operating_model": ("Organisation and operating model", {
        "operating_models": reserved("OperatingModel"),
        "capability_deliveries": reserved("CapabilityDelivery"),
        "governance_bodies": reserved("GovernanceBody"),
        "legal_entities": reserved("LegalEntity"),
        "organisation_units": reserved("OrganisationUnit"),
        "cost_profit_centres": reserved("CostProfitCentre"),
        "locations": reserved("Location"),
        "roles": entity("Role", {
            "role_category": S(examples=["operational", "managerial"]),
            "responsibilities": STRS(),
        }, ("role_category",)),
        "positions": reserved("Position"),
        "persons": reserved("Person"),
        "personas": reserved("Persona"),
        "external_parties": entity("ExternalParty", {
            "party_type": S(examples=["service_provider", "customer_org", "supplier"]),
            "relationship_status": S(examples=["active", "inactive"]),
        }, ("party_type",)),
    }),
    "F_systems_integration": ("Systems and integration", {
        "enterprise_systems": entity("EnterpriseSystem", {
            "system_class": S(examples=["enterprise_application"]),
            "system_category": S(examples=["erp", "custom", "data_platform"]),
            "vendor": S(), "product_name": S(),
            "ownership_status": S(examples=["owned", "saas", "partner"]),
            "lifecycle_stage": S(examples=["plan", "build", "operate", "retire"]),
        }, ("system_class", "system_category")),
        "system_operations": reserved("SystemOperation"),
        "interfaces": reserved("Interface"),
        "external_services": reserved("ExternalService"),
        "digital_agents": reserved("DigitalAgent"),
    }),
    "G_data_content": ("Data and content", {
        "subject_areas": entity("SubjectArea", {
            "domain": {**SLUG, "description": "BusinessDomain slug"}}, ("domain",)),
        "data_stores": entity("DataStore", {
            "store_type": S(examples=["relational_db"]),
            "modality": S(examples=["structured", "unstructured"]),
        }, ("store_type",)),
        "datasets": entity("Dataset", {
            "dataset_kind": S(examples=["table", "view", "file"]),
            "physical_name": S(),
        }, ("dataset_kind", "physical_name")),
        "data_elements": entity("DataElement", {
            "physical_name": S(), "physical_data_type": S(),
        }, ("physical_name",)),
        "document_types": entity("DocumentType", {
            "content_role": S(examples=["form", "correspondence"]),
            "medium": S(examples=["digital_structured", "paper"]),
            "is_standardised": BOOL(),
        }),
        "documents": reserved("Document"),
        "document_sections": reserved("DocumentSection"),
        "data_quality_assessments": reserved("DataQualityAssessment"),
    }),
    "H_provenance_validation_versions": ("Provenance, validation and versions", {
        "source_artifacts": entity("SourceArtifact", {
            "artifact_type": S(examples=["document", "system_catalogue", "external_standard", "workshop"]),
            "origin": S(examples=["client_data", "system_metadata", "industry_standard", "expert_judgement"]),
            "reference": S(), "source_version": S(), "captured_at": TIMESTAMP,
        }, ("artifact_type", "origin")),
        "extraction_runs": entity("ExtractionRun", {
            "accelerator": S(), "method": S(examples=["auto_ontology_generation", "manual_entry"]),
            "started_at": TIMESTAMP, "finished_at": TIMESTAMP, "items_created": INT(0),
        }, ("method",)),
        "evidence": entity("Evidence", {
            "subjects": {"type": "array", "minItems": 1,
                         "description": "Entities and relationships this evidence supports",
                         "items": obj({"kind": E("entity", "relationship"),
                                       "id": S("Entity slug or relationship_id")}, ("kind", "id"))},
            "source_artifact": {**SLUG, "description": "SourceArtifact slug"},
            "extraction_run": {**SLUG, "description": "ExtractionRun slug"},
            "evidence_type": E("explicit", "inferred"),
            "locator": S("Where in the source, e.g. 'Entity Details row 55'"),
            "confidence_score": {"type": "number", "minimum": 0, "maximum": 1},
        }, ("subjects", "source_artifact", "evidence_type", "locator")),
        "validation_records": reserved("ValidationRecord"),
        "proposed_types": entity("ProposedType", {
            "proposal_kind": S(examples=["relationship_type", "attribute", "entity_type"]),
            "proposed_name": S(),
        }, ("proposal_kind", "proposed_name")),
        "baselines": reserved("Baseline"),
    }),
}

# ── Relationships ───────────────────────────────────────────────────────────

#: relationship_type → metamodel type id. A known type must carry its id; an
#: unknown one is allowed (new types arrive as proposals) but must look right.
RELATIONSHIP_TYPES = {
    "enabled_by": "R04", "realised_by": "R07", "stage_of": "R03", "concept_in_domain": "R12",
    "is_a": "R13", "associated_with": "R15", "has_attribute": "R16", "uses_value_set": "R17",
    "value_in_set": "R18", "child_of": "R19", "flows_to": "R20", "has_decision": "R21",
    "has_outcome": "R22", "leads_to": "R23", "triggered_by": "R24", "consumes": "R25",
    "produces": "R26", "performed_by": "R27", "supported_by": "R30", "measured_by": "R32",
    "has_exception": "R33", "escalates_to": "R34", "requirement_of": "R39", "implements": "R40",
    "applied_in": "R41", "mitigates": "R42", "risk_in": "R43", "constrains": "R45",
    "control_owned_by": "R46", "store_of": "R65", "dataset_in": "R66", "element_of": "R67",
    "in_subject_area": "R69", "represents_concept": "R70", "represents_attribute": "R71",
    "describes_concept": "R75", "kpi_uses": "R77", "system_of_record": "R78",
    "analysed_by": "R100",
}

ENTITY_REF = obj({"entity_type": TYPE_NAME, "slug": SLUG}, ("entity_type", "slug"))

RELATIONSHIP = obj({
    "relationship_id": {"type": "string", "pattern": r"^rel_\d+$", "description": "rel_00001 …"},
    "relationship_type": {"type": "string", "pattern": "^[a-z][a-z0-9_]*$",
                          "examples": sorted(RELATIONSHIP_TYPES)},
    "type_id": {"type": "string", "pattern": r"^R\d{2,3}$", "description": "Metamodel type id, e.g. R19"},
    "source": ENTITY_REF,
    "target": ENTITY_REF,
    "meta": RELATIONSHIP_META,
    "qualifiers": obj({
        "role_name": S(),
        "source_cardinality": S(examples=["1", "N", "0..1"]),
        "target_cardinality": S(examples=["1", "N", "0..1"]),
        "via": S("Join path, table.column"),
        "coverage": S(examples=["partial", "full"]),
        "filter_condition": S("Source-system filter, e.g. ORDER_CATEGORY_CODE = 'ORDER'"),
        "access_mode": S(examples=["read", "write", "read_write"]),
        "raci": E("responsible", "accountable", "consulted", "informed"),
        "flow_type": S(examples=["sequence", "parallel", "conditional"]),
        "dimension_role": S("KPI dimension (analysed_by)"),
    }, description="Extra facts about the link; which ones apply depends on the relationship type"),
}, ("relationship_id", "relationship_type", "type_id", "source", "target", "meta"))
RELATIONSHIP["allOf"] = [
    {"if": {"properties": {"relationship_type": {"const": name}}, "required": ["relationship_type"]},
     "then": {"properties": {"type_id": {"const": type_id}}}}
    for name, type_id in RELATIONSHIP_TYPES.items()
]

# ── Document ────────────────────────────────────────────────────────────────

PACKAGE_LETTERS = [key[0] for key in PACKAGES]


def build() -> dict:
    entities = obj(
        {key: obj(buckets, description=title) for key, (title, buckets) in PACKAGES.items()},
        tuple(PACKAGES),
        description="Entities grouped by metamodel package A–H, then by entity type",
    )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Enterprise ontology instance (industry-pack slice)",
        "description": "One slice of the enterprise ontology — e.g. Order to Cash: Deliver and "
                       "Outbound Logistics — as entities in packages A–H plus typed relationships "
                       "between them, every record carrying layer, version and evidence metadata. "
                       "Template version 1.1, metamodel 0.2 with proposed v0.3 additions.",
        "type": "object",
        "required": ["_template_info", "manifest", "entities", "relationships"],
        "properties": {
            "_template_info": obj({
                "template_name": {"type": "string", "const": "Enterprise ontology instance"},
                "template_version": {"type": "string", "pattern": r"^1\.\d+$",
                                     "description": "Any 1.x version of the instance template"},
                "metamodel_version": S(examples=["0.2 + proposed v0.3 additions"]),
                "notes": STRS("Caveats about how this slice was prepared"),
            }, ("template_name", "template_version", "metamodel_version")),
            "manifest": obj({
                "slice_id": SLUG,
                "slice_name": S(),
                "description": S(),
                "layer": S(examples=["industry_pack"]),
                "pack_id": S(examples=["manufacturing_o2c_pack_0.1"]),
                "industry": SLUG,
                "reference_frameworks": {"type": "array", "items": SLUG,
                                         "description": "ReferenceFramework slugs, e.g. scor"},
                "scope": obj({
                    "root_entity": ENTITY_REF,
                    "root_level": INT(0),
                    "max_level": INT(0),
                    "views_included": {"type": "array", "minItems": 1, "uniqueItems": True,
                                       "items": E("documented", "reference")},
                    "packages_included": {"type": "array", "minItems": 1, "uniqueItems": True,
                                          "items": E(*PACKAGE_LETTERS)},
                }, ("root_entity", "root_level", "max_level", "packages_included")),
                "submitted_as": S(examples=["proposal", "release"]),
                "prepared_by": S(),
                "prepared_at": TIMESTAMP,
                "contents": obj({
                    "entity_counts": {"type": "object",
                                      "propertyNames": {"pattern": "^[A-Z][A-Za-z]*$"},
                                      "additionalProperties": {"type": "integer", "minimum": 0},
                                      "description": "Entity type → number of entities in the slice"},
                    "relationship_count": INT(0),
                }, ("entity_counts", "relationship_count")),
            }, ("slice_id", "slice_name", "description", "layer", "industry", "scope",
                "prepared_by", "prepared_at", "contents")),
            "entities": entities,
            "relationships": {"type": "array", "items": RELATIONSHIP,
                              "description": "Typed, directed links between entities"},
        },
    }


if __name__ == "__main__":
    schema = build()
    OUT.write_text(json.dumps(schema, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT.name}: {OUT.stat().st_size // 1024} KB")
