"""
Build an example sub-process slice for the "Enterprise ontology instance" template
(enterprise_ontology_instance_v1_1.schema.json):

    Order to Cash › Deliver and outbound logistics › Receive and verify product by customer
    (SCOR sD1.13), level 3, with its level-4 activities.

    python build_receive_verify_example.py

writes two files:

* ../../process_documents/o2c_receive_verify_by_customer_v0_1.json — the filled process
  document: every package A–H, typed relationships, evidence on every record;
* receive_verify_by_customer.blank.json — the same sub-process as a fill-in template: the
  manifest, scope and process tree are set, every other bucket it uses has one placeholder
  entry shaped by the schema, and the buckets it does not use are empty.

Everything is taken from the O2C demo database (test_assets/o2c_postgres): table and column
names, CHECK vocabularies, and the KPI baselines measured on its seed history (deliveries
2025-10-10 to 2026-12-09). Names are fictional; amounts are USD.

The script checks what JSON Schema cannot: slugs are unique, every relationship end and
every evidence id resolves, every evidence subject exists, and manifest.contents matches.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
SCHEMA_PATH = HERE / "enterprise_ontology_instance_v1_1.schema.json"
DOC_OUT = HERE.parent.parent / "process_documents" / "o2c_receive_verify_by_customer_v0_1.json"
BLANK_OUT = HERE / "receive_verify_by_customer.blank.json"

AS_OF = "2026-12-11T08:00:00Z"        # "now" in the O2C demo data
PREPARED = "2026-12-21T10:00:00Z"
AUTHOR = "claude_code (test assets)"
PACK = "manufacturing_o2c_pack_0.1"
INDUSTRY = "industrial_manufacturing"
ROOT = "receive_and_verify_by_customer"

# ── Registry ────────────────────────────────────────────────────────────────

#: entity type → (package key, bucket key)
BUCKET_OF = {
    "Industry": ("A_strategy_value_capability", "industries"),
    "ReferenceFramework": ("A_strategy_value_capability", "reference_frameworks"),
    "BusinessDomain": ("A_strategy_value_capability", "business_domains"),
    "ValueChain": ("A_strategy_value_capability", "value_chains"),
    "ValueChainStage": ("A_strategy_value_capability", "value_chain_stages"),
    "BusinessCapability": ("A_strategy_value_capability", "business_capabilities"),
    "KPI": ("A_strategy_value_capability", "kpis"),
    "BusinessConcept": ("B_business_semantics", "business_concepts"),
    "ConceptAttribute": ("B_business_semantics", "concept_attributes"),
    "ReferenceValueSet": ("B_business_semantics", "reference_value_sets"),
    "ReferenceValue": ("B_business_semantics", "reference_values"),
    "Process": ("C_process", "processes"),
    "Decision": ("C_process", "decisions"),
    "DecisionOutcome": ("C_process", "decision_outcomes"),
    "Trigger": ("C_process", "triggers"),
    "Exception": ("C_process", "exceptions"),
    "Regulation": ("D_governance_risk_compliance", "regulations"),
    "RegulatoryRequirement": ("D_governance_risk_compliance", "regulatory_requirements"),
    "Control": ("D_governance_risk_compliance", "controls"),
    "Risk": ("D_governance_risk_compliance", "risks"),
    "BusinessRule": ("D_governance_risk_compliance", "business_rules"),
    "Role": ("E_organisation_operating_model", "roles"),
    "ExternalParty": ("E_organisation_operating_model", "external_parties"),
    "EnterpriseSystem": ("F_systems_integration", "enterprise_systems"),
    "SubjectArea": ("G_data_content", "subject_areas"),
    "DataStore": ("G_data_content", "data_stores"),
    "Dataset": ("G_data_content", "datasets"),
    "DataElement": ("G_data_content", "data_elements"),
    "DocumentType": ("G_data_content", "document_types"),
    "SourceArtifact": ("H_provenance_validation_versions", "source_artifacts"),
    "ExtractionRun": ("H_provenance_validation_versions", "extraction_runs"),
    "Evidence": ("H_provenance_validation_versions", "evidence"),
    "ProposedType": ("H_provenance_validation_versions", "proposed_types"),
}

ENTITIES: dict[str, dict] = {}            # slug → entity (slugs are unique across the slice)
RELATIONSHIPS: list[dict] = []
EVIDENCE_SUBJECTS: dict[str, list[dict]] = defaultdict(list)


def uri(entity_type: str, slug: str) -> str:
    return f"onto:{entity_type[0].lower()}{entity_type[1:]}/{slug}"


def meta(evidence: list[str], confidence: str, view: str | None = None, tags: list[str] | None = None) -> dict:
    out = {
        "layer": "industry_pack", "pack_id": PACK, "industry": INDUSTRY,
        "lifecycle_status": "draft", "version_id": "v1", "version": "0.1.0",
        "change_type": "created", "change_reason": "Initial sub-process slice for Receive and verify product by customer",
        "recorded_from": AS_OF, "confidence": confidence,
        "created_at": PREPARED, "created_by": AUTHOR,
    }
    if evidence:
        out["evidence"] = list(evidence)
    if tags:
        out["tags"] = tags
    if view:
        out["view"] = view
    return out


def ent(entity_type: str, slug: str, name: str, description: str, attributes: dict | None = None, *,
        ev: tuple = ("ev_authoring",), conf: str = "high", view: str | None = None,
        alt: list[str] | None = None, tags: list[str] | None = None) -> str:
    assert slug not in ENTITIES, f"duplicate slug {slug}"
    if entity_type == "Process" and view is None:
        view = "documented"
    item = {"entity_type": entity_type, "slug": slug, "uri": uri(entity_type, slug), "name": name}
    if alt:
        item["alt_names"] = alt
    item.update({"description": description, "attributes": attributes or {},
                 "meta": meta(list(ev), conf, view, tags)})
    ENTITIES[slug] = item
    for e in ev:
        EVIDENCE_SUBJECTS[e].append({"kind": "entity", "id": slug})
    return slug


TYPE_IDS = {
    "enabled_by": "R04", "realised_by": "R07", "stage_of": "R03", "concept_in_domain": "R12",
    "associated_with": "R15", "has_attribute": "R16", "uses_value_set": "R17", "value_in_set": "R18",
    "child_of": "R19", "flows_to": "R20", "has_decision": "R21", "has_outcome": "R22", "leads_to": "R23",
    "triggered_by": "R24", "consumes": "R25", "produces": "R26", "performed_by": "R27",
    "supported_by": "R30", "measured_by": "R32", "has_exception": "R33", "escalates_to": "R34",
    "requirement_of": "R39", "implements": "R40", "applied_in": "R41", "mitigates": "R42",
    "risk_in": "R43", "constrains": "R45", "control_owned_by": "R46", "store_of": "R65",
    "dataset_in": "R66", "element_of": "R67", "in_subject_area": "R69", "represents_concept": "R70",
    "represents_attribute": "R71", "describes_concept": "R75", "kpi_uses": "R77",
    "system_of_record": "R78", "analysed_by": "R100",
    # proposed (not yet in the metamodel)
    "claim_against": "R101",
}
PROPOSED = {"claim_against"}


def rel(kind: str, source: str, target: str, *, ev: tuple = ("ev_authoring",), conf: str = "high",
        **qualifiers) -> None:
    rid = f"rel_{len(RELATIONSHIPS) + 1:05d}"
    rec = {
        "relationship_id": rid, "relationship_type": kind, "type_id": TYPE_IDS[kind],
        "source": {"entity_type": "?", "slug": source}, "target": {"entity_type": "?", "slug": target},
        "meta": {"layer": "industry_pack", "lifecycle_status": "draft", "confidence": conf,
                 "assertion": "proposed" if kind in PROPOSED else "confirmed", "version_id": "v1",
                 "change_type": "created", "recorded_from": AS_OF, "evidence": list(ev)},
    }
    if qualifiers:
        rec["qualifiers"] = qualifiers
    RELATIONSHIPS.append(rec)
    for e in ev:
        EVIDENCE_SUBJECTS[e].append({"kind": "relationship", "id": rid})


# Evidence ids used below (defined as entities at the end, once their subjects are known)
SCHEMA_EV = ("ev_schema_tables",)
CHECK_EV = ("ev_schema_checks",)
EVENTS_EV = ("ev_seed_events",)
KPI_EV = ("ev_seed_kpi_baselines",)
SCOR_EV = ("ev_scor_sd1_13",)
RULES_EV = ("ev_readme_rules",)
REG_EV = ("ev_regulations",)

# ── A. Strategy, value and capability ──────────────────────────────────────

ent("Industry", INDUSTRY, "Industrial manufacturing",
    "Manufacturers of industrial power equipment: diesel gensets, engines, alternators, controls and "
    "service parts, sold to dealers, distributors, OEMs and end customers.",
    {"industry_code": "ISIC C27"}, alt=["Industrial power systems manufacturing"])
ent("ReferenceFramework", "scor", "SCOR — Supply Chain Operations Reference model",
    "ASCM's process reference model. Deliver (D) covers order management through to customer receipt, "
    "installation and invoicing; sD1 is Deliver Stocked Product.",
    {"publisher": "ASCM", "framework_version": "12.0", "industries": [INDUSTRY],
     "level_scheme": "SCOR level 1 (Deliver) = process level 1; level 2 (sD1) = level 2; level 3 (sD1.13) = "
                     "level 3 sub-process; client activities below a SCOR element = level 4",
     "licence_terms": "Element codes and names cited for alignment only; definitions paraphrased"},
    ev=SCOR_EV, alt=["SCOR 12.0"])
ent("BusinessDomain", "order_to_cash", "Order to cash",
    "From customer order to cash collected: order management, fulfilment and delivery, invoicing, "
    "receivables.", {"domain_level": "domain"}, ev=RULES_EV)
ent("BusinessDomain", "outbound_logistics", "Outbound logistics",
    "Moving finished goods and parts from plants and distribution centres to customers and other "
    "company sites, and confirming they arrived as ordered.", {"domain_level": "subdomain"}, ev=RULES_EV)
ent("ValueChain", "industrial_power_value_chain", "Industrial power systems value chain",
    "Plan, source, make and deliver gensets, engines and service parts.",
    {"value_proposition": "Reliable power equipment delivered complete, undamaged and on the promised date"})
ent("ValueChainStage", "deliver_stage", "Deliver",
    "Getting finished product to the customer and confirming receipt.", {"sequence": 4}, ev=SCOR_EV)
ent("BusinessCapability", "delivery_confirmation_management", "Delivery confirmation management",
    "Capture proof of delivery and the customer's inspection result, reconcile them with what was shipped "
    "and close the delivery.", {"capability_level": 3, "capability_type": "core"})
ent("BusinessCapability", "returns_and_carrier_claims_management", "Returns and carrier claims management",
    "Turn rejected quantities into customer returns and transit damage into claims against the carrier.",
    {"capability_level": 3, "capability_type": "supporting"})

KPI_PERIOD = "2025-10-10 to 2026-12-09, O2C demo database"
ent("KPI", "on_time_delivery_rate", "On-time delivery rate",
    "Share of carrier deliveries that arrived on or before the shipment's promise date.",
    {"kpi_scope": "business", "kpi_category": "customer",
     "formula": "count(shipments with transport_arrangement <> 'customer_pickup' and delivered_at::date <= "
                "promise_date) / count(shipments with transport_arrangement <> 'customer_pickup' and "
                "delivered_at is not null) x 100",
     "unit": "%", "direction": "higher_is_better", "frequency": "monthly",
     "baseline_value": 91.9, "baseline_period": f"{KPI_PERIOD}: 250 of 272 deliveries"}, ev=KPI_EV)
ent("KPI", "first_time_acceptance_rate", "First-time acceptance rate",
    "Share of customer receipts accepted in full at the first inspection.",
    {"kpi_scope": "business", "kpi_category": "quality",
     "formula": "count(customer_receipts with inspection_result = 'accepted') / count(customer_receipts) x 100",
     "unit": "%", "direction": "higher_is_better", "frequency": "monthly",
     "baseline_value": 95.3, "baseline_period": f"{KPI_PERIOD}: 304 of 319 receipts (11 partial, 4 rejected)"},
    ev=KPI_EV)
ent("KPI", "transit_damage_claim_rate", "Transit damage claim rate",
    "Damage claims raised against carriers per hundred carrier deliveries.",
    {"kpi_scope": "business", "kpi_category": "quality",
     "formula": "count(shipment_errors with error_type = 'damaged') / count(carrier deliveries) x 100",
     "unit": "%", "direction": "lower_is_better", "frequency": "monthly",
     "baseline_value": 1.47, "baseline_period": f"{KPI_PERIOD}: 4 claims on 272 deliveries"}, ev=KPI_EV)
ent("KPI", "receipt_confirmation_lag", "Receipt confirmation lag",
    "Time from the carrier's delivery to the customer's recorded receipt and inspection.",
    {"kpi_scope": "business", "kpi_category": "time",
     "formula": "avg(customer_receipts.received_at - shipments.delivered_at) in hours, carrier deliveries",
     "unit": "Hours", "direction": "lower_is_better", "frequency": "weekly",
     "baseline_value": 3.34, "baseline_period": f"{KPI_PERIOD}: 272 receipts, maximum 5.98 h"}, ev=KPI_EV)
ent("KPI", "confirmation_straight_through_rate", "Confirmation straight-through rate",
    "Share of delivery confirmations recorded without a person: valid, fully accepted, no review.",
    {"kpi_scope": "technical", "kpi_category": "volume",
     "formula": "count(confirmations recorded with no review) / count(confirmations received) x 100",
     "unit": "%", "direction": "higher_is_better", "frequency": "weekly",
     "baseline_value": "not yet measured"}, conf="medium")

# ── B. Business semantics ──────────────────────────────────────────────────

CONCEPTS = {
    # slug: (name, kind, description, master)
    "shipment": ("Shipment", "transaction",
                 "One consignment from a plant or distribution centre, consolidating one or more order lines, "
                 "moved by one carrier on one route.", False),
    "customer_order": ("Customer order", "transaction",
                       "A standard, parts or inter-unit replenishment order; key = order number + order type.", False),
    "customer_order_line": ("Customer order line", "transaction",
                            "One item and quantity on an order, with its promise date and fulfilment status.", False),
    "customer_receipt": ("Customer receipt", "event",
                         "The customer's (or receiving site's) acknowledgement that a shipment arrived, with "
                         "the inspection result.", False),
    "customer_return": ("Customer return", "transaction",
                        "Quantity of an order line the customer rejected at receipt, with the reason.", False),
    "shipment_error": ("Shipment error claim", "agreement",
                       "A damaged, short or wrong delivery raised as a claim against the carrier.", False),
    "carrier": ("Carrier", "party",
                "A carrier, freight forwarder or third-party logistics provider moving shipments.", True),
    "process_event": ("Process event", "event",
                      "Audit record of a milestone, decision, exception or control result, with who and why.", False),
}
for slug, (name, kind, desc, master) in CONCEPTS.items():
    ent("BusinessConcept", slug, name, desc,
        {"concept_kind": kind, "owning_domain": "outbound_logistics",
         "definition_source": "O2C demo database (test_assets/o2c_postgres/01_schema.sql)",
         "is_master_data": master}, ev=SCHEMA_EV)
    rel("concept_in_domain", slug, "outbound_logistics", ev=SCHEMA_EV)

rel("associated_with", "shipment", "customer_order_line", ev=SCHEMA_EV, role_name="consolidates",
    source_cardinality="1", target_cardinality="N", via="shipment_lines.(order_id, line_no)")
rel("associated_with", "customer_order_line", "customer_order", ev=SCHEMA_EV, role_name="line_of",
    source_cardinality="N", target_cardinality="1", via="customer_order_lines.order_id")
rel("associated_with", "customer_receipt", "shipment", ev=SCHEMA_EV, role_name="acknowledges",
    source_cardinality="0..1", target_cardinality="1", via="customer_receipts.shipment_id")
rel("associated_with", "customer_return", "customer_order_line", ev=SCHEMA_EV, role_name="returns",
    source_cardinality="N", target_cardinality="1", via="customer_returns.(order_id, line_no)")
rel("associated_with", "shipment_error", "shipment", ev=SCHEMA_EV, role_name="raised_on",
    source_cardinality="N", target_cardinality="1", via="shipment_errors.shipment_id")
rel("associated_with", "shipment", "carrier", ev=SCHEMA_EV, role_name="moved_by",
    source_cardinality="N", target_cardinality="0..1", via="shipments.carrier_code")

VALUE_SETS = {
    # slug: (name, extensible, [(code, label)], evidence)
    "shipment_status": ("Shipment status", False, [
        ("planned", "Planned"), ("picking", "Picking"), ("packed", "Packed"), ("loaded", "Loaded"),
        ("departed", "Departed"), ("in_transit", "In transit"), ("delivered", "Delivered"), ("closed", "Closed")],
        CHECK_EV),
    "inspection_result": ("Inspection result", False, [
        ("accepted", "Accepted in full"), ("partial", "Partly rejected"), ("rejected", "Rejected in full")], CHECK_EV),
    "return_reason": ("Return reason", False, [
        ("failed_inspection", "Failed inspection"), ("damaged", "Damaged"), ("wrong_item", "Wrong item"),
        ("excess_quantity", "Excess quantity")], CHECK_EV),
    "shipment_error_type": ("Shipment error type", False, [
        ("damaged", "Damaged"), ("short", "Short delivery"), ("wrong", "Wrong item delivered")], CHECK_EV),
    "claim_status": ("Claim status", False, [
        ("open", "Open"), ("accepted", "Accepted by carrier"), ("rejected", "Rejected by carrier"),
        ("settled", "Settled")], CHECK_EV),
    "order_line_status": ("Order line status", False, [
        ("open", "Open"), ("scheduled", "Scheduled"), ("reserved", "Reserved"), ("picked", "Picked"),
        ("packed", "Packed"), ("shipped", "Shipped"), ("delivered", "Delivered"), ("returned", "Returned"),
        ("invoiced", "Invoiced"), ("cancelled", "Cancelled")], CHECK_EV),
    "receipt_reason_code": ("Receipt reason code", True, [
        ("UNKNOWN_SHIPMENT", "No shipment with this number"),
        ("NOT_SHIPPED", "Shipment has not left the plant"),
        ("DUPLICATE_RECEIPT", "Shipment already has a customer receipt"),
        ("TIME_ORDER", "Delivery or receipt time out of order or in the future"),
        ("QTY_MISMATCH", "Accepted plus rejected quantity differs from the shipped quantity"),
        ("ITEMS_REJECTED", "The customer rejected some or all of the quantity"),
        ("CARRIER_CLAIM", "Damage in transit: claim raised against the carrier"),
        ("LATE_DELIVERY", "Delivered after the promise date"),
        ("ASN_MISSING", "No advance ship notice was sent before delivery")], ("ev_authoring",)),
}
for vs, (name, ext, values, evs) in VALUE_SETS.items():
    ent("ReferenceValueSet", vs, name, f"Allowed values of {name.lower()}.", {"is_extensible": ext}, ev=evs)
    for i, (code, label) in enumerate(values, 1):
        slug = f"{vs}.{code.lower()}"
        ent("ReferenceValue", slug, label, f"{name}: {label.lower()}.", {"code": code, "label": label, "sequence": i},
            ev=evs)
        rel("value_in_set", slug, vs, ev=evs)

# concept attributes: (concept, column, data type, technical type, key role, extras)
ATTRS = [
    ("shipment", "shipment_id", "integer", "SERIAL", "primary_key", {"is_identifier": True}),
    ("shipment", "shipment_no", "string", "VARCHAR(20)", "none", {"is_identifier": True}),
    ("shipment", "shipment_status", "code", "VARCHAR(20)", "none", {"value_set": "shipment_status"}),
    ("shipment", "carrier_code", "code", "VARCHAR(10)", "foreign_key", {}),
    ("shipment", "transport_arrangement", "code", "VARCHAR(30)", "none", {}),
    ("shipment", "promise_date", "date", "DATE", "none", {}),
    ("shipment", "departed_at", "timestamp", "TIMESTAMP", "none", {}),
    ("shipment", "asn_sent_at", "timestamp", "TIMESTAMP", "none", {}),
    ("shipment", "delivered_at", "timestamp", "TIMESTAMP", "none", {}),
    ("customer_order", "order_no", "string", "VARCHAR(20)", "none", {"is_identifier": True}),
    ("customer_order", "order_status", "code", "VARCHAR(30)", "none", {}),
    ("customer_order_line", "line_no", "integer", "INTEGER", "primary_key", {}),
    ("customer_order_line", "unit_price", "currency_amount", "NUMERIC(12,2)", "none", {"classification": "financial"}),
    ("customer_order_line", "shipped_qty", "integer", "INTEGER", "none", {}),
    ("customer_order_line", "line_status", "code", "VARCHAR(20)", "none", {"value_set": "order_line_status"}),
    ("customer_receipt", "receipt_id", "integer", "SERIAL", "primary_key", {"is_identifier": True}),
    ("customer_receipt", "received_at", "timestamp", "TIMESTAMP", "none", {}),
    ("customer_receipt", "acknowledged_by", "string", "VARCHAR(80)", "none", {"classification": "internal"}),
    ("customer_receipt", "inspection_result", "code", "VARCHAR(10)", "none",
     {"value_set": "inspection_result",
      "derivation": "accepted when no quantity is rejected; rejected when none is accepted; otherwise partial"}),
    ("customer_receipt", "inspection_note", "string", "VARCHAR(300)", "none", {}),
    ("customer_return", "return_id", "integer", "SERIAL", "primary_key", {"is_identifier": True}),
    ("customer_return", "return_qty", "integer", "INTEGER", "none", {}),
    ("customer_return", "return_reason", "code", "VARCHAR(30)", "none", {"value_set": "return_reason"}),
    ("shipment_error", "error_id", "integer", "SERIAL", "primary_key", {"is_identifier": True}),
    ("shipment_error", "error_type", "code", "VARCHAR(10)", "none", {"value_set": "shipment_error_type"}),
    ("shipment_error", "claim_amount", "currency_amount", "NUMERIC(12,2)", "none",
     {"classification": "financial",
      "derivation": "sum over damaged lines of rejected quantity x order line unit_price"}),
    ("shipment_error", "claim_status", "code", "VARCHAR(12)", "none", {"value_set": "claim_status"}),
    ("carrier", "carrier_code", "code", "VARCHAR(10)", "primary_key", {"is_identifier": True}),
    ("process_event", "step", "string", "VARCHAR(60)", "none", {}),
    ("process_event", "outcome", "string", "VARCHAR(60)", "none", {}),
    ("process_event", "decided_by", "string", "VARCHAR(60)", "none", {}),
]
TABLE_OF = {"shipment": "shipments", "customer_order": "customer_orders", "customer_order_line": "customer_order_lines",
            "customer_receipt": "customer_receipts", "customer_return": "customer_returns",
            "shipment_error": "shipment_errors", "carrier": "carriers", "process_event": "process_events"}
for concept, col, dtype, ttype, key, extra in ATTRS:
    slug = f"{concept}.{col}"
    ent("ConceptAttribute", slug, f"{CONCEPTS[concept][0]} {col.replace('_', ' ')}",
        f"{col.replace('_', ' ').capitalize()} of the {CONCEPTS[concept][0].lower()} "
        f"({TABLE_OF[concept]}.{col}).",
        {"concept": concept, "data_type": dtype, "technical_data_type": ttype, "key_role": key, **extra},
        ev=SCHEMA_EV)
    rel("has_attribute", concept, slug, ev=SCHEMA_EV)
    if "value_set" in extra:
        rel("uses_value_set", slug, extra["value_set"], ev=CHECK_EV)

# ── C. Process ─────────────────────────────────────────────────────────────

ent("Process", "deliver_and_outbound_logistics", "Deliver and outbound logistics",
    "Order to Cash process from order receipt to customer receipt and invoicing (SCOR sD1). Included as the "
    "parent of this slice's root; its other sub-processes are in other slices.",
    {"process_level": 2, "level_label": "Process", "reference_code": "sD1", "process_type": "core"},
    ev=EVENTS_EV, tags=["context_parent"])
ent("Process", ROOT, "Receive and verify product by customer",
    "The customer, or the receiving company site for an inter-unit shipment, confirms a shipment arrived and "
    "reports what it accepted and rejected. The confirmation is matched to the shipment, the inspection result "
    "recorded, rejected quantity returned, transit damage claimed against the carrier, and the delivery closed "
    "so that invoicing can start.",
    {"process_level": 3, "level_label": "Sub-process", "reference_code": "sD1.13",
     "objective": "Every delivery confirmed against what was shipped, within hours of arrival, with rejections "
                  "and carrier damage acted on before the invoice is raised",
     "process_type": "core", "is_approval_point": False, "automation_level": "semi_automated"},
    ev=EVENTS_EV + SCOR_EV, alt=["Customer receipt and inspection", "Proof of delivery processing"])
ent("Process", "scor_sd1_13", "Receive and Verify Product by Customer",
    "SCOR reference element: the customer receives the shipment and verifies it for completeness, condition "
    "and conformance with the order.",
    {"process_level": 3, "level_label": "Sub-process", "reference_code": "SCOR sD1.13", "process_type": "core"},
    ev=SCOR_EV, view="reference", conf="medium")
rel("child_of", ROOT, "deliver_and_outbound_logistics", ev=EVENTS_EV)
rel("associated_with", ROOT, "scor_sd1_13", ev=SCOR_EV, conf="medium", role_name="maps_to_reference",
    coverage="full")
rel("realised_by", "deliver_stage", "deliver_and_outbound_logistics", ev=SCOR_EV)
rel("stage_of", "deliver_stage", "industrial_power_value_chain")
rel("enabled_by", ROOT, "delivery_confirmation_management")
rel("enabled_by", ROOT, "returns_and_carrier_claims_management")

ACTIVITIES = [
    # slug, name, description, automation, approval point, evidence
    ("capture_delivery_confirmation", "Capture delivery confirmation",
     "Take in the confirmation: the carrier's proof of delivery and the customer's receiving advice (EDI 861, "
     "order portal or the receiving site), with delivery time, receipt time, who acknowledged it and accepted "
     "and rejected quantity per shipped line.", "automated", False, EVENTS_EV),
    ("validate_delivery_confirmation", "Validate confirmation against the shipment",
     "Find the shipment; check it has left the plant and has no receipt yet, that departure <= delivery <= "
     "receipt <= now, and that accepted + rejected equals the shipped quantity on every line.",
     "automated", False, RULES_EV),
    ("record_inspection_result", "Record inspection result",
     "Derive accepted, partial or rejected; work out whether the delivery was on time and whether an advance "
     "ship notice preceded it.", "automated", False, EVENTS_EV),
    ("review_rejected_items", "Review rejected items",
     "The account representative checks the rejected quantities and reasons with the customer before any "
     "return or carrier claim is written; they can approve, correct the quantities or reject the confirmation.",
     "manual", True, EVENTS_EV),
    ("raise_customer_return", "Raise customer return",
     "One customer return per rejected line, with the rejected quantity and reason.", "semi_automated", False,
     EVENTS_EV),
    ("raise_carrier_damage_claim", "Raise carrier damage claim",
     "When any rejected quantity was damaged in transit, open one damage claim on the shipment against its "
     "carrier for the damaged value.", "semi_automated", False, EVENTS_EV),
    ("close_delivery", "Close delivery and update the order",
     "Write the customer receipt, set the shipment to delivered with its delivery time, set each line to "
     "delivered or returned and each order to delivered once all its lines are closed, and log every "
     "decision, exception and control result as a process event.", "automated", False, EVENTS_EV),
]
for slug, name, desc, auto, approval, evs in ACTIVITIES:
    ent("Process", slug, name, desc,
        {"process_level": 4, "level_label": "Activity", "process_type": "core",
         "is_approval_point": approval, "automation_level": auto}, ev=evs)
    rel("child_of", slug, ROOT, ev=evs)

for a, b, flow in [("capture_delivery_confirmation", "validate_delivery_confirmation", "sequence"),
                   ("validate_delivery_confirmation", "record_inspection_result", "conditional"),
                   ("record_inspection_result", "close_delivery", "conditional"),
                   ("record_inspection_result", "review_rejected_items", "conditional"),
                   ("review_rejected_items", "raise_customer_return", "conditional"),
                   ("raise_customer_return", "raise_carrier_damage_claim", "conditional"),
                   ("raise_customer_return", "close_delivery", "conditional"),
                   ("raise_carrier_damage_claim", "close_delivery", "sequence")]:
    rel("flows_to", a, b, flow_type=flow)

DECISIONS = {
    "confirmation_is_valid": ("validate_delivery_confirmation",
                              "Does the confirmation match a shipped shipment with no receipt yet, in time order "
                              "and quantity?", "rule_based", [
        ("valid", "Valid", "every check passes", True, "record_inspection_result"),
        ("reject_unknown_shipment", "Reject: unknown shipment", "no shipment with this shipment_no", False, None),
        ("reject_not_shipped", "Reject: not shipped",
         "shipment_status in (planned, picking, packed, loaded)", False, None),
        ("reject_duplicate_receipt", "Reject: duplicate receipt",
         "shipment_status in (delivered, closed) or a customer_receipts row exists", False, None),
        ("reject_time_order", "Reject: time order",
         "not (departed_at <= delivered_at <= received_at <= now)", False, None),
        ("reject_quantity_mismatch", "Reject: quantity mismatch",
         "any shipped line where accepted_qty + rejected_qty <> shipment_lines.shipped_qty, or a line not on the "
         "shipment", False, None)]),
    "inspection_outcome": ("record_inspection_result", "What did the customer accept?", "rule_based", [
        ("accepted_in_full", "Accepted", "total rejected quantity = 0", True, "close_delivery"),
        ("partly_rejected", "Partial", "rejected > 0 and accepted > 0", False, "review_rejected_items"),
        ("rejected_in_full", "Rejected", "total accepted quantity = 0", False, "review_rejected_items")]),
    "rejected_items_correct": ("review_rejected_items", "Are the rejected quantities and reasons right?", "judgement", [
        ("review_approved", "Approve", "reviewer approves as submitted", True, "raise_customer_return"),
        ("review_corrected", "Correct and continue", "reviewer edits quantities or reasons", False,
         "raise_customer_return"),
        ("review_rejected", "Reject confirmation", "reviewer rejects; nothing is written", False, None)]),
    "damage_claim_needed": ("raise_customer_return", "Was any rejected quantity damaged in transit?", "rule_based", [
        ("claim_required", "Raise claim", "any rejected line with reason = damaged", False,
         "raise_carrier_damage_claim"),
        ("no_claim", "No claim", "no rejected line is damaged", True, "close_delivery")]),
}
for dslug, (activity, question, dtype, outcomes) in DECISIONS.items():
    ent("Decision", dslug, question.rstrip("?"), question, {"question": question, "decision_type": dtype},
        ev=RULES_EV if dtype == "rule_based" else EVENTS_EV)
    rel("has_decision", activity, dslug)
    for i, (oslug, label, cond, default, nxt) in enumerate(outcomes, 1):
        full = f"{dslug}.{oslug}"
        ent("DecisionOutcome", full, label, f"{question} → {label}: {cond}.",
            {"label": label, "condition": cond, "sequence": i, "is_default": default})
        rel("has_outcome", dslug, full)
        if nxt:
            rel("leads_to", full, nxt)

ent("Trigger", "delivery_confirmation_received", "Delivery confirmation received",
    "A proof of delivery or receiving advice arrives for a shipment.",
    {"trigger_type": "system_event",
     "source": "Carrier proof of delivery; customer EDI 861 receiving advice or order portal acknowledgement; "
               "receiving site goods-in for inter-unit shipments"}, ev=EVENTS_EV)
ent("Trigger", "shipment_departed", "Shipment departed",
    "Upstream: Ship product (sD1.12) sets the shipment in transit and sends the advance ship notice; this "
    "sub-process then waits for the confirmation.", {"trigger_type": "upstream_step", "source": "ship_product"},
    ev=EVENTS_EV)
rel("triggered_by", "capture_delivery_confirmation", "delivery_confirmation_received", ev=EVENTS_EV)
rel("triggered_by", ROOT, "shipment_departed", ev=EVENTS_EV)

EXCEPTIONS = [
    # slug, name, condition, handling, frequency, raised in, escalates to, evidence
    ("unknown_or_unshipped_shipment", "Confirmation for an unknown or unshipped shipment",
     "No shipment with the number, or it has not departed",
     "Reject (UNKNOWN_SHIPMENT / NOT_SHIPPED); log an exception event; the account representative contacts "
     "the sender", "occasional", "validate_delivery_confirmation", "account_representative", RULES_EV),
    ("duplicate_confirmation", "Duplicate confirmation",
     "The shipment is already delivered or has a customer receipt",
     "Reject (DUPLICATE_RECEIPT); write nothing else", "occasional", "validate_delivery_confirmation",
     "account_representative", RULES_EV),
    ("confirmation_times_out_of_order", "Confirmation times out of order",
     "Delivery before departure, receipt before delivery, or either in the future",
     "Reject (TIME_ORDER); ask the sender to correct the times", "occasional", "validate_delivery_confirmation",
     "account_representative", RULES_EV),
    ("confirmation_quantity_mismatch", "Quantities do not reconcile",
     "Accepted + rejected differs from the shipped quantity on a line, or a line is not on the shipment",
     "Reject (QTY_MISMATCH); the account representative resolves it with the customer", "occasional",
     "validate_delivery_confirmation", "account_representative", RULES_EV),
    ("customer_rejects_items", "Customer rejects items",
     "Rejected quantity on any line", "Review, then a customer return per rejected line (ITEMS_REJECTED)",
     "occasional", "record_inspection_result", "account_representative", EVENTS_EV),
    ("transit_damage", "Damage in transit",
     "A rejected line's reason is damaged",
     "Open damage claim against the carrier for the damaged value (CARRIER_CLAIM)", "occasional",
     "raise_carrier_damage_claim", "logistics_planner", EVENTS_EV),
    ("late_delivery", "Late delivery", "delivered_at date after the shipment promise date",
     "Record LATE_DELIVERY; counts against on-time delivery; no block", "occasional", "record_inspection_result",
     "logistics_planner", KPI_EV),
    ("asn_missing", "No advance ship notice before delivery",
     "Carrier delivery with asn_sent_at missing or after delivered_at",
     "Record ASN_MISSING as a failed control; no block", "occasional", "record_inspection_result",
     "logistics_planner", RULES_EV),
]

# ── E. Organisation (before exceptions escalate to roles) ──────────────────

ent("Role", "account_representative", "Account representative",
    "Owns the customer relationship and the order from entry to invoice.",
    {"role_category": "operational",
     "responsibilities": ["Resolve rejected and invalid confirmations with the customer",
                          "Review rejected items before returns are raised", "Own customer returns"]}, ev=EVENTS_EV)
ent("Role", "logistics_planner", "Logistics planner",
    "Plans transport and manages carriers, including damage claims and delivery performance.",
    {"role_category": "operational",
     "responsibilities": ["Raise and follow carrier damage claims", "Monitor on-time delivery and ASN compliance"]},
    ev=EVENTS_EV)
ent("Role", "warehouse_team", "Warehouse team",
    "Picks, packs, ships and, at a receiving distribution centre, books in inter-unit shipments.",
    {"role_category": "operational",
     "responsibilities": ["Acknowledge and inspect inter-unit shipments at goods-in"]}, ev=EVENTS_EV)

for slug, name, cond, handling, freq, act, role, evs in EXCEPTIONS:
    ent("Exception", slug, name, f"{name}: {cond.lower()}.", {"condition": cond, "handling": handling,
                                                                  "frequency": freq}, ev=evs)
    rel("has_exception", act, slug, ev=evs)
    rel("escalates_to", slug, role, ev=evs)

for slug, name, ptype, desc in [
        ("swiftline_freight", "Swiftline Freight", "service_provider", "Road carrier (FTL), US"),
        ("ridgeway_trucking", "Ridgeway Trucking", "service_provider", "Road carrier (LTL), US"),
        ("western_ghats_roadways", "Western Ghats Roadways", "service_provider", "Road carrier, India"),
        ("bluewater_forwarding", "Bluewater Forwarding", "service_provider", "Sea freight forwarder"),
        ("altair_air_logistics", "Altair Air Logistics", "service_provider", "Air freight forwarder"),
        ("meridian_logistics_partners", "Meridian Logistics Partners", "service_provider",
         "Third-party logistics provider, US parcel and Europe road"),
        ("customer_receiving_dock", "Customer receiving dock", "customer_org",
         "The customer's goods-in point that acknowledges and inspects deliveries")]:
    ent("ExternalParty", slug, name, desc + ".", {"party_type": ptype, "relationship_status": "active"},
        ev=SCHEMA_EV if ptype == "service_provider" else EVENTS_EV)

for act, role, raci in [
        ("capture_delivery_confirmation", "account_representative", "accountable"),
        ("validate_delivery_confirmation", "account_representative", "accountable"),
        ("record_inspection_result", "account_representative", "accountable"),
        ("record_inspection_result", "warehouse_team", "responsible"),
        ("review_rejected_items", "account_representative", "responsible"),
        ("review_rejected_items", "logistics_planner", "consulted"),
        ("raise_customer_return", "account_representative", "responsible"),
        ("raise_carrier_damage_claim", "logistics_planner", "responsible"),
        ("raise_carrier_damage_claim", "account_representative", "informed"),
        ("close_delivery", "account_representative", "accountable")]:
    rel("performed_by", act, role, ev=EVENTS_EV, raci=raci)

# ── D. Governance, risk and compliance ─────────────────────────────────────

ent("Regulation", "carmack_amendment", "Carmack Amendment (49 U.S.C. § 14706)",
    "US federal liability of motor and rail carriers for loss of and damage to goods in interstate transport.",
    {"jurisdiction": ["US"]}, ev=REG_EV, conf="medium")
ent("Regulation", "hague_visby_rules", "Hague-Visby Rules",
    "International convention on carriage of goods by sea under a bill of lading.",
    {"jurisdiction": ["international_sea_carriage"]}, ev=REG_EV, conf="medium")
ent("RegulatoryRequirement", "carmack_claim_filing_period", "Damage claim filing period",
    "Carriers may not set a period shorter than nine months for filing a loss or damage claim.",
    {"requirement_text": "A carrier may not provide a period of less than 9 months for filing a claim for loss "
                         "or damage (49 U.S.C. § 14706(e))."}, ev=REG_EV, conf="medium")
ent("RegulatoryRequirement", "hague_visby_damage_notice", "Notice of loss or damage on delivery",
    "Written notice of loss or damage at removal of the goods, or within three days when not apparent.",
    {"requirement_text": "Unless notice of loss or damage is given in writing at the time of removal of the goods, "
                         "or within three days if the damage is not apparent, removal is prima facie evidence "
                         "of delivery as described in the bill of lading (Hague-Visby Rules, Art. III(6))."},
    ev=REG_EV, conf="medium")
rel("requirement_of", "carmack_claim_filing_period", "carmack_amendment", ev=REG_EV, conf="medium")
rel("requirement_of", "hague_visby_damage_notice", "hague_visby_rules", ev=REG_EV, conf="medium")
rel("constrains", "hague_visby_damage_notice", "raise_carrier_damage_claim", ev=REG_EV, conf="medium")
rel("constrains", "carmack_claim_filing_period", "raise_carrier_damage_claim", ev=REG_EV, conf="medium")

RULES = [
    # slug, name, type, expression, enforcement, applied in, constrains concept, evidence
    ("confirmation_requires_departed_shipment", "Only a departed shipment can be confirmed", "constraint",
     "shipments.shipment_status IN ('departed', 'in_transit')", "system_enforced",
     "validate_delivery_confirmation", "shipment", RULES_EV),
    ("one_receipt_per_shipment", "One customer receipt per shipment", "constraint",
     "NOT EXISTS (SELECT 1 FROM customer_receipts r WHERE r.shipment_id = s.shipment_id)", "system_enforced",
     "validate_delivery_confirmation", "customer_receipt", RULES_EV),
    ("confirmation_time_order", "Confirmation times in order", "validation",
     "shipments.departed_at <= delivered_at <= received_at <= now()", "system_enforced",
     "validate_delivery_confirmation", "customer_receipt", RULES_EV),
    ("receipt_quantity_reconciles", "Accepted plus rejected equals shipped", "validation",
     "for every shipment_lines row: accepted_qty + rejected_qty = shipped_qty; no other lines",
     "system_enforced", "validate_delivery_confirmation", "customer_receipt", RULES_EV),
    ("inspection_result_derivation", "Inspection result", "derivation",
     "accepted if sum(rejected_qty) = 0; rejected if sum(accepted_qty) = 0; otherwise partial",
     "system_enforced", "record_inspection_result", "customer_receipt", EVENTS_EV),
    ("on_time_derivation", "On time", "derivation",
     "on_time = delivered_at::date <= shipments.promise_date", "system_enforced", "record_inspection_result",
     "shipment", KPI_EV),
    ("asn_before_delivery", "ASN before delivery", "validation",
     "transport_arrangement = 'customer_pickup' OR asn_sent_at < delivered_at; a failure is recorded, not blocked",
     "system_enforced", "record_inspection_result", "shipment", RULES_EV),
    ("rejection_requires_review", "Rejections are reviewed first", "constraint",
     "any rejected_qty > 0 → the account representative approves before customer_returns or shipment_errors "
     "are written", "manual", "review_rejected_items", "customer_return", EVENTS_EV),
    ("return_per_rejected_line", "One return per rejected line", "derivation",
     "customer_returns(order_id, line_no, shipment_id, return_qty = rejected_qty, return_reason)",
     "system_enforced", "raise_customer_return", "customer_return", EVENTS_EV),
    ("damage_claim_amount", "Damage claim amount", "derivation",
     "one shipment_errors row per shipment: error_type = 'damaged', claim_status = 'open', claim_amount = "
     "sum(rejected_qty x customer_order_lines.unit_price) over lines with reason 'damaged'", "system_enforced",
     "raise_carrier_damage_claim", "shipment_error", EVENTS_EV),
    ("line_status_after_receipt", "Line status after receipt", "derivation",
     "line_status = 'returned' if accepted_qty = 0 else 'delivered'", "system_enforced", "close_delivery",
     "customer_order_line", EVENTS_EV),
    ("order_delivered_when_lines_closed", "Order delivered when its lines are closed", "derivation",
     "customer_orders.order_status = 'delivered' when every line is delivered, returned or cancelled",
     "system_enforced", "close_delivery", "customer_order", EVENTS_EV),
    ("log_every_decision", "Every decision is logged", "constraint",
     "process_events row (step = 'receive_and_verify_by_customer') per decision, exception and control result, "
     "with decided_by and reason", "system_enforced", "close_delivery", "process_event", RULES_EV),
]
for slug, name, rtype, expr, enf, act, concept, evs in RULES:
    ent("BusinessRule", slug, name, f"{name}: {expr}.", {"rule_type": rtype, "expression": expr,
                                                         "enforcement": enf}, ev=evs)
    rel("applied_in", slug, act, ev=evs)
    rel("constrains", slug, concept, ev=evs)

RISKS = [
    ("unclaimed_transit_damage", "Transit damage not claimed", "financial", "high",
     "Damage found at receipt is not claimed from the carrier in time, so the company absorbs the loss."),
    ("duplicate_receipt_posting", "Duplicate receipt posting", "operational", "medium",
     "A second confirmation for the same shipment creates another receipt, return or claim."),
    ("invoice_before_acceptance", "Invoice before acceptance", "financial", "medium",
     "The order is invoiced for quantity the customer rejected, leading to disputes and credit notes."),
    ("wrong_return_quantity", "Wrong return quantity", "operational", "low",
     "Returns do not match what the customer actually rejected, distorting stock and revenue."),
    ("late_damage_notice", "Late damage notice", "compliance", "medium",
     "Damage notice to a sea carrier is given after the notice window, weakening the claim."),
]
for slug, name, cat, sev, desc in RISKS:
    ent("Risk", slug, name, desc, {"risk_category": cat, "severity": sev})
    rel("risk_in", slug, ROOT)

CONTROLS = [
    # slug, name, type, nature, desc, mitigates, owner, implements
    ("duplicate_receipt_check", "Duplicate receipt check", "preventive", "automated",
     "Reject a confirmation for a shipment that already has a receipt.", ["duplicate_receipt_posting"],
     "account_representative", []),
    ("receipt_quantity_reconciliation", "Receipt quantity reconciliation", "preventive", "automated",
     "Accepted plus rejected must equal shipped, line by line.", ["wrong_return_quantity", "invoice_before_acceptance"],
     "account_representative", []),
    ("rejection_review", "Rejection review", "preventive", "manual",
     "A person approves rejected quantities and reasons before returns or claims are written.",
     ["wrong_return_quantity", "invoice_before_acceptance"], "account_representative", []),
    ("damage_claim_at_receipt", "Damage claim raised at receipt", "preventive", "automated",
     "Damage reported at receipt opens the carrier claim in the same run, the same day.",
     ["unclaimed_transit_damage", "late_damage_notice"], "logistics_planner",
     ["hague_visby_damage_notice", "carmack_claim_filing_period"]),
    ("asn_before_delivery_check", "ASN before delivery check", "detective", "automated",
     "Flags carrier deliveries without an advance ship notice sent before arrival.", [], "logistics_planner", []),
]
for slug, name, ctype, nature, desc, mitig, owner, impl in CONTROLS:
    ent("Control", slug, name, desc, {"control_scope": "business", "control_type": ctype, "control_nature": nature,
                                      "frequency": "per_transaction"})
    for r in mitig:
        rel("mitigates", slug, r)
    rel("control_owned_by", slug, owner, raci="accountable")
    for req in impl:
        rel("implements", slug, req, ev=REG_EV, conf="medium")
for ctl, rule in [("duplicate_receipt_check", "one_receipt_per_shipment"),
                  ("receipt_quantity_reconciliation", "receipt_quantity_reconciles"),
                  ("rejection_review", "rejection_requires_review"),
                  ("damage_claim_at_receipt", "damage_claim_amount"),
                  ("asn_before_delivery_check", "asn_before_delivery")]:
    rel("implements", ctl, rule)

# ── F. Systems ─────────────────────────────────────────────────────────────

ent("EnterpriseSystem", "erp_order_management", "ERP order management",
    "System of record for orders, shipments, receipts, returns and carrier claims.",
    {"system_class": "enterprise_application", "system_category": "erp", "ownership_status": "owned",
     "lifecycle_stage": "operate"}, ev=RULES_EV)
ent("EnterpriseSystem", "customer_order_portal", "Customer order portal and EDI gateway",
    "Where customers place orders and send receiving advices (EDI 861) and portal acknowledgements.",
    {"system_class": "enterprise_application", "system_category": "custom", "ownership_status": "owned",
     "lifecycle_stage": "operate"}, conf="medium")
ent("EnterpriseSystem", "enterprise_data_warehouse", "Enterprise data warehouse",
    "Reporting copy of order-to-cash data; computes delivery and quality KPIs.",
    {"system_class": "enterprise_application", "system_category": "data_platform", "ownership_status": "owned",
     "lifecycle_stage": "operate"}, ev=RULES_EV)
for act, system, mode in [("capture_delivery_confirmation", "customer_order_portal", "read"),
                          ("capture_delivery_confirmation", "erp_order_management", "read"),
                          ("validate_delivery_confirmation", "erp_order_management", "read"),
                          ("record_inspection_result", "erp_order_management", "read"),
                          ("raise_customer_return", "erp_order_management", "write"),
                          ("raise_carrier_damage_claim", "erp_order_management", "write"),
                          ("close_delivery", "erp_order_management", "read_write")]:
    rel("supported_by", act, system, access_mode=mode)
for concept in ("shipment", "customer_order", "customer_order_line", "customer_receipt", "customer_return",
                "shipment_error", "carrier", "process_event"):
    rel("system_of_record", "erp_order_management", concept, ev=RULES_EV)

# ── G. Data and content ────────────────────────────────────────────────────

ent("SubjectArea", "order_fulfilment_data", "Order fulfilment", "Orders, shipments and customer receipts.",
    {"domain": "outbound_logistics"}, ev=SCHEMA_EV)
ent("SubjectArea", "returns_and_claims_data", "Returns and claims", "Customer returns and carrier claims.",
    {"domain": "outbound_logistics"}, ev=SCHEMA_EV)
ent("DataStore", "o2c_manufacturing_db", "o2c_manufacturing (PostgreSQL)",
    "Demo database standing in for ERP order management, parts order management, core finance and the data "
    "warehouse; schema public.", {"store_type": "relational_db", "modality": "structured"}, ev=SCHEMA_EV)
rel("store_of", "o2c_manufacturing_db", "erp_order_management", ev=RULES_EV)
rel("store_of", "o2c_manufacturing_db", "enterprise_data_warehouse", ev=RULES_EV)

DATASETS = {
    "shipments": ("shipment", "order_fulfilment_data"),
    "shipment_lines": ("shipment", "order_fulfilment_data"),
    "customer_orders": ("customer_order", "order_fulfilment_data"),
    "customer_order_lines": ("customer_order_line", "order_fulfilment_data"),
    "customer_receipts": ("customer_receipt", "order_fulfilment_data"),
    "customer_returns": ("customer_return", "returns_and_claims_data"),
    "shipment_errors": ("shipment_error", "returns_and_claims_data"),
    "carriers": ("carrier", "returns_and_claims_data"),
    "process_events": ("process_event", "order_fulfilment_data"),
}
for table, (concept, area) in DATASETS.items():
    slug = f"public.{table}"
    ent("Dataset", slug, table, f"Table public.{table}.", {"dataset_kind": "table", "physical_name": slug},
        ev=SCHEMA_EV)
    rel("dataset_in", slug, "o2c_manufacturing_db", ev=SCHEMA_EV)
    rel("in_subject_area", slug, area, ev=SCHEMA_EV)
    rel("represents_concept", slug, concept, ev=SCHEMA_EV,
        **({"role_name": "consolidation_lines"} if table == "shipment_lines" else {}))

for concept, col, _dtype, ttype, _key, _extra in ATTRS:
    table = TABLE_OF[concept]
    slug = f"public.{table}.{col}"
    ent("DataElement", slug, f"{table}.{col}", f"Column {col} of public.{table}.",
        {"physical_name": f"{table}.{col}", "physical_data_type": ttype}, ev=SCHEMA_EV)
    rel("element_of", slug, f"public.{table}", ev=SCHEMA_EV)
    rel("represents_attribute", slug, f"{concept}.{col}", ev=SCHEMA_EV)
for table, col, ttype in [("shipment_lines", "shipped_qty", "INTEGER"), ("customer_returns", "shipment_id", "INTEGER"),
                          ("customer_receipts", "shipment_id", "INTEGER")]:
    slug = f"public.{table}.{col}"
    ent("DataElement", slug, f"{table}.{col}", f"Column {col} of public.{table}.",
        {"physical_name": f"{table}.{col}", "physical_data_type": ttype}, ev=SCHEMA_EV)
    rel("element_of", slug, f"public.{table}", ev=SCHEMA_EV)

for slug, name, role, medium, std, concept, desc in [
        ("proof_of_delivery", "Proof of delivery", "form", "digital_structured", True, "customer_receipt",
         "Carrier's signed confirmation of the delivery time and who received it."),
        ("receiving_advice", "Receiving advice (EDI 861)", "form", "digital_structured", True, "customer_receipt",
         "Customer's report of what it received, accepted and rejected, line by line."),
        ("advance_ship_notice", "Advance ship notice", "correspondence", "digital_structured", True, "shipment",
         "Notice sent to the customer when the shipment departs (shipping_documents.document_type)."),
        ("bill_of_lading", "Bill of lading", "form", "paper", True, "shipment",
         "Carrier's receipt for the goods and contract of carriage.")]:
    ent("DocumentType", slug, name, desc, {"content_role": role, "medium": medium, "is_standardised": std},
        ev=SCHEMA_EV if slug in ("advance_ship_notice", "bill_of_lading") else EVENTS_EV)
    rel("describes_concept", slug, concept)
rel("consumes", "capture_delivery_confirmation", "proof_of_delivery", access_mode="read")
rel("consumes", "capture_delivery_confirmation", "receiving_advice", access_mode="read")
rel("consumes", "record_inspection_result", "advance_ship_notice", access_mode="read")
for act, concept, kind in [("validate_delivery_confirmation", "shipment", "consumes"),
                           ("validate_delivery_confirmation", "customer_receipt", "consumes"),
                           ("record_inspection_result", "shipment", "consumes"),
                           ("review_rejected_items", "customer_receipt", "consumes"),
                           ("raise_customer_return", "customer_return", "produces"),
                           ("raise_carrier_damage_claim", "shipment_error", "produces"),
                           ("close_delivery", "customer_receipt", "produces"),
                           ("close_delivery", "customer_order_line", "produces"),
                           ("close_delivery", "process_event", "produces")]:
    rel(kind, act, concept, access_mode="read" if kind == "consumes" else "write")

# KPIs: measured on the sub-process, the data they use, the dimensions they are cut by
for kpi in ("on_time_delivery_rate", "first_time_acceptance_rate", "transit_damage_claim_rate",
            "receipt_confirmation_lag", "confirmation_straight_through_rate"):
    rel("measured_by", ROOT, kpi, ev=KPI_EV)
for kpi, attr in [("on_time_delivery_rate", "shipment.delivered_at"), ("on_time_delivery_rate", "shipment.promise_date"),
                  ("first_time_acceptance_rate", "customer_receipt.inspection_result"),
                  ("transit_damage_claim_rate", "shipment_error.error_type"),
                  ("transit_damage_claim_rate", "shipment.delivered_at"),
                  ("receipt_confirmation_lag", "customer_receipt.received_at"),
                  ("receipt_confirmation_lag", "shipment.delivered_at"),
                  ("confirmation_straight_through_rate", "process_event.outcome")]:
    rel("kpi_uses", kpi, attr, ev=KPI_EV)
for kpi, attr, dim in [("on_time_delivery_rate", "shipment.carrier_code", "carrier"),
                       ("on_time_delivery_rate", "shipment.transport_arrangement", "transport_arrangement"),
                       ("transit_damage_claim_rate", "shipment.carrier_code", "carrier"),
                       ("first_time_acceptance_rate", "customer_receipt.acknowledged_by", "receiving_site")]:
    rel("analysed_by", kpi, attr, ev=KPI_EV, dimension_role=dim)

# ── H. Provenance ──────────────────────────────────────────────────────────

ent("ProposedType", "claim_against", "claim_against (relationship type)",
    "A claim concept points at the party it is raised against. Proposed as R101 for metamodel v0.3.",
    {"proposal_kind": "relationship_type", "proposed_name": "claim_against"}, conf="medium")
rel("claim_against", "shipment_error", "carrier", conf="medium", role_name="claim_against_carrier",
    source_cardinality="N", target_cardinality="1", via="shipment_errors.shipment_id -> shipments.carrier_code")

SOURCES = [
    ("src_o2c_schema", "O2C demo database schema", "system_catalogue", "system_metadata",
     "test_assets/o2c_postgres/01_schema.sql", "34 tables"),
    ("src_o2c_seed", "O2C demo database seed history", "document", "client_data",
     "test_assets/o2c_postgres/02_seed.sql (generate_seed.py, data as of 2026-12-11 08:00)", "deterministic seed 20261211"),
    ("src_o2c_readme", "O2C demo database README", "document", "client_data",
     "test_assets/o2c_postgres/README.md — Tables, rules enforced as constraints, scenarios", "2026-12"),
    ("src_scor_12", "SCOR 12.0", "external_standard", "industry_standard",
     "ASCM SCOR 12.0, Deliver Stocked Product, sD1.13 Receive and Verify Product by Customer", "12.0"),
    ("src_transport_law", "Carrier liability law", "external_standard", "industry_standard",
     "49 U.S.C. § 14706 (Carmack Amendment); Hague-Visby Rules (1968 Brussels Protocol), Art. III(6)", "current"),
    ("src_authoring_notes", "Authoring notes for this slice", "document", "expert_judgement",
     "build_receive_verify_example.py — activities, roles, risks, controls and the review rule", "0.1.0"),
]
for slug, name, atype, origin, ref, version in SOURCES:
    ent("SourceArtifact", slug, name, f"Source: {ref}.", {"artifact_type": atype, "origin": origin,
                                                          "reference": ref, "source_version": version,
                                                          "captured_at": PREPARED}, ev=())
ent("ExtractionRun", "manual_entry_2026_12_21", "Manual entry, 2026-12-21",
    "Slice written by hand from the sources, generated by build_receive_verify_example.py.",
    {"accelerator": "build_receive_verify_example.py", "method": "manual_entry",
     "started_at": PREPARED, "finished_at": PREPARED, "items_created": 0}, ev=())

EVIDENCE = [
    # slug, source, type, locator, score
    ("ev_schema_tables", "src_o2c_schema", "explicit",
     "CREATE TABLE shipments, shipment_lines, customer_orders, customer_order_lines, customer_receipts, "
     "customer_returns, shipment_errors, carriers, process_events", 0.95),
    ("ev_schema_checks", "src_o2c_schema", "explicit",
     "CHECK constraints on shipment_status, inspection_result, return_reason, error_type, claim_status, "
     "line_status", 0.95),
    ("ev_seed_events", "src_o2c_seed", "explicit",
     "process_events where step = 'receive_and_verify_by_customer': 325 decisions, 15 customer_rejects_items, "
     "4 shipment_error", 0.9),
    ("ev_seed_kpi_baselines", "src_o2c_seed", "inferred",
     "shipments delivered 2025-10-10 to 2026-12-09 (272 carrier deliveries) and their 319 customer_receipts", 0.85),
    ("ev_readme_rules", "src_o2c_readme", "explicit", "Sections 'Tables' and 'rules enforced as constraints'", 0.9),
    ("ev_scor_sd1_13", "src_scor_12", "explicit", "Deliver Stocked Product (sD1), element sD1.13", 0.8),
    ("ev_regulations", "src_transport_law", "inferred", "49 U.S.C. § 14706(e); Hague-Visby Rules Art. III(6)", 0.75),
    ("ev_authoring", "src_authoring_notes", "inferred", "ACTIVITIES, RISKS, CONTROLS and RULES tables", 0.7),
]


# ── Assemble ───────────────────────────────────────────────────────────────

def assemble(schema: dict) -> dict:
    for slug, source, etype, locator, score in EVIDENCE:
        subjects = EVIDENCE_SUBJECTS.pop(slug)
        ent("Evidence", slug, f"Evidence: {locator[:60]}", f"Supports {len(subjects)} records from {source}.",
            {"subjects": subjects, "source_artifact": source, "extraction_run": "manual_entry_2026_12_21",
             "evidence_type": etype, "locator": locator, "confidence_score": score}, ev=())
    assert not EVIDENCE_SUBJECTS, f"evidence used but not defined: {sorted(EVIDENCE_SUBJECTS)}"

    for r in RELATIONSHIPS:
        for end in ("source", "target"):
            slug = r[end]["slug"]
            assert slug in ENTITIES, f"{r['relationship_id']} {end} {slug} does not exist"
            r[end]["entity_type"] = ENTITIES[slug]["entity_type"]
    ENTITIES["manual_entry_2026_12_21"]["attributes"]["items_created"] = len(ENTITIES) + len(RELATIONSHIPS)

    packages = schema["properties"]["entities"]["properties"]
    entities = {pkg: {bucket: [] for bucket in packages[pkg]["properties"]} for pkg in packages}
    for item in ENTITIES.values():
        pkg, bucket = BUCKET_OF[item["entity_type"]]
        entities[pkg][bucket].append(item)
    counts = Counter(item["entity_type"] for item in ENTITIES.values())

    return {
        "_template_info": {
            "template_name": "Enterprise ontology instance", "template_version": "1.1",
            "metamodel_version": "0.2 + proposed v0.3 additions",
            "notes": [
                "Sub-process slice: Receive and verify product by customer (SCOR sD1.13), level 3, with its "
                "level-4 activities. Its parent, Deliver and outbound logistics (level 2), is included for "
                "context only (tag context_parent).",
                "Tables, columns and vocabularies are those of the O2C demo database (test_assets/o2c_postgres); "
                "KPI baselines are measured on its seed history, deliveries 2025-10-10 to 2026-12-09.",
                "Regulatory entries are paraphrased for orientation and are not legal advice.",
                "One relationship type, claim_against (R101), is proposed and marked assertion = proposed.",
                "entity_counts includes Evidence.",
            ],
        },
        "manifest": {
            "slice_id": "o2c_deliver_receive_verify_by_customer_v0_1",
            "slice_name": "Order to Cash: Receive and verify product by customer",
            "description": "The sub-process in which the customer, or the receiving company site, confirms a "
                           "shipment arrived and what it accepted; the confirmation is matched to the shipment, "
                           "rejections are returned, transit damage is claimed from the carrier, and the delivery "
                           "is closed for invoicing.",
            "layer": "industry_pack", "pack_id": PACK, "industry": INDUSTRY, "reference_frameworks": ["scor"],
            "scope": {"root_entity": {"entity_type": "Process", "slug": ROOT}, "root_level": 3, "max_level": 4,
                      "views_included": ["documented", "reference"],
                      "packages_included": ["A", "B", "C", "D", "E", "F", "G", "H"]},
            "submitted_as": "proposal", "prepared_by": AUTHOR, "prepared_at": PREPARED,
            "contents": {"entity_counts": dict(sorted(counts.items())), "relationship_count": len(RELATIONSHIPS)},
        },
        "entities": entities,
        "relationships": RELATIONSHIPS,
    }


# ── Blank template for the same sub-process ────────────────────────────────

def skeleton(node: dict, name: str = ""):
    """The app's ``skeleton_from_schema`` (backend/app/process/templates.py), copied so this runs alone;
    numbers start at the schema's minimum and fixed (const) values are kept, so only the <placeholders>
    are left to replace."""
    kind = node.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), kind[0] if kind else None)
    if "const" in node:
        return node["const"]
    if node.get("enum"):
        return node["enum"][0]
    if kind == "object" or "properties" in node:
        props = node.get("properties") or {}
        if not props and isinstance(node.get("additionalProperties"), dict):
            return {"<term>": "<definition>"}
        out = {k: skeleton(v, k) for k, v in props.items()}
        for key in node.get("required") or []:
            out.setdefault(key, f"<{key.replace('_', ' ')}>")
        return out
    if kind == "array":
        return [skeleton(node.get("items") or {"type": "string"}, name)]
    if kind == "boolean":
        return True
    if kind in ("integer", "number"):
        return node.get("minimum", 0)
    return f"<{node.get('description') or name.replace('_', ' ') or 'value'}>"


def _shape(value) -> object:
    """A value's structure: which keys at every level, and the JSON type of each scalar."""
    if isinstance(value, dict):
        return tuple(sorted((k, _shape(v)) for k, v in value.items()))
    if isinstance(value, list):
        return ("list", tuple(sorted({_shape(i) for i in value if isinstance(i, dict)}, key=repr)))
    if isinstance(value, bool):
        return "boolean"
    return "number" if isinstance(value, (int, float)) else type(value).__name__


