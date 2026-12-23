# Example sub-process: Receive and verify product by customer

A level-3 sub-process of Order to Cash › Deliver and outbound logistics (SCOR **sD1.13**), written
against the *Enterprise ontology instance* template (`enterprise_ontology_instance_v1_1.schema.json`),
plus a workflow prompt that runs it on the O2C demo database (`test_assets/o2c_postgres`).

The customer, or the receiving company site for an inter-unit shipment, confirms that a shipment arrived
and what it accepted. The workflow matches the confirmation to the shipment, records the inspection result,
returns rejected quantity, claims transit damage from the carrier and closes the delivery so that invoicing
can start.

| File | What it is |
|---|---|
| `receive_verify_by_customer.blank.json` | **Template**: the sub-process as a fill-in document, with the same structure as the filled one. Manifest, scope and process tree (L2 parent, L3 root, SCOR reference, 7 L4 activities) are set. Every other bucket it uses has one placeholder entry per form its entries take (for example concept attributes with and without a value set; relationships with each kind of qualifier). A field in every placeholder entry of a bucket is required; one in only some is optional. Buckets it does not use are empty. |
| `../../process_documents/o2c_receive_verify_by_customer_v0_1.json` | **Filled process document**: 244 entities in packages A–H and 364 relationships (all 39 known types plus one proposed, `claim_against` R101), with evidence on every record. 483 KB. |
| `build_receive_verify_example.py` | Writes both files. Edit this, not the JSON. |
| `../../run_inputs/o2c_receive_verify_inputs.json` | Four delivery confirmations for real shipments, with exact expected results |

Checked with the app's own validator (`backend/app/process/validation.py`) and with `jsonschema`
(Draft 2020-12, formats on):

| Document | Template | Result |
|---|---|---|
| filled | `enterprise_ontology_instance_v1_1.schema.json` | Matches the template: 0 errors, 0 warnings |
| filled | `receive_verify_by_customer.blank.json` (uploaded as an example; the app infers a schema from it) | Matches the template: 0 errors, 0 warnings |
| blank | `enterprise_ontology_instance_v1_1.schema.json` | Only the `<placeholder>` strings fail, on their patterns |

The build script also checks what a schema cannot: slugs are unique, every relationship end and evidence id
resolves, every evidence subject exists, and `manifest.contents` matches the data.

## What the document holds

| Package | Contents |
|---|---|
| A | Industry, SCOR 12.0, domains *Order to cash* › *Outbound logistics*, value chain stage *Deliver*, 2 capabilities, 5 KPIs with baselines measured on the seed history: on-time delivery 91.9 % (250/272), first-time acceptance 95.3 % (304/319), transit damage claims 1.47 % (4/272), confirmation lag 3.34 h |
| B | 8 concepts (shipment, order, order line, customer receipt, customer return, shipment error claim, carrier, process event), 31 attributes with the real column types, 7 value sets from the `CHECK` constraints plus the workflow's reason codes |
| C | L2 parent (context only), L3 root `receive_and_verify_by_customer`, SCOR reference view `scor_sd1_13`, 7 L4 activities with flows, 4 decisions, 14 outcomes, 2 triggers, 8 exceptions |
| D | 13 business rules (validation order, derivations, review, claim amount), 5 controls, 5 risks, Carmack Amendment and Hague-Visby notice requirements (paraphrased, not legal advice) |
| E–G | Roles (account representative, logistics planner, warehouse team), 6 carriers, 3 systems, the `o2c_manufacturing` data store, 9 tables, 34 columns, 4 document types |
| H | 6 source artifacts, 1 extraction run, 8 evidence records, 1 proposed relationship type |

## 1. Set up

1. **Load the database**: follow `test_assets/o2c_postgres/README.md` and connect it on the **Databases**
   page with **Access: Read and write**. The run writes rows. To reset afterwards, run `01_schema.sql` and
   `02_seed.sql` again.
2. **Upload the template**: Settings → Process templates → Upload, at the Order to Cash scope (or its
   industry), one of:
   - `enterprise_ontology_instance_v1_1.schema.json`, detected as a schema. It checks the full metamodel:
     fixed entity types, slug and URI patterns, closed vocabularies and relationship type ids. Use this one
     for any ontology slice.
   - `receive_verify_by_customer.blank.json`, detected as an example. The app requires every field that
     appears in all its placeholder entries and checks types only. It suits documents for this
     sub-process.

   The filled document matches either one. A document is checked against the nearest active template
   above the process it is filed under, so make sure the template you uploaded is the active one at that
   scope. Otherwise the built-in process template applies, and an ontology slice fails it.
