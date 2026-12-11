-- Order to Cash demo database (industrial manufacturing)
-- Stands in for the four systems named in the process knowledge:
--   ERP order management, parts order management, core finance ERP, data warehouse.
-- Everything lives in the public schema of one database (o2c_manufacturing),
-- because a Composer database connection reads one schema.
--
-- Re-runnable: drops and recreates every table it owns. Run it only on the
-- dedicated o2c_manufacturing database.

BEGIN;

DROP TABLE IF EXISTS
  process_events, non_core_ar_submissions, dso_snapshots, ar_aging_snapshots,
  gross_billing_by_period, receipt_applications, cash_receipts, payment_schedules,
  invoice_lines, invoices, freight_invoices, shipment_errors, customer_returns,
  customer_receipts, shipping_documents, shipment_lines, shipments,
  customer_order_lines, customer_orders, finance_entities, aging_buckets, payment_term_lines, payment_terms,
  route_segments, routes, carrier_rate_cards, carriers, inventory_on_hand,
  customer_purchase_orders, customer_item_specifications, items,
  customer_addresses, customers, plants
CASCADE;

-- ---------------------------------------------------------------- master data

CREATE TABLE finance_entities (
  entity_code          VARCHAR(10) PRIMARY KEY,
  entity_name          VARCHAR(100) NOT NULL,
  country              CHAR(2)      NOT NULL,
  currency             CHAR(3)      NOT NULL,
  is_core_processed    BOOLEAN      NOT NULL,          -- in DSO scope; false = submits aging monthly
  ar_tolerance_amount  NUMERIC(14,2) NOT NULL DEFAULT 0 -- non-core submission tolerance
);
COMMENT ON TABLE finance_entities IS 'Finance entities. Core-processed entities are in DSO scope; non-core ones submit monthly aging totals.';

CREATE TABLE plants (
  plant_code           VARCHAR(10) PRIMARY KEY,
  plant_name           VARCHAR(100) NOT NULL,
  plant_type           VARCHAR(20)  NOT NULL CHECK (plant_type IN ('plant','distribution_centre')),
  city                 VARCHAR(60)  NOT NULL,
  country              CHAR(2)      NOT NULL,
  finance_entity_code  VARCHAR(10)  NOT NULL REFERENCES finance_entities,
  is_active            BOOLEAN      NOT NULL DEFAULT TRUE
);
COMMENT ON TABLE plants IS 'Plants and distribution centres orders are assigned to; also internal destinations for inter-unit shipments.';

CREATE TABLE payment_terms (
  term_code            VARCHAR(12) PRIMARY KEY,
  term_name            VARCHAR(80)  NOT NULL,
  is_prepayment        BOOLEAN      NOT NULL DEFAULT FALSE, -- payment before shipment
  discount_pct         NUMERIC(5,2) NOT NULL DEFAULT 0,     -- early-payment discount
  discount_due_days    INTEGER                              -- discount if paid within these days of invoice date
);

CREATE TABLE payment_term_lines (
  term_code            VARCHAR(12) NOT NULL REFERENCES payment_terms,
  line_no              INTEGER     NOT NULL,
  relative_amount_pct  NUMERIC(5,2) NOT NULL,  -- share of the invoice amount
  due_days             INTEGER,                -- due date = invoice date + due_days
  due_day_of_month     INTEGER,                -- or: this day of the month ...
  due_months_forward   INTEGER,                -- ... this many months after the invoice month
  PRIMARY KEY (term_code, line_no)
);

CREATE TABLE customers (
  customer_id          SERIAL PRIMARY KEY,
  customer_no          VARCHAR(20)  NOT NULL,
  source_system        VARCHAR(30)  NOT NULL CHECK (source_system IN ('erp_order_management','parts_order_management')),
  customer_name        VARCHAR(120) NOT NULL,
  customer_type        VARCHAR(20)  NOT NULL CHECK (customer_type IN ('dealer','distributor','oem','end_customer')),
  country              CHAR(2)      NOT NULL,
  payment_term_code    VARCHAR(12)  NOT NULL REFERENCES payment_terms,
  credit_limit         NUMERIC(14,2) NOT NULL,
  is_active            BOOLEAN      NOT NULL DEFAULT TRUE,
  created_at           DATE         NOT NULL,
  UNIQUE (customer_no, source_system)            -- rule: customer key includes source system
);

