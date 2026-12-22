"""S1–S3: a write takes its times and values from the step's input and leaves
numbering to the database. Cases from the Receive-and-verify build (run 5)."""
from app.workflow_ir.sql_semantics import input_field_names, numbered, problems

FIELDS = {
    ("customer_receipts", "receipt_id"): {"name": "receipt_id",
                                          "default": "nextval('customer_receipts_receipt_id_seq'::regclass)"},
    ("customer_returns", "return_id"): {"name": "return_id", "identity": True},
    ("customer_receipts", "inspection_result"): {"name": "inspection_result",
                                                 "domain": {"kind": "enum", "values": ["accepted", "partial"]}},
    ("shipments", "shipment_status"): {"name": "shipment_status",
                                       "domain": {"kind": "enum", "values": ["departed", "delivered"]}},
}
INPUT = {"type": "object", "properties": {"confirmation": {"type": "object", "properties": {
    "received_at": {"type": "string"}, "delivered_at": {"type": "string"}, "acknowledged_by": {"type": "string"},
    "shipment_status": {"type": "string"},
    "lines": {"type": "array", "items": {"type": "object", "properties": {"rejected_qty": {"type": "integer"}}}}}}}}


def check(sql: str) -> list[str]:
    return problems(sql, "postgres", input_fields=input_field_names(INPUT),
                    field_of=lambda t, f: FIELDS.get((t, f), {"name": f}))


def test_input_fields_are_found_at_every_depth():
    assert {"confirmation", "received_at", "acknowledged_by", "rejected_qty"} <= input_field_names(INPUT)


def test_run_5s_write_has_four_problems():
    out = check(
        "UPDATE shipments s SET shipment_status = 'delivered', delivered_at = NOW() FROM r "
        "WHERE s.shipment_no = r.shipment_no; "
        "INSERT INTO customer_receipts (receipt_id, shipment_id, received_at, acknowledged_by, inspection_result) "
        "SELECT (SELECT COALESCE(MAX(receipt_id), 0) FROM customer_receipts) + ROW_NUMBER() OVER (ORDER BY 1), "
        "s.shipment_id, CURRENT_TIMESTAMP, 'customer', 'accepted' FROM r JOIN shipments s ON true")
    assert any(p.startswith("shipments.delivered_at is set to the current time") for p in out)
    assert any(p.startswith("customer_receipts.receipt_id is numbered by the database") for p in out)
    assert any(p.startswith("customer_receipts.received_at is set to the current time") for p in out)
    assert any("acknowledged_by is set to the constant 'customer'" in p for p in out)
    # A status or result written as a constant is the write's job.
    assert not any("shipment_status" in p or "inspection_result" in p for p in out)
    assert len(out) == 4


def test_identity_columns_and_ctes_are_checked():
    out = check("WITH x AS (INSERT INTO customer_returns (return_id, return_qty) VALUES (1, :rejected_qty) "
                "RETURNING return_id) SELECT * FROM x")
    assert out and out[0].startswith("customer_returns.return_id is numbered by the database")


def test_the_input_first_with_a_clock_fallback_is_fine():
    assert check("INSERT INTO customer_receipts (shipment_id, received_at, acknowledged_by) "
                 "VALUES (:id, COALESCE(:received_at, NOW()), :acknowledged_by) RETURNING receipt_id") == []


def test_the_clock_for_a_column_the_input_does_not_carry_is_fine():
    assert check("INSERT INTO customer_receipts (shipment_id, created_at) VALUES (:id, NOW())") == []


def test_numbered():
    assert numbered({"default": "nextval('s'::regclass)"}) and numbered({"identity": True})
    assert not numbered({"default": "now()"}) and not numbered(None)


def test_the_schema_the_sql_writer_sees_marks_generated_columns():
    from app.db_connections.engines import _numbered

    assert _numbered({"default": "nextval('customer_receipts_receipt_id_seq'::regclass)"})
    assert _numbered({"identity": {"start": 1}})
    assert not _numbered({"default": "'open'::character varying"})