def _placeholder(value, node: dict | None, key: str = ""):
    """``value`` with its structure kept and its content replaced by a schema-derived placeholder."""
    node = node or {}
    if isinstance(value, dict):
        props = node.get("properties") or {}
        return {k: _placeholder(v, props.get(k), k) for k, v in value.items()}
    if isinstance(value, list):
        if not value:
            return []
        items = node.get("items") or {}
        dicts = {_shape(i): i for i in value if isinstance(i, dict)}
        if dicts:
            return [_placeholder(i, items, key) for i in dicts.values()]
        return [_placeholder(value[0], items, key)]
    hint = skeleton(node, key) if node else None
    if isinstance(value, bool):
        return hint if isinstance(hint, bool) else True
    if isinstance(value, (int, float)):
        return hint if isinstance(hint, (int, float)) and not isinstance(hint, bool) else 0
    return hint if isinstance(hint, str) else f"<{key.replace('_', ' ') or 'value'}>"


def _examples(items: list[dict], node: dict) -> list[dict]:
    """One placeholder entry per distinct structure among ``items``.

    The app turns an uploaded example into a schema in which a key is required when every entry of a
    list has it, and optional when only some do (``infer_schema``). Showing each structure the filled
    document uses once makes that inferred schema accept exactly the filled document's entries.
    """
    by_shape: dict = {}
    for item in items:
        by_shape.setdefault(_shape(item), item)
    return [_placeholder(item, node) for item in by_shape.values()]