CREATE TABLE customer_addresses (
  address_id           SERIAL PRIMARY KEY,
  customer_id          INTEGER      NOT NULL REFERENCES customers,
  address_line         VARCHAR(160) NOT NULL,
  city                 VARCHAR(60)  NOT NULL,
  country              CHAR(2)      NOT NULL,
  is_bill_to           BOOLEAN      NOT NULL DEFAULT FALSE,
  is_ship_to           BOOLEAN      NOT NULL DEFAULT FALSE,
  CHECK (is_bill_to OR is_ship_to)               -- rule: an address is bill-to and/or ship-to
);

CREATE TABLE items (
  item_no              VARCHAR(20) PRIMARY KEY,
  description          VARCHAR(160) NOT NULL,
  item_category        VARCHAR(20)  NOT NULL CHECK (item_category IN ('component','genset','kit','spare_part')),
  uom                  VARCHAR(8)   NOT NULL,
  unit_price           NUMERIC(12,2) NOT NULL,
  unit_weight_kg       NUMERIC(10,2) NOT NULL,
  freight_class        VARCHAR(10)  NOT NULL,
  is_stocked           BOOLEAN      NOT NULL DEFAULT TRUE
);

CREATE TABLE customer_item_specifications (
  customer_id          INTEGER      NOT NULL REFERENCES customers,
  customer_item_ref    VARCHAR(30)  NOT NULL,   -- the customer's own part / spec reference
  item_no              VARCHAR(20)  NOT NULL REFERENCES items,
  specification_code   VARCHAR(30)  NOT NULL,
  spec_status          VARCHAR(20)  NOT NULL CHECK (spec_status IN ('active','pending_setup','obsolete')),
  PRIMARY KEY (customer_id, customer_item_ref)
);
COMMENT ON TABLE customer_item_specifications IS 'Customer item to specification map. pending_setup = new specification that sales and marketing must set up.';

CREATE TABLE customer_purchase_orders (
  customer_id          INTEGER      NOT NULL REFERENCES customers,
  customer_po_no       VARCHAR(30)  NOT NULL,
  po_status            VARCHAR(12)  NOT NULL CHECK (po_status IN ('open','closed','cancelled')),
  valid_from           DATE         NOT NULL,
  valid_to             DATE         NOT NULL,
  po_amount_limit      NUMERIC(14,2) NOT NULL,
  PRIMARY KEY (customer_id, customer_po_no)
);
COMMENT ON TABLE customer_purchase_orders IS 'Customer POs. A PO is valid for an order when status = open and the order date is between valid_from and valid_to.';

CREATE TABLE inventory_on_hand (
  plant_code           VARCHAR(10) NOT NULL REFERENCES plants,
  item_no              VARCHAR(20) NOT NULL REFERENCES items,
  on_hand_qty          INTEGER     NOT NULL CHECK (on_hand_qty >= 0),
  reserved_qty         INTEGER     NOT NULL DEFAULT 0 CHECK (reserved_qty >= 0),
  PRIMARY KEY (plant_code, item_no)
);
COMMENT ON TABLE inventory_on_hand IS 'Finished goods per plant. Available quantity = on_hand_qty - reserved_qty.';

CREATE TABLE carriers (
  carrier_code         VARCHAR(10) PRIMARY KEY,
  carrier_name         VARCHAR(100) NOT NULL,
  carrier_type         VARCHAR(30)  NOT NULL CHECK (carrier_type IN ('carrier','freight_forwarder','third_party_logistics')),
  on_time_rate_pct     NUMERIC(5,2) NOT NULL,
  is_active            BOOLEAN      NOT NULL DEFAULT TRUE
);

CREATE TABLE routes (
  route_code           VARCHAR(20) PRIMARY KEY,
  origin_plant_code    VARCHAR(10) NOT NULL REFERENCES plants,
  destination_city     VARCHAR(60) NOT NULL,
  destination_country  CHAR(2)     NOT NULL,
  distance_km          INTEGER     NOT NULL,
  is_international     BOOLEAN     NOT NULL,
  transit_days         INTEGER     NOT NULL
);

CREATE TABLE route_segments (
  route_code           VARCHAR(20) NOT NULL REFERENCES routes,
  segment_no           INTEGER     NOT NULL,
  from_location        VARCHAR(60) NOT NULL,
  to_location          VARCHAR(60) NOT NULL,
  distance_km          INTEGER     NOT NULL,
  transport_mode       VARCHAR(10) NOT NULL CHECK (transport_mode IN ('road','rail','sea','air')),
  is_aggregate_segment BOOLEAN     NOT NULL DEFAULT FALSE, -- one origin-to-destination segment when no detail
  PRIMARY KEY (route_code, segment_no)
);