3. **Upload the document** on the Processes page, under Order to Cash › Deliver and outbound logistics ›
   *Receive and verify product by customer*: `o2c_receive_verify_by_customer_v0_1.json`. At 483 KB it fits
   the default *Max process document size* of 512 KB, so no settings change is needed. Filed under a
   process, it shows one warning, `name_mismatch` ("The document describes 'None'"). The app compares the
   process name with a top-level `process.name`, a field this template does not have.
4. Process knowledge can stay on or off: see the note below.

> **What the planner takes from this document today.** The app validates and stores an ontology instance,
> but the planner's process context (`backend/app/process/context.py`) reads only the app's own document
> sections: `stages`, `controls`, `exceptions`, `risks`, `regulations`, `actors`, `kpis`, `data_entities`
> and the template-v2 blocks. It does not read `entities` or `relationships`, so this slice adds no stages,
> rules or KPIs to a plan. The prompt below therefore states the rules itself. They are the same rules the
> document holds as business rules and decision outcomes.

## 2. Workflow prompt (Workflows → New → AI planner)

```
Build a workflow that records customer delivery confirmations for outbound shipments
(Order to Cash > Deliver and outbound logistics > Receive and verify product by customer).

Input: a list of delivery confirmations. Each has shipment_no, delivered_at, received_at,
acknowledged_by, source, note and lines; each line has order_no, line_no, accepted_qty,
rejected_qty and reject_reason (failed_inspection, damaged, wrong_item or excess_quantity;
null when nothing on the line was rejected).

Shipments, shipment lines, order lines, customer receipts, customer returns, carrier claims
(shipment_errors) and the process event log are in ERP order management.

For each confirmation:
1. Validate it against the shipment. Run the checks in this order; the first that fails
   rejects the confirmation with that reason code, and only an exception event is written:
   UNKNOWN_SHIPMENT (no shipment with this shipment_no); NOT_SHIPPED (shipment_status is
   planned, picking, packed or loaded); DUPLICATE_RECEIPT (status delivered or closed, or a
   customer_receipts row exists for it); TIME_ORDER (unless departed_at <= delivered_at <=
   received_at <= now); QTY_MISMATCH (the lines are not exactly the shipment's
   shipment_lines, or accepted_qty + rejected_qty differs from shipped_qty on a line).
2. For a valid confirmation: inspection_result is accepted when nothing is rejected,
   rejected when nothing is accepted, otherwise partial. on_time is delivered_at's date <=
   the shipment's promise_date; when it is late, add LATE_DELIVERY. Unless the shipment is a
   customer pickup, add ASN_MISSING when asn_sent_at is null or not before delivered_at; this
   is recorded, not blocking.
3. If any quantity was rejected, add ITEMS_REJECTED and stop for the account representative
   to review the rejected quantities and reasons before anything is written.
4. Then write everything below in ONE database step that runs all its statements in one
   transaction (a write set), not in separate or parallel steps:
   - customer_receipts: received_at, acknowledged_by, inspection_result, inspection_note =
     note;
   - customer_returns: one row per rejected line, with return_qty = rejected_qty,
     return_reason = reject_reason and created_at = received_at;
   - shipment_errors, when any rejected line's reason is damaged: one row for the shipment
     with error_type 'damaged', claim_status 'open', reported_at = received_at and
     claim_amount = the sum of rejected_qty x customer_order_lines.unit_price over the
     damaged lines; add CARRIER_CLAIM;
   - shipments: shipment_status 'delivered' and delivered_at;
   - order lines: 'returned' when accepted_qty = 0, otherwise 'delivered'; an order becomes
     'delivered' when every line is delivered, returned or cancelled;
   - process_events, all with step 'receive_and_verify_by_customer' and event_at = received_at.
     event_type only takes milestone, decision, exception, control or note; what happened
     goes in outcome:
       - always one event_type 'decision', outcome 'accepted' when nothing was rejected,
         otherwise 'rejected', decided_by 'customer' ('warehouse_team' for an inter-unit
         shipment);
       - when items were rejected: event_type 'exception', outcome 'customer_rejects_items',
         decided_by 'account_representative', reason like '57 x SP-BELT-FAN failed inspection';
       - when a carrier claim was raised: event_type 'exception', outcome 'shipment_error',
         decided_by 'logistics_planner'.
5. Where a carrier claim was raised, an agent drafts the written damage notice to the
   carrier: shipment number, carrier, damaged items and quantities, claim amount and the
   receiving note.

Return one result per confirmation with shipment_no, decision (recorded or rejected),
reason_codes (for a recorded one in the order ITEMS_REJECTED, CARRIER_CLAIM, LATE_DELIVERY,
ASN_MISSING), inspection_result, on_time, needs_review, returns, carrier_claim and
line_status_after, plus the damage notice where a claim was raised.

Constraints: the input is structured records sent by a system, not text a person wrote:
no input-safety, topic-control or output-moderation steps. ERP order management is the
only system read or written. Validation,
derivations and amounts must be deterministic code or SQL steps; an agent may only draft
the damage notice. Use the database's own table and column names and values.
```

