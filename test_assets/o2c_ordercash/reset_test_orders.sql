-- Test orders for the workflow o2c_order_to_sales_order, on the ORDERCASH database
-- (tables from CustomerOrderMgmt_All_Tables.sql).
--
-- Run it before a test, and again to start over. It deletes and re-creates only its own
-- records: customer TSTBP01, materials and tax codes starting with TST, intakes TST-OI-0001 to 0004,
-- and sales orders of customer TSTBP01. To remove the test data, run only part 1.

BEGIN;

-- 1. Remove earlier test records
DELETE FROM erp.cr_credit_check_log WHERE bp_number = 'TSTBP01';
DELETE FROM erp.sd_order_item WHERE so_number IN (SELECT so_number FROM erp.sd_sales_order WHERE sold_to_bp = 'TSTBP01');
DELETE FROM erp.sd_sales_order WHERE sold_to_bp = 'TSTBP01';
DELETE FROM oms.oms_validation_check WHERE intake_id LIKE 'TST-OI-%';
DELETE FROM oms.oms_order_status_event WHERE intake_id LIKE 'TST-OI-%';
DELETE FROM oms.oms_order_intake_line WHERE intake_id LIKE 'TST-OI-%';
DELETE FROM oms.oms_order_intake WHERE intake_id LIKE 'TST-OI-%';
DELETE FROM erp.atp_stock_snapshot WHERE material LIKE 'TST-%';
DELETE FROM erp.erp_material WHERE material LIKE 'TST-%';
DELETE FROM erp.erp_hsn_gst_rate WHERE hsn_code LIKE 'TST%';
DELETE FROM erp.cr_exposure_snapshot WHERE bp_number = 'TSTBP01';
DELETE FROM erp.erp_customer_sales_area WHERE bp_number = 'TSTBP01';
DELETE FROM erp.erp_business_partner WHERE bp_number = 'TSTBP01';

-- 2. Shared reference rows, added only when missing
INSERT INTO erp.erp_uom (uom, description) VALUES ('NOS', 'Numbers') ON CONFLICT DO NOTHING;
INSERT INTO oms.oms_policy_rule (rule_code, policy_name, rule_text, parameter_value) VALUES
  ('PRICE_CHECK', 'Price tolerance', 'The order price is within 1% of the contract price.', '1'),
  ('ATP', 'Stock check', 'The full quantity is available to promise.', NULL),
  ('CREDIT', 'Credit check', 'The order value is within the available credit and nothing is overdue.', NULL)
ON CONFLICT DO NOTHING;

-- 3. Customer, credit, materials and stock
INSERT INTO erp.erp_business_partner (bp_number, bp_category, bp_grouping, legal_name, search_term, language, created_by, created_on)
VALUES ('TSTBP01', 'Organization', 'TEST', 'Test Pumps Trading Pvt. Ltd.', 'TESTPUMPS', 'EN', 'test_data', '2026-12-01');
INSERT INTO erp.erp_customer_sales_area (bp_number, sales_org, distribution_channel, division, currency, payment_terms,
  incoterms_code, incoterms_place, delivering_plant, shipping_point, tax_classification, order_channel)
VALUES ('TSTBP01', '1000', '10', '00', 'INR', 'NT30', 'DAP', 'Pune', 'P100', 'CH01', '1', 'EMAIL_PDF');
INSERT INTO erp.cr_exposure_snapshot (as_of_date, bp_number, open_orders, open_deliveries, receivables, overdue_items, total_exposure, available_credit)
VALUES ('2026-12-29', 'TSTBP01', 200000.00, 100000.00, 200000.00, 'None', 500000.00, 500000.00);
INSERT INTO erp.erp_hsn_gst_rate (hsn_code, description, gst_rate_pct, valid_from) VALUES
  ('TST84137', 'Test pumps', 18.00, '2026-01-01'), ('TST40169', 'Test seals', 12.00, '2026-01-01');
INSERT INTO erp.erp_material (material, description, material_type, base_uom, hsn_code, material_group) VALUES
  ('TST-PUMP-01', 'Test centrifugal pump', 'FERT', 'NOS', 'TST84137', 'Pumps'),
  ('TST-SEAL-01', 'Test shaft seal', 'FERT', 'NOS', 'TST40169', 'Spares');
INSERT INTO erp.atp_stock_snapshot (snapshot_ts, plant, material, unrestricted_stock, reserved_qty, atp_qty, uom, planned_receipts) VALUES
  ('2026-12-28 06:00', 'P100', 'TST-PUMP-01', 50, 0, 50, 'NOS', 0),   -- older: must not be used
  ('2026-12-29 06:00', 'P100', 'TST-PUMP-01', 12, 2, 10, 'NOS', 0),
  ('2026-12-29 06:00', 'P100', 'TST-SEAL-01', 100, 0, 100, 'NOS', 0);

-- 4. Four order intakes
INSERT INTO oms.oms_order_intake (intake_id, channel, source_reference, sold_to_bp, customer_po_no, po_date, received_at,
  ship_to_bp, requested_delivery_date, po_total_incl_tax, ack_due_at, status) VALUES
  ('TST-OI-0001', 'EMAIL_PDF', 'test data', 'TSTBP01', 'TST-PO-1', '2026-12-28', '2026-12-29 09:00', 'TSTBP01', '2027-01-10', 261651.20, '2026-12-30 09:00', 'Validated'),
  ('TST-OI-0002', 'EMAIL_PDF', 'test data', 'TSTBP01', 'TST-PO-2', '2026-12-28', '2026-12-29 09:05', 'TSTBP01', '2027-01-10',  93455.98, '2026-12-30 09:05', 'Validated'),
  ('TST-OI-0003', 'EMAIL_PDF', 'test data', 'TSTBP01', 'TST-PO-3', '2026-12-28', '2026-12-29 09:10', 'TSTBP01', '2027-01-10', 283200.00, '2026-12-30 09:10', 'Validated'),
  ('TST-OI-0004', 'EMAIL_PDF', 'test data', 'TSTBP01', 'TST-PO-4', '2026-12-28', '2026-12-29 09:15', 'TSTBP01', '2027-01-10', 169611.20, '2026-12-30 09:15', 'Validated');
INSERT INTO oms.oms_order_intake_line (intake_id, line_no, customer_item_code, mapped_material, quantity, uom, po_unit_price, contract_price, price_variance_pct) VALUES
  ('TST-OI-0001', 10, 'C-PUMP', 'TST-PUMP-01',  5, 'NOS', 39600.00, 40000.00, -1.000),  -- exactly 1% below: passes
  ('TST-OI-0001', 20, 'C-SEAL', 'TST-SEAL-01', 20, 'NOS',  1250.50,  1250.50,  0.000),
  ('TST-OI-0002', 10, 'C-PUMP', 'TST-PUMP-01',  2, 'NOS', 39599.99, 40000.00, -1.000),  -- one paisa too low: fails
  ('TST-OI-0003', 10, 'C-PUMP', 'TST-PUMP-01',  3, 'NOS', 40000.00, 40000.00,  0.000),  -- the same material on
  ('TST-OI-0003', 20, 'C-PUMP', 'TST-PUMP-01',  3, 'NOS', 40000.00, 40000.00,  0.000),  -- two lines: add them up
  ('TST-OI-0004', 10, 'C-PUMP', 'TST-PUMP-01',  3, 'NOS', 40000.00, 40000.00,  0.000),
  ('TST-OI-0004', 20, 'C-SEAL', 'TST-SEAL-01', 20, 'NOS',  1250.50,  1250.50,  0.000);

COMMIT;