CREATE TABLE carrier_rate_cards (
  rate_card_id         SERIAL PRIMARY KEY,
  carrier_code         VARCHAR(10) NOT NULL REFERENCES carriers,
  route_code           VARCHAR(20) NOT NULL REFERENCES routes,
  carrier_mode         VARCHAR(10) NOT NULL CHECK (carrier_mode IN ('ftl','ltl','parcel','sea','air')),
  freight_class        VARCHAR(10) NOT NULL,
  rate_per_km          NUMERIC(10,4) NOT NULL,
  rate_per_kg          NUMERIC(10,4) NOT NULL,
  minimum_charge       NUMERIC(12,2) NOT NULL,
  valid_from           DATE        NOT NULL,
  valid_to             DATE        NOT NULL
);
COMMENT ON TABLE carrier_rate_cards IS 'Carrier agreements. Freight = greatest(minimum_charge, distance_km * rate_per_km + weight_kg * rate_per_kg).';

CREATE TABLE aging_buckets (
  bucket_code          VARCHAR(10) PRIMARY KEY,
  bucket_label         VARCHAR(30) NOT NULL,
  days_from            INTEGER     NOT NULL,   -- days past due, inclusive
  days_to              INTEGER,                -- inclusive; NULL = no upper bound
  sort_order           INTEGER     NOT NULL
);

-- ------------------------------------------------------------- order to ship

CREATE TABLE customer_orders (
  order_id             SERIAL PRIMARY KEY,
  order_no             VARCHAR(20) NOT NULL,
  order_type           VARCHAR(20) NOT NULL CHECK (order_type IN ('standard','parts','replenishment')),
  source_channel       VARCHAR(20) NOT NULL CHECK (source_channel IN ('edi','order_portal','engineering_interface','email')),
  customer_id          INTEGER     REFERENCES customers,          -- NULL for inter-unit replenishment
  customer_po_no       VARCHAR(30),
  plant_code           VARCHAR(10) NOT NULL REFERENCES plants,
  order_date           DATE        NOT NULL,
  requested_date       DATE        NOT NULL,
  ship_to_address_id   INTEGER     REFERENCES customer_addresses,
  destination_plant_code VARCHAR(10) REFERENCES plants,           -- inter-unit destination
  transport_arranged_by VARCHAR(10) NOT NULL CHECK (transport_arranged_by IN ('company','customer')),
  shipment_type        VARCHAR(20) NOT NULL CHECK (shipment_type IN ('customer_order','make_to_stock')),
  is_international     BOOLEAN     NOT NULL DEFAULT FALSE,
  payment_term_code    VARCHAR(12) REFERENCES payment_terms,
  currency             CHAR(3)     NOT NULL,
  order_status         VARCHAR(30) NOT NULL CHECK (order_status IN
                         ('received','pending_specification','rejected','released','scheduled',
                          'in_fulfilment','shipped','delivered','invoiced','cancelled')),
  validation_outcome   VARCHAR(20) CHECK (validation_outcome IN ('accept','new_specification','reject')),
  validation_reason    VARCHAR(300),
  manufacturing_started BOOLEAN    NOT NULL DEFAULT FALSE,        -- cancellation allowed only while false
  version_no           INTEGER     NOT NULL DEFAULT 1,            -- +1 on every change
  received_at          TIMESTAMP   NOT NULL,
  entry_completed_at   TIMESTAMP,
  released_at          TIMESTAMP,
  ready_to_ship_at     TIMESTAMP,
  UNIQUE (order_no, order_type)                                   -- rule: order identification
);