When the planner asks how ERP order management is reached, pick the `o2c_manufacturing` connection.

## 3. Run it

Run with the `confirmations` list from `test_assets/run_inputs/o2c_receive_verify_inputs.json`. The run stops
once, at the review for SH-700019: **Approve** it.

| Confirmation | What it exercises | Decision | Reason codes | Inspection | Writes |
|---|---|---|---|---|---|
| SH-700093 (SO-100253, Deccan Infra Projects, 2 x CMP-CTRL-7) | Clean domestic delivery, 6 days before promise | recorded, on time, no review | none | accepted | receipt; shipment delivered; line and order delivered |
| SH-700019 (RP-500018, Pune to Rotterdam DC by sea, Bluewater) | Inter-unit delivery, 3 of 38 engines damaged | recorded after review | ITEMS_REJECTED, CARRIER_CLAIM | partial | receipt; return 3 x CMP-ENG-4C (damaged); claim against **BLUW** for **22,200.00** (3 x 7,400.00), open; both lines and the order delivered; damage notice drafted |
| SH-700206 (SO-100255, still picking) | Carrier proof of delivery before the shipment left | rejected | NOT_SHIPPED | — | exception event only |
| SH-700151 (SO-100252, delivered 2026-12-08) | The same receiving advice sent twice | rejected | DUPLICATE_RECEIPT | — | exception event only |

### Check the database afterwards

```sql
SELECT s.shipment_no, s.shipment_status, s.delivered_at, r.inspection_result
FROM shipments s LEFT JOIN customer_receipts r USING (shipment_id)
WHERE s.shipment_no IN ('SH-700093', 'SH-700019', 'SH-700206', 'SH-700151')
ORDER BY 1;
-- SH-700019  delivered  2026-12-10 09:30  partial
-- SH-700093  delivered  2026-12-10 14:20  accepted
-- SH-700151  delivered  2026-12-08 04:10  accepted   (unchanged, still one receipt)
-- SH-700206  picking    NULL              NULL

SELECT shipment_id, error_type, claim_amount, claim_status FROM shipment_errors WHERE error_id > 4;
-- 19  damaged  22200.00  open

SELECT order_id, line_no, return_qty, return_reason FROM customer_returns WHERE return_id > 15;
-- 327  2  3  damaged

SELECT order_no, order_status FROM customer_orders
WHERE order_no IN ('SO-100253', 'RP-500018', 'SO-100255') ORDER BY 1;
-- RP-500018  delivered
-- SO-100253  delivered
-- SO-100255  in_fulfilment
```

## 4. What to check

- **The rules reached the plan**: the validation step checks in the stated order and uses the reason codes;
  the claim amount is rejected quantity x unit price; the review comes before any write.
- **Determinism**: validation, derivations and writes are code or SQL steps. The only agent drafts the
  damage notice, and only for SH-700019.
- **Nothing written for rejected confirmations**: SH-700206 is still `picking`; SH-700151 still has one receipt.
- **The document**: the Processes page shows it as matching the template with no errors or warnings, filed
  under the sub-process.
