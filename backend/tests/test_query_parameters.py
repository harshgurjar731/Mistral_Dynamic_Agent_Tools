"""Saved database queries: reading parameter values from a step's arguments."""

import json

from app.db_connections import queries


def _q(sql, param_map=None):
    return {"sql": sql, "param_map": param_map or {}}


def test_a_path_reads_through_a_step_output_kept_as_json_text():
    # The engine keeps a step's output as JSON text; {{step_x_output}} passes that text.
    args = {"parsed": json.dumps({"confirmations": [{"shipment_no": "SH-1"}]})}
    params = queries.parameters_from(
        _q("SELECT 1 WHERE x = :shipment_no", {"shipment_no": "parsed.confirmations.0.shipment_no"}),
        args)
    assert params == {"shipment_no": "SH-1"}


def test_a_list_of_objects_is_bound_as_json_text():
    confirmations = [{"shipment_no": "SH-1", "lines": [{"line_no": "1"}]}]
    params = queries.parameters_from(
        _q("SELECT * FROM jsonb_array_elements(CAST(:confs AS jsonb))", {"confs": "parsed.confirmations"}),
        {"parsed": {"confirmations": confirmations}})
    assert isinstance(params["confs"], str) and json.loads(params["confs"]) == confirmations


def test_an_object_is_bound_as_json_text_and_scalars_are_unchanged():
    params = queries.parameters_from(
        _q("SELECT :doc, :ids, :n, :missing"),
        {"doc": {"a": 1}, "ids": ["SH-1", "SH-2"], "n": 3})
    assert json.loads(params["doc"]) == {"a": 1}
    assert params["ids"] == ["SH-1", "SH-2"] and params["n"] == 3 and params["missing"] is None


def test_text_that_is_not_json_is_not_descended_into():
    params = queries.parameters_from(_q("SELECT :v", {"v": "note.text"}), {"note": "{not json"})
    assert params == {"v": None}