CREATE TABLE customer_order_lines (
  order_id             INTEGER     NOT NULL REFERENCES customer_orders,
  line_no              INTEGER     NOT NULL,
  item_no              VARCHAR(20) NOT NULL REFERENCES items,
  customer_item_ref    VARCHAR(30),
  ordered_qty          INTEGER     NOT NULL CHECK (ordered_qty > 0),
  unit_price           NUMERIC(12,2) NOT NULL,
  requested_date       DATE        NOT NULL,
  promise_date         DATE,
  original_promise_date DATE,
  promise_revision_reason VARCHAR(200),                           -- required when promise date changes
  firm_date            DATE,                                      -- set when the plant confirms
  planned_allocation_date DATE,
  reserved_qty         INTEGER     NOT NULL DEFAULT 0,            -- = min(available, ordered)
  planned_make_qty     INTEGER     NOT NULL DEFAULT 0,            -- remainder to manufacture
  buy_due_qty          INTEGER     NOT NULL DEFAULT 0,            -- remainder to purchase
  picked_qty           INTEGER     NOT NULL DEFAULT 0,
  shipped_qty          INTEGER     NOT NULL DEFAULT 0,
  line_status          VARCHAR(20) NOT NULL CHECK (line_status IN
                         ('open','scheduled','reserved','picked','packed','shipped','delivered','returned','invoiced','cancelled')),
  PRIMARY KEY (order_id, line_no),
  CHECK (promise_date IS NULL OR original_promise_date IS NULL
         OR promise_date = original_promise_date OR promise_revision_reason IS NOT NULL)
);

CREATE TABLE shipments (
  shipment_id          SERIAL PRIMARY KEY,
  shipment_no          VARCHAR(20) NOT NULL UNIQUE,
  plant_code           VARCHAR(10) NOT NULL REFERENCES plants,
  transport_arrangement VARCHAR(30) NOT NULL CHECK (transport_arrangement IN ('ship_to_customer','customer_pickup','inter_unit_facility')),
  route_code           VARCHAR(20) REFERENCES routes,
  carrier_code         VARCHAR(10) REFERENCES carriers,
  carrier_mode         VARCHAR(10),
  total_weight_kg      NUMERIC(12,2),
  freight_amount       NUMERIC(12,2),
  freight_po_no        VARCHAR(20),
  is_international     BOOLEAN     NOT NULL DEFAULT FALSE,
  compliance_docs_confirmed BOOLEAN NOT NULL DEFAULT FALSE,       -- must be true before loading an international shipment
  promise_date         DATE,
  shipment_status      VARCHAR(20) NOT NULL CHECK (shipment_status IN
                         ('planned','picking','packed','loaded','departed','in_transit','delivered','closed')),
  asn_sent_at          TIMESTAMP,                                 -- must be before delivered_at
  departed_at          TIMESTAMP,
  delivered_at         TIMESTAMP
);

CREATE TABLE shipment_lines (
  shipment_id          INTEGER NOT NULL REFERENCES shipments,
  order_id             INTEGER NOT NULL,
  line_no              INTEGER NOT NULL,
  shipped_qty          INTEGER NOT NULL CHECK (shipped_qty > 0),
  PRIMARY KEY (shipment_id, order_id, line_no),
  FOREIGN KEY (order_id, line_no) REFERENCES customer_order_lines
);
COMMENT ON TABLE shipment_lines IS 'Consolidation: many order lines go into one shipment.';

CREATE TABLE shipping_documents (
  document_id          SERIAL PRIMARY KEY,
  shipment_id          INTEGER     NOT NULL REFERENCES shipments,
  document_type        VARCHAR(30) NOT NULL CHECK (document_type IN
                         ('pick_list','packing_list','packing_slip','bill_of_lading','advance_ship_notice',
                          'commercial_invoice','certificate_of_origin','export_declaration')),
  document_no          VARCHAR(30) NOT NULL,
  created_at           TIMESTAMP   NOT NULL
);
COMMENT ON TABLE shipping_documents IS 'International shipments need commercial_invoice, certificate_of_origin and export_declaration before loading.';

CREATE TABLE customer_receipts (
  receipt_id           SERIAL PRIMARY KEY,
  shipment_id          INTEGER     NOT NULL REFERENCES shipments,
  received_at          TIMESTAMP   NOT NULL,
  acknowledged_by      VARCHAR(80) NOT NULL,
  inspection_result    VARCHAR(10) NOT NULL CHECK (inspection_result IN ('accepted','rejected','partial')),
  inspection_note      VARCHAR(300)
);

CREATE TABLE customer_returns (
  return_id            SERIAL PRIMARY KEY,
  order_id             INTEGER     NOT NULL,
  line_no              INTEGER     NOT NULL,
  shipment_id          INTEGER     REFERENCES shipments,
  return_qty           INTEGER     NOT NULL CHECK (return_qty > 0),
  return_reason        VARCHAR(30) NOT NULL CHECK (return_reason IN ('failed_inspection','damaged','wrong_item','excess_quantity')),
  created_at           TIMESTAMP   NOT NULL,
  FOREIGN KEY (order_id, line_no) REFERENCES customer_order_lines
);

