-- Run input for the "Receive and verify product by customer" workflow, built from the
-- o2c_manufacturing database (test_assets/o2c_postgres).
--
-- One delivery confirmation for each shipment that has left the plant and has no customer
-- receipt yet. Each line is the shipment line as shipped: everything accepted, nothing
-- rejected. So every confirmation passes the workflow's checks:
--   * status departed or in_transit (not NOT_SHIPPED), no customer_receipts row (not
--     DUPLICATE_RECEIPT);
--   * departed_at <= delivered_at <= received_at <= as_of (TIME_ORDER);
--   * the lines are exactly shipment_lines with accepted_qty = shipped_qty (QTY_MISMATCH).
-- Times end in Z: the database server runs in UTC (SHOW timezone), so its clock and
-- LOCALTIMESTAMP are UTC.
-- delivered_at is departure plus the route's transit days, but no later than two hours
-- before as_of. received_at is 45 minutes after delivery, but no later than as_of.
--
-- Parameters (first CTE):
--   as_of           the time the confirmations are taken at: LOCALTIMESTAMP, or
--                   TIMESTAMP '2026-12-11 08:00:00' for the seed data's "now".
--   only_shipments  NULL for every eligible shipment, or e.g. ARRAY['SH-700093'].
--
-- Output: one row, one column (run_input) holding the JSON document.

WITH params AS (
  SELECT LOCALTIMESTAMP(0)  AS as_of,
         NULL::text[]       AS only_shipments
),
eligible AS (
  SELECT s.shipment_id,
         s.shipment_no,
         s.transport_arrangement,
         p.as_of,
         -- LEAST ignores NULL, so a shipment without a route takes the capped time
         LEAST(s.departed_at + rt.transit_days * INTERVAL '1 day',
               GREATEST(s.departed_at, p.as_of - INTERVAL '2 hours')) AS delivered_at
  FROM shipments s
  CROSS JOIN params p
  LEFT JOIN routes rt ON rt.route_code = s.route_code
  WHERE s.shipment_status IN ('departed', 'in_transit')
    AND s.departed_at IS NOT NULL
    AND s.departed_at <= p.as_of
    AND NOT EXISTS (SELECT 1 FROM customer_receipts cr WHERE cr.shipment_id = s.shipment_id)
    AND (p.only_shipments IS NULL OR s.shipment_no = ANY (p.only_shipments))
),
confirmations AS (
  SELECT e.shipment_no,
         json_build_object(
           'shipment_no',     e.shipment_no,
           'delivered_at',    to_char(e.delivered_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
           'received_at',     to_char(LEAST(e.delivered_at + INTERVAL '45 minutes', e.as_of),
                                      'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
           'acknowledged_by', left(COALESCE(
                                CASE WHEN e.transport_arrangement = 'inter_unit_facility'
                                     THEN dp.plant_name || ' goods-in'
                                     ELSE c.customer_name || COALESCE(' - ' || a.city, '') || ' stores'
                                END, 'Customer receiving dock'), 80),
           'source',          CASE WHEN e.transport_arrangement = 'inter_unit_facility' THEN 'receiving_site'
                                   WHEN o.source_channel = 'edi'                      THEN 'edi_861'
                                   ELSE 'customer_portal'
                              END,
           'note',            'Received in full; no damage found',
           'lines',           (SELECT json_agg(json_build_object(
                                        'order_no',      lo.order_no,
                                        'line_no',       sl.line_no::text,  -- the workflow's input schema takes text
                                        'accepted_qty',  sl.shipped_qty,
                                        'rejected_qty',  0,
                                        'reject_reason', NULL)
                                      ORDER BY lo.order_no, sl.line_no)
                               FROM shipment_lines sl
                               JOIN customer_orders lo ON lo.order_id = sl.order_id
                               WHERE sl.shipment_id = e.shipment_id)
         ) AS confirmation
  FROM eligible e
  -- who acknowledges and through which channel: the shipment's first order
  CROSS JOIN LATERAL (
    SELECT co.*
    FROM shipment_lines sl
    JOIN customer_orders co ON co.order_id = sl.order_id
    WHERE sl.shipment_id = e.shipment_id
    ORDER BY co.order_no
    LIMIT 1
  ) o
  LEFT JOIN customers c          ON c.customer_id = o.customer_id
  LEFT JOIN customer_addresses a ON a.address_id = o.ship_to_address_id
  LEFT JOIN plants dp            ON dp.plant_code = o.destination_plant_code
)
SELECT json_build_object(
         'raw_user_request', json_build_object(
           'request_text',
           CASE count(*)
             WHEN 0 THEN 'No shipments are waiting for a customer delivery confirmation.'
             WHEN 1 THEN 'Please record the customer delivery confirmation for shipment '
                         || min(shipment_no) || '.'
             ELSE 'Please record the customer delivery confirmations for shipments '
                  || array_to_string((array_agg(shipment_no ORDER BY shipment_no))[1:count(*) - 1], ', ')
                  || ' and ' || max(shipment_no) || '.'
           END),
         'delivery_confirmations_payload', json_build_object(
           'confirmations',
           COALESCE(json_agg(confirmation ORDER BY shipment_no), '[]'::json))
       ) AS run_input
FROM confirmations;
