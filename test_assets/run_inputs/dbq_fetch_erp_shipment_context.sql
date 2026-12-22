-- Replacement SQL for the saved database query dbq_fetch_erp_shipment_context
-- (Receive and verify product by customer workflow, o2c_manufacturing database).
-- Paste it over the query's SQL on the Databases page.
--
-- :shipment_confirmations is the step's list of delivery confirmations, bound as JSON
-- text. Every shipment_no in it is read, at any depth, so a list of confirmations, an
-- object holding one, or a nested list all work.
-- One row per shipment number, in the order given, with the ERP data the workflow's
-- validation needs. An unknown shipment number gives a row with shipment = null and
-- empty lists (the workflow's UNKNOWN_SHIPMENT check).
WITH requested AS (
  SELECT sn.value #>> '{}' AS shipment_no, min(sn.ord) AS ord
  FROM jsonb_path_query(CAST(:shipment_confirmations AS jsonb), '$.**.shipment_no')
       WITH ORDINALITY AS sn(value, ord)
  WHERE jsonb_typeof(sn.value) = 'string'
  GROUP BY 1
)
SELECT r.shipment_no,
       CASE WHEN s.shipment_id IS NULL THEN NULL ELSE json_build_object(
         'shipment_id',               s.shipment_id,
         'shipment_no',               s.shipment_no,
         'plant_code',                s.plant_code,
         'transport_arrangement',     s.transport_arrangement,
         'carrier_code',              s.carrier_code,
         'carrier_mode',              s.carrier_mode,
         'is_international',          s.is_international,
         'promise_date',              s.promise_date,
         'shipment_status',           s.shipment_status,
         'asn_sent_at',               s.asn_sent_at,
         'departed_at',               s.departed_at,
         'delivered_at',              s.delivered_at) END AS shipment,
       COALESCE((SELECT json_agg(json_build_object(
                   'order_id',      sl.order_id,
                   'order_no',      co.order_no,
                   'line_no',       sl.line_no,
                   'item_no',       col.item_no,
                   'shipped_qty',   sl.shipped_qty) ORDER BY co.order_no, sl.line_no)
                 FROM shipment_lines sl
                 JOIN customer_orders co       ON co.order_id = sl.order_id
                 JOIN customer_order_lines col ON col.order_id = sl.order_id AND col.line_no = sl.line_no
                 WHERE sl.shipment_id = s.shipment_id), CAST('[]' AS json)) AS shipment_lines,
       COALESCE((SELECT json_agg(json_build_object(
                   'order_id',      col.order_id,
                   'order_no',      co.order_no,
                   'order_type',    co.order_type,
                   'order_status',  co.order_status,
                   'customer_id',   co.customer_id,
                   'destination_plant_code', co.destination_plant_code,
                   'line_no',       col.line_no,
                   'item_no',       col.item_no,
                   'ordered_qty',   col.ordered_qty,
                   'shipped_qty',   col.shipped_qty,
                   'unit_price',    col.unit_price,
                   'line_status',   col.line_status) ORDER BY co.order_no, col.line_no)
                 FROM customer_order_lines col
                 JOIN customer_orders co ON co.order_id = col.order_id
                 WHERE (col.order_id, col.line_no) IN
                       (SELECT sl.order_id, sl.line_no FROM shipment_lines sl
                        WHERE sl.shipment_id = s.shipment_id)), CAST('[]' AS json)) AS order_lines,
       COALESCE((SELECT json_agg(json_build_object(
                   'receipt_id',        cr.receipt_id,
                   'received_at',       cr.received_at,
                   'acknowledged_by',   cr.acknowledged_by,
                   'inspection_result', cr.inspection_result,
                   'inspection_note',   cr.inspection_note) ORDER BY cr.received_at)
                 FROM customer_receipts cr
                 WHERE cr.shipment_id = s.shipment_id), CAST('[]' AS json)) AS customer_receipts,
       COALESCE((SELECT json_agg(json_build_object(
                   'error_id',     se.error_id,
                   'error_type',   se.error_type,
                   'claim_amount', se.claim_amount,
                   'claim_status', se.claim_status,
                   'reported_at',  se.reported_at) ORDER BY se.reported_at)
                 FROM shipment_errors se
                 WHERE se.shipment_id = s.shipment_id), CAST('[]' AS json)) AS shipment_errors,
       COALESCE((SELECT json_agg(json_build_object(
                   'event_id',    pe.event_id,
                   'step',        pe.step,
                   'event_type',  pe.event_type,
                   'outcome',     pe.outcome,
                   'decided_by',  pe.decided_by,
                   'reason',      pe.reason,
                   'event_at',    pe.event_at) ORDER BY pe.event_at, pe.event_id)
                 FROM process_events pe
                 WHERE pe.shipment_id = s.shipment_id), CAST('[]' AS json)) AS process_events
FROM requested r
LEFT JOIN shipments s ON s.shipment_no = r.shipment_no
ORDER BY r.ord
LIMIT 200