_FIXED_META = {"layer": "industry_pack", "pack_id": PACK, "industry": INDUSTRY, "lifecycle_status": "draft",
               "version_id": "v1", "version": "0.1.0", "change_type": "created"}


def blank(schema: dict, doc: dict) -> dict:
    """The sub-process as a fill-in document, shaped exactly like the filled one.

    Uploaded as a process template it is read as an example (it has no ``$schema``); the schema the
    app infers from it accepts the filled document with no errors and no warnings.
    """
    packages = schema["properties"]["entities"]["properties"]
    entities: dict = {}
    for pkg, pschema in packages.items():
        entities[pkg] = {}
        for bucket, bschema in pschema["properties"].items():
            filled = doc["entities"][pkg][bucket]
            if bucket == "processes":
                # The process tree of this sub-process is fixed: one entry per node, to be described.
                examples = [_placeholder(p, bschema["items"]) for p in filled]
                for ex, src in zip(examples, filled):
                    ex.update({"slug": src["slug"], "uri": src["uri"], "name": src["name"]})
                    ex["attributes"].update({k: src["attributes"][k] for k in ("process_level", "level_label")})
                    ex["attributes"].update({k: src["attributes"][k] for k in ("reference_code",)
                                             if k in src["attributes"]})
                    ex["meta"]["view"] = src["meta"]["view"]
            else:
                examples = _examples(filled, bschema["items"])     # [] for a bucket this slice leaves empty
            for ex in examples:
                etype = filled[0]["entity_type"]
                if bucket != "processes":
                    ex["slug"] = "<lower_snake_case slug, unique in the slice>"
                    ex["uri"] = uri(etype, "<slug>")
                ex["meta"].update({k: v for k, v in _FIXED_META.items() if k in ex["meta"]})
                if "evidence" in ex["meta"]:
                    ex["meta"]["evidence"] = ["<Evidence slug>"]
            entities[pkg][bucket] = examples

    rel_node = schema["properties"]["relationships"]["items"]
    by_shape: dict = {}
    for r in doc["relationships"]:
        by_shape.setdefault(_shape(r), r)
    relationships = []
    for i, src in enumerate(by_shape.values(), 1):
        ex = _placeholder(src, rel_node)
        ex.update({"relationship_id": f"rel_{i:05d}", "relationship_type": src["relationship_type"],
                   "type_id": src["type_id"],
                   "source": {"entity_type": src["source"]["entity_type"], "slug": "<source slug>"},
                   "target": {"entity_type": src["target"]["entity_type"], "slug": "<target slug>"}})
        ex["meta"].update({"layer": "industry_pack", "lifecycle_status": "draft", "version_id": "v1",
                           "change_type": "created", "assertion": src["meta"]["assertion"],
                           "evidence": ["<Evidence slug>"]})
        relationships.append(ex)

    return {
        "_template_info": {
            "template_name": "Enterprise ontology instance", "template_version": "1.1",
            "metamodel_version": "0.2 + proposed v0.3 additions",
            "notes": [
                "Fill-in template for the sub-process Receive and verify product by customer (SCOR sD1.13). "
                "Replace every <placeholder>; the filled example is "
                "test_assets/process_documents/o2c_receive_verify_by_customer_v0_1.json.",
                "The process tree (level 2 parent, level 3 root, SCOR reference, level 4 activities) is set: "
                "describe each node. In every other bucket, each placeholder entry shows one form an entry "
                "takes (for example an attribute with or without a value set); add one entry per real record "
                "in the form that fits. Empty buckets are not used by this sub-process.",
                "A field that appears in every placeholder entry of a bucket is required; one that appears in "
                "only some is optional.",
                "Every entity: uri = onto:<entityType with a lower-case first letter>/<slug>; meta.evidence "
                "lists Evidence slugs (package H) and each Evidence lists the records it supports.",
                "Relationships: one placeholder per form, each with a type that uses it; a known type carries "
                "its metamodel id (child_of R19, flows_to R20, performed_by R27 …); a new type is snake_case "
                "with an id like R101 and assertion = proposed.",
                "Before uploading: manifest.contents.entity_counts and relationship_count must match the data.",
            ],
        },
        "manifest": {
            **{k: doc["manifest"][k] for k in ("slice_id", "slice_name", "description", "layer", "pack_id",
                                               "industry", "reference_frameworks", "scope", "submitted_as")},
            "prepared_by": "<who prepared the slice>",
            "prepared_at": "<ISO-8601 timestamp, e.g. 2026-12-11T12:00:00Z>",
            "contents": {"entity_counts": {t: 0 for t in doc["manifest"]["contents"]["entity_counts"]},
                         "relationship_count": 0},
        },
        "entities": entities,
        "relationships": relationships,
    }


