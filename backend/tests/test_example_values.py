"""Example data holds only values the database allows (example_values)."""
from app.systems import example_values as ev

ENTITIES = {"O2C": [
    {"name": "shipments", "fields": [
        {"name": "shipment_no", "type": "text"},
        {"name": "shipment_status", "type": "text",
         "domain": {"kind": "enum", "values": ["planned", "departed", "delivered"]}}]},
    {"name": "order_lines", "fields": [
        {"name": "line_status", "type": "text",
         "domain": {"kind": "enum", "values": ["open", "delivered", "returned"]}}]},
    {"name": "customer_returns", "fields": [
        {"name": "return_reason", "type": "text", "domain": {"kind": "enum", "values": ["damaged", "wrong_item"]}}]},
    {"name": "shipment_errors", "fields": [
        {"name": "status", "type": "text", "domain": {"kind": "enum", "values": ["open", "closed"]}}]},
    {"name": "customer_orders", "fields": [
        {"name": "status", "type": "text", "domain": {"kind": "enum", "values": ["new", "delivered"]}}]},
]}
RECORDS = {
    "erp_context": {"schema": {"type": "array", "items": {"type": "object", "properties": {
        "shipment": {"type": "object", "properties": {"shipment_no": {"type": "string"},
                                                      "state": {"type": "string"}}},
        "lines": {"type": "array", "items": {"type": "object", "properties": {
            "line_status": {"type": "string"}, "status": {"type": "string"}}}}}}}},
    "confirmations": {"schema": {"type": "object", "properties": {"lines": {"type": "array", "items": {
        "type": "object", "properties": {"reject_reason": {"type": "string"},
                                         "return_reason": {"type": "string"}}}}}}},
}
TARGETS = {"erp_context": {"produced_by": "fetch", "read_by": [], "connections": ["O2C"]},
           "confirmations": {"produced_by": None, "read_by": ["fetch"], "connections": ["O2C"]}}


def domains():
    return ev.domain_map(RECORDS, TARGETS, sources={"erp_context": {"[].shipment.state": "shipments.shipment_status",
                                                                    "[].lines[].status": "computed: CASE …"}},
                         tables={"fetch": ["shipments", "order_lines"]}, load=lambda c: ENTITIES.get(c))


def test_fields_are_found_by_source_then_by_name():
    d = domains()
    assert d["erp_context"]["[].shipment.state"][0] == "O2C/shipments.shipment_status"
    assert d["erp_context"]["[].lines[].line_status"][0] == "O2C/order_lines.line_status"
    # A computed field is the step's own; a name two tables share with other values is not guessed.
    assert "[].lines[].status" not in d["erp_context"]
    assert d["confirmations"]["lines[].return_reason"][1] == ["damaged", "wrong_item"]
    assert "lines[].reject_reason" not in d["confirmations"]


def test_run_5s_shipped_status_is_caught():
    value = [{"shipment": {"shipment_no": "SH-1", "state": "shipped"},
              "lines": [{"line_status": "open"}, {"line_status": "Delivered"}]}]
    out = ev.problems("erp_context", value, domains())
    assert len(out) == 2
    assert out[0].startswith("erp_context.[0].shipment.state is 'shipped', which O2C/shipments.shipment_status")
    assert "'departed'" in out[0]
    assert "[0].lines[1].line_status" in out[1] and "spells it 'delivered'" in out[1]


def test_allowed_values_and_nulls_pass():
    value = [{"shipment": {"state": "departed"}, "lines": [{"line_status": None}]}]
    assert ev.problems("erp_context", value, domains()) == []
    assert ev.problems("unknown_record", {"x": 1}, domains()) == []


def test_no_catalog_checks_nothing():
    assert ev.domain_map(RECORDS, TARGETS, load=lambda c: None) == {}


def test_values_at_walks_lists():
    assert list(ev.values_at({"a": [{"b": 1}, {"b": 2}]}, "a[].b")) == [("a[0].b", 1), ("a[1].b", 2)]
    assert list(ev.values_at([{"b": 3}], "[].b")) == [("[0].b", 3)]