CREATE TABLE shipment_errors (
  error_id             SERIAL PRIMARY KEY,
  shipment_id          INTEGER     NOT NULL REFERENCES shipments,
  error_type           VARCHAR(10) NOT NULL CHECK (error_type IN ('damaged','short','wrong')),
  claim_amount         NUMERIC(12,2) NOT NULL DEFAULT 0,
  claim_status         VARCHAR(12) NOT NULL CHECK (claim_status IN ('open','accepted','rejected','settled')),
  reported_at          TIMESTAMP   NOT NULL
);

CREATE TABLE freight_invoices (
  freight_invoice_no   VARCHAR(20) PRIMARY KEY,
  carrier_code         VARCHAR(10) NOT NULL REFERENCES carriers,
  shipment_id          INTEGER     NOT NULL REFERENCES shipments,
  invoice_date         DATE        NOT NULL,
  freight_amount       NUMERIC(12,2) NOT NULL,
  compliance_charge    NUMERIC(12,2) NOT NULL DEFAULT 0,
  settlement_status    VARCHAR(12) NOT NULL CHECK (settlement_status IN ('received','matched','disputed','settled'))
);

-- ------------------------------------------------------------ invoice to cash

CREATE TABLE invoices (
  invoice_id           SERIAL PRIMARY KEY,
  invoice_no           VARCHAR(20) NOT NULL UNIQUE,
  order_id             INTEGER     NOT NULL REFERENCES customer_orders,
  customer_id          INTEGER     NOT NULL REFERENCES customers,
  finance_entity_code  VARCHAR(10) NOT NULL REFERENCES finance_entities,
  invoice_date         DATE        NOT NULL,
  currency             CHAR(3)     NOT NULL,
  total_amount         NUMERIC(14,2) NOT NULL,
  payment_term_code    VARCHAR(12) NOT NULL REFERENCES payment_terms,
  invoice_status       VARCHAR(20) NOT NULL CHECK (invoice_status IN ('issued','transferred','scheduled','partially_paid','paid')),
  transferred_to_core_finance_at TIMESTAMP
);

CREATE TABLE invoice_lines (
  invoice_id           INTEGER     NOT NULL REFERENCES invoices,
  line_no              INTEGER     NOT NULL,
  line_type            VARCHAR(10) NOT NULL CHECK (line_type IN ('item','tax','freight')),
  item_no              VARCHAR(20) REFERENCES items,
  quantity             INTEGER,
  amount               NUMERIC(14,2) NOT NULL,
  link_to_line_no      INTEGER,     -- tax lines point to their revenue line; freight lines do not
  PRIMARY KEY (invoice_id, line_no),
  CHECK ((line_type = 'tax' AND link_to_line_no IS NOT NULL)
      OR (line_type <> 'tax' AND link_to_line_no IS NULL))
);

CREATE TABLE payment_schedules (
  invoice_id           INTEGER     NOT NULL REFERENCES invoices,
  instalment_no        INTEGER     NOT NULL,
  due_date             DATE        NOT NULL,
  instalment_amount    NUMERIC(14,2) NOT NULL,
  discount_date        DATE,
  discount_amount      NUMERIC(14,2) NOT NULL DEFAULT 0,
  remaining_amount     NUMERIC(14,2) NOT NULL,     -- open while > 0
  schedule_status      VARCHAR(10) NOT NULL CHECK (schedule_status IN ('open','closed')),
  PRIMARY KEY (invoice_id, instalment_no)
);

CREATE TABLE cash_receipts (
  receipt_no           VARCHAR(20) PRIMARY KEY,
  customer_id          INTEGER     NOT NULL REFERENCES customers,
  receipt_date         DATE        NOT NULL,
  amount               NUMERIC(14,2) NOT NULL,
  currency             CHAR(3)     NOT NULL,
  remittance_reference VARCHAR(60),               -- usually the invoice number
  receipt_status       VARCHAR(12) NOT NULL CHECK (receipt_status IN ('remitted','cleared','reversed')),
  cleared_date         DATE,
  unapplied_amount     NUMERIC(14,2) NOT NULL
);

CREATE TABLE receipt_applications (
  receipt_no           VARCHAR(20) NOT NULL REFERENCES cash_receipts,
  invoice_id           INTEGER     NOT NULL,
  instalment_no        INTEGER     NOT NULL,
  applied_amount       NUMERIC(14,2) NOT NULL,
  discount_taken       NUMERIC(14,2) NOT NULL DEFAULT 0,
  applied_at           TIMESTAMP   NOT NULL,
  PRIMARY KEY (receipt_no, invoice_id, instalment_no),
  FOREIGN KEY (invoice_id, instalment_no) REFERENCES payment_schedules
);