def dumps(value, indent: int = 0, width: int = 110) -> str:
    """JSON with one level per line, except that short objects and lists stay on one line.

    Keeps the document under the app's default 512 KB limit (PROCESS_DOC_MAX_KB) while it stays readable.
    """
    flat = json.dumps(value, ensure_ascii=False)
    if not isinstance(value, (dict, list)) or len(flat) + indent <= width or not value:
        return flat
    pad, inner = " " * indent, " " * (indent + 1)
    if isinstance(value, dict):
        body = ",\n".join(f"{inner}{json.dumps(k)}: {dumps(v, indent + 1, width)}" for k, v in value.items())
        return "{\n" + body + "\n" + pad + "}"
    body = ",\n".join(inner + dumps(v, indent + 1, width) for v in value)
    return "[\n" + body + "\n" + pad + "]"


if __name__ == "__main__":
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    doc = assemble(schema)
    DOC_OUT.write_text(dumps(doc) + "\n", encoding="utf-8")
    BLANK_OUT.write_text(dumps(blank(schema, doc)) + "\n", encoding="utf-8")
    counts = doc["manifest"]["contents"]
    print(f"wrote {DOC_OUT.name}: {DOC_OUT.stat().st_size // 1024} KB, "
          f"{sum(counts['entity_counts'].values())} entities, {counts['relationship_count']} relationships")
    print(f"wrote {BLANK_OUT.name}: {BLANK_OUT.stat().st_size // 1024} KB")