def test_the_blueprint_layer_sends_a_disallowed_value_back(monkeypatch):
    from types import SimpleNamespace

    from app.config import settings
    from app.layers.workflow import scenario_blueprint_layer as bl

    monkeypatch.setattr(settings, "IR_COMPILER", True, raising=False)
    ctx = SimpleNamespace(metadata={bl._DOMAINS_KEY: domains()})
    assert bl.domain_problems(ctx, "erp_context", [{"shipment": {"state": "shipped"}}])
    assert "ALLOWED VALUES" in bl.allowed_block(ctx) and "'departed'" in bl.allowed_block(ctx)
    monkeypatch.setattr(settings, "IR_COMPILER", False, raising=False)
    assert bl.domain_problems(ctx, "erp_context", [{"shipment": {"state": "shipped"}}]) == []


# ── Run-input keys name real records ───────────────────────────────────────

KEY_ENTITIES = {"O2C": [{"name": "shipments", "primary_key": ["shipment_id"], "unique_keys": [["shipment_no"]],
                         "fields": [{"name": "shipment_id", "type": "integer"},
                                    {"name": "shipment_no", "type": "text"},
                                    {"name": "carrier", "type": "text"}]},
                        {"name": "shipment_lines", "primary_key": ["shipment_id", "line_no"],
                         "fields": [{"name": "line_no", "type": "integer"}]}]}
INPUT = {"payload": {"schema": {"type": "object", "properties": {"confirmations": {"type": "array", "items": {
    "type": "object", "properties": {"shipment_no": {"type": "string"}, "carrier": {"type": "string"},
                                     "lines": {"type": "array", "items": {"type": "object", "properties": {
                                         "line_no": {"type": "integer"}}}}}}}}}}}
KEY_TARGETS = {"payload": {"produced_by": None, "read_by": ["fetch"], "connections": ["O2C"]}}


def keys():
    return ev.key_map(INPUT, KEY_TARGETS, {"payload"}, tables={"fetch": ["shipments", "shipment_lines"]},
                      load=lambda c: KEY_ENTITIES.get(c))


def test_only_one_column_keys_are_record_keys():
    # shipment_no is a unique key; carrier is not a key; line_no is half of a composite key.
    assert keys() == {"payload": {"confirmations[].shipment_no": ("O2C", "shipments", "shipment_no")}}


def test_a_run_input_naming_no_record_is_sent_back_with_real_values():
    value = {"confirmations": [{"shipment_no": "SH-700093"}, {"shipment_no": "SHP-1001"}]}
    real = {"SH-700093", "SH-700019"}
    exists = lambda conn, table, column, v: v in real  # noqa: E731
    samples = {"payload": {"confirmations[].shipment_no": ["SH-700093", "SH-700019"]}}
    out = ev.missing_keys("payload", value, keys(), set(), exists, samples)
    assert len(out) == 1 and "confirmations[1].shipment_no is 'SHP-1001'" in out[0]
    assert "'SH-700019'" in out[0]
    # A run that means the record not to be there says so.
    assert ev.missing_keys("payload", value, keys(), {"payload.confirmations[].shipment_no"}, exists) == []


def test_key_samples_leave_out_masked_values():
    def find(conn, table, limit, masked_values):
        masked_values.add("h:1234")
        return [{"shipment_no": "SH-1"}, {"shipment_no": "h:1234"}, {"shipment_no": "SH-1"}, {"shipment_no": None}]

    assert ev.key_samples(keys(), find=find) == {"payload": {"confirmations[].shipment_no": ["SH-1"]}}


def test_the_blueprint_drops_a_run_whose_input_names_no_record(monkeypatch):
    from types import SimpleNamespace

    from app.config import settings
    from app.layers.workflow import scenario_blueprint_layer as bl

    monkeypatch.setattr(settings, "IR_COMPILER", True, raising=False)
    ctx = SimpleNamespace(metadata={bl._KEYS_KEY: (keys(), {}),
                                    "_example_key_cache": {}})
    monkeypatch.setattr(ev, "live_exists", lambda cache: (lambda c, t, col, v: v == "SH-1"))
    assert bl.key_problems(ctx, "payload", {"confirmations": [{"shipment_no": "SH-9"}]})
    assert not bl.key_problems(ctx, "payload", {"confirmations": [{"shipment_no": "SH-1"}]})
    assert "REAL RECORDS" not in bl.real_block(ctx)      # no samples: nothing to show
    ctx.metadata[bl._KEYS_KEY] = (keys(), {"payload": {"confirmations[].shipment_no": ["SH-1"]}})
    assert "confirmations[].shipment_no (shipments.shipment_no): 'SH-1'" in bl.real_block(ctx)