-- ------------------------------------------------------- receivables monitoring

CREATE TABLE gross_billing_by_period (
  entity_code          VARCHAR(10) NOT NULL REFERENCES finance_entities,
  period               CHAR(7)     NOT NULL,       -- YYYY-MM
  period_start         DATE        NOT NULL,
  period_end           DATE        NOT NULL,
  accounting_days      INTEGER     NOT NULL,
  gross_billing        NUMERIC(16,2) NOT NULL,
  ar_outstanding_at_end NUMERIC(16,2) NOT NULL,
  PRIMARY KEY (entity_code, period)
);
COMMENT ON TABLE gross_billing_by_period IS 'Input to DSO countback: from AR outstanding at period end, subtract each prior period''s gross billing (adding its accounting days) until the balance is used up, last period pro rata.';

CREATE TABLE ar_aging_snapshots (
  snapshot_date        DATE        NOT NULL,
  is_month_end         BOOLEAN     NOT NULL,
  entity_code          VARCHAR(10) NOT NULL REFERENCES finance_entities,
  invoice_id           INTEGER     NOT NULL REFERENCES invoices,
  customer_id          INTEGER     NOT NULL REFERENCES customers,
  days_past_due        INTEGER     NOT NULL,
  bucket_code          VARCHAR(10) NOT NULL REFERENCES aging_buckets,
  open_amount          NUMERIC(14,2) NOT NULL,
  PRIMARY KEY (snapshot_date, invoice_id)
);

CREATE TABLE dso_snapshots (
  entity_code          VARCHAR(10) NOT NULL REFERENCES finance_entities,
  period               CHAR(7)     NOT NULL,
  ar_outstanding       NUMERIC(16,2) NOT NULL,
  dso_days             NUMERIC(8,2) NOT NULL,
  periods_counted_back INTEGER     NOT NULL,
  calculated_at        TIMESTAMP   NOT NULL,
  PRIMARY KEY (entity_code, period)
);

CREATE TABLE non_core_ar_submissions (
  submission_id        SERIAL PRIMARY KEY,
  entity_code          VARCHAR(10) NOT NULL REFERENCES finance_entities,
  period               CHAR(7)     NOT NULL,
  bucket_code          VARCHAR(10) NOT NULL REFERENCES aging_buckets,
  entered_amount       NUMERIC(14,2) NOT NULL,
  reference_amount     NUMERIC(14,2) NOT NULL,
  submission_status    VARCHAR(10) NOT NULL CHECK (submission_status IN ('pending','accepted','blocked')),
  status_reason        VARCHAR(200),
  submitted_at         TIMESTAMP   NOT NULL,
  UNIQUE (entity_code, period, bucket_code)
);
COMMENT ON TABLE non_core_ar_submissions IS 'Accept when abs(entered_amount - reference_amount) <= finance_entities.ar_tolerance_amount, otherwise block.';

-- ------------------------------------------------------------------ audit log

CREATE TABLE process_events (
  event_id             SERIAL PRIMARY KEY,
  order_id             INTEGER     REFERENCES customer_orders,
  shipment_id          INTEGER     REFERENCES shipments,
  invoice_id           INTEGER     REFERENCES invoices,
  step                 VARCHAR(60) NOT NULL,
  event_type           VARCHAR(20) NOT NULL CHECK (event_type IN ('milestone','decision','exception','control','note')),
  outcome              VARCHAR(60),
  decided_by           VARCHAR(60),
  reason               VARCHAR(400),
  event_at             TIMESTAMP   NOT NULL
);
COMMENT ON TABLE process_events IS 'Every milestone, decision, exception and control result, with who and why; source of KPI timestamps and run summaries.';

CREATE INDEX ix_orders_status      ON customer_orders (order_status);
CREATE INDEX ix_orders_customer    ON customer_orders (customer_id);
CREATE INDEX ix_invoices_customer  ON invoices (customer_id, invoice_status);
CREATE INDEX ix_schedules_open     ON payment_schedules (schedule_status, due_date);
CREATE INDEX ix_receipts_status    ON cash_receipts (receipt_status);
CREATE INDEX ix_events_order       ON process_events (order_id);

COMMIT;
