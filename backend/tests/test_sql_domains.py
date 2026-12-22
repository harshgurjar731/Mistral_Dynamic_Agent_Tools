"""C4 for SQL: constants a statement writes or compares must be values the column allows.

The cases are the ones a build against the O2C database actually produced.
"""
from types import SimpleNamespace

from app.workflow_ir.sql_domains import problems

FIELDS = {
    "shipments": {"shipment_id", "shipment_no", "shipment_status", "departed_at", "delivered_at"},
    "shipment_lines": {"shipment_id", "order_id", "line_no", "shipped_qty"},
    "shipment_errors": {"shipment_id", "error_type", "claim_status", "claim_amount", "reported_at"},
    "customer_order_lines": {"order_id", "line_no", "line_status"},
}
DOMAINS = {
    ("shipments", "shipment_status"): ["planned", "picking", "packed", "loaded", "departed", "in_transit",
                                       "delivered", "closed"],
    ("shipment_errors", "error_type"): ["damaged", "short", "wrong"],
    ("shipment_errors", "claim_status"): ["open", "accepted", "rejected", "settled"],
    ("customer_order_lines", "line_status"): ["open", "shipped", "delivered", "returned", "cancelled"],
}


def check(sql: str) -> list[str]:
    def domain_of(table, field):
        values = DOMAINS.get((table, field))
        if values:
            return {"kind": "enum", "values": values}
        if (table, field) == ("shipment_lines", "shipped_qty"):
            return {"kind": "range", "min": 0, "min_exclusive": True}
        return None

    return problems(sql, "postgres", domain_of, lambda t: FIELDS.get(t, set()))


def test_insert_select_constants_are_checked_by_position():
    out = check("INSERT INTO shipment_errors (shipment_id, error_type, claim_amount, claim_status, reported_at) "
                "SELECT :shipment_id, 'DAMAGED', r.claim_amount, 'CARRIER_CLM', :received_at "
                "FROM jsonb_to_recordset(CAST(:lines AS jsonb)) AS r(claim_amount NUMERIC)")
    assert any("error_type cannot be 'DAMAGED'" in p and "write 'damaged'" in p for p in out)
    assert any("claim_status cannot be 'CARRIER_CLM'" in p for p in out)


def test_each_constant_branch_of_a_case_in_set_is_checked():
    out = check("UPDATE customer_order_lines ol SET line_status = CASE WHEN r.status = 'x' THEN 'RETURNED' "
                "ELSE 'delivered' END FROM jsonb_to_recordset(CAST(:l AS jsonb)) AS r(status VARCHAR) "
                "WHERE ol.order_id = r.order_id")
    assert out == ["customer_order_lines.line_status cannot be 'RETURNED'; it is one of "
                   "open|shipped|delivered|returned|cancelled (values are case-sensitive: write 'returned')"]


def test_a_scalar_subquery_over_a_cte_is_traced_to_its_table():
    out = check("WITH s AS (SELECT shipment_id, shipment_status FROM shipments WHERE shipment_no = :n) "
                "SELECT CASE WHEN (SELECT shipment_status FROM s) NOT IN ('SHIPPED', 'in_transit') "
                "THEN 'NOT_SHIPPED' END AS error_code")
    assert out == ["shipments.shipment_status cannot be 'SHIPPED'; it is one of "
                   "planned|picking|packed|loaded|departed|in_transit|delivered|closed"]


def test_a_cte_column_compared_by_alias_is_traced():
    out = check("WITH s AS (SELECT shipment_status AS st FROM shipments) SELECT 1 FROM s WHERE s.st = 'gone'")
    assert out and out[0].startswith("shipments.shipment_status cannot be 'gone'")


def test_a_computed_side_of_a_comparison_is_no_constant():
    assert check("SELECT 1 FROM shipment_lines sl WHERE COALESCE(:qty, 0) <> sl.shipped_qty") == []


def test_valid_sql_has_no_problems():
    assert check("WITH s AS (SELECT shipment_status FROM shipments WHERE shipment_no = :n) "
                 "UPDATE shipments SET shipment_status = 'delivered', delivered_at = :at "
                 "WHERE shipment_no = :n AND shipment_status IN ('departed', 'in_transit')") == []


def test_no_contract_tells_the_sql_writer_what_the_step_gives():
    from app.layers.workflow.database_layer import _loose_outputs

    cap = SimpleNamespace(inputs=["confirmations"], outputs=["shipment_data", "validation_result"])
    out = _loose_outputs(cap)
    assert out["the step gives"] == ["shipment_data", "validation_result"]
    assert "only a row count is not enough" in out["note"]


def test_writes_inside_data_modifying_ctes_are_checked():
    # Run 2 of the Receive-and-verify build: the default 'damage' is not an error_type.
    out = check("WITH ship AS (SELECT shipment_id FROM shipments WHERE shipment_no = :n), "
                "error_ins AS (INSERT INTO shipment_errors (shipment_id, error_type, claim_status) "
                "SELECT s.shipment_id, COALESCE(CAST(:d AS jsonb) ->> 'error_type', 'damage'), 'open' "
                "FROM ship s RETURNING shipment_id), "
                "upd AS (UPDATE shipments SET shipment_status = 'arrived' WHERE shipment_no = :n "
                "RETURNING shipment_id) SELECT 1")
    assert any("error_type cannot be 'damage'" in p for p in out)
    assert any("shipment_status cannot be 'arrived'" in p for p in out)
    assert not any("claim_status" in p for p in out)
