"""Contract v3 (design §5.4, §10): run(inputs, ports), the v3 static rules,
V1b — the data-literal check — and testing in the runner."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app.synthesis import verifiers
from app.synthesis.profiles import get_profile
from app.synthesis.spec import SynthesisSpec

PORTS = [{"ref": "ERP.fetch_shipment", "effect": "read", "port": "db",
          "input_schema": {"type": "object", "properties": {"shipment_no": {"type": "string"}}},
          "output_schema": {"type": "object", "properties": {"shipment": {"type": ["object", "null"]}}}}]


def _spec(**kw) -> SynthesisSpec:
    base = dict(
        name="check_shipment", description="Report a shipment's status from the ERP.", purpose="activity",
        contract="v3", ports=PORTS,
        parameters={"type": "object", "properties": {"shipment_no": {"type": "string"}},
                    "required": ["shipment_no"]},
        output_schema={"type": "object", "properties": {"status": {"type": "string"}, "found": {"type": "boolean"}},
                       "required": ["found"]},
        examples=[{"input": {"shipment_no": "SHP-1001"}, "output": {"found": True, "status": "shipped"},
                   "provenance": "model"}],
    )
    base.update(kw)
    return SynthesisSpec.from_request(**base)


GOOD = '''
from ports import Ports


def run(inputs: dict, ports: Ports) -> dict:
    """Look the shipment up; data holds whether it exists and its status."""
    shipment_no = inputs.get("shipment_no")
    if not isinstance(shipment_no, str) or not shipment_no:
        return {"status": "error", "error_type": "validation_error", "message": "shipment_no is required"}
    got = ports.db.call("ERP.fetch_shipment", {"shipment_no": shipment_no})
    if not got.ok:
        return got.error_envelope()
    shipment = (got.data or {}).get("shipment")
    if shipment is None:
        return {"status": "success", "data": {"found": False}}
    return {"status": "success", "data": {"found": True, "status": shipment.get("shipment_status")}}
'''

#: The activity the user pasted on 2026-12-21, on the v3 signature: it answers
#: from a table written into the module instead of reading the ERP.
MOCK = '''
_MOCK_DB = {
    "shipments": {
        "SHP-1001": {"shipment_no": "SHP-1001", "order_no": "ORD-5001", "status": "shipped"},
        "SHP-2002": {"shipment_no": "SHP-2002", "order_no": "ORD-6002", "status": "in_transit"},
    }
}


def run(inputs, ports):
    row = _MOCK_DB["shipments"].get(inputs.get("shipment_no"))
    if row is None:
        return {"status": "success", "data": {"found": False}}
    return {"status": "success", "data": {"found": True, "status": row["status"]}}
'''


# ── Spec ──────────────────────────────────────────────────────────────────


def test_v3_spec_drops_secrets_fixtures_and_is_ported():
    spec = _spec(secrets=["ERP_DB_CONNECTION_STRING"], http_fixtures=[{"status": 200, "json": {}}],
                 api_details="https://erp.example.com/api")
    assert spec.v3 and spec.kind == "ported"
    assert spec.secrets == [] and spec.http_fixtures == []
    assert spec.grant == {"ERP.fetch_shipment": "read"}


def test_test_gateway_is_never_stored():
    spec = _spec(test_gateway={"url": "http://x/gateway", "token": "t", "mode": "copy"})
    assert "test_gateway" not in spec.to_dict()
    assert spec.content_hash() == _spec().content_hash()


def test_model_examples_are_inputs_not_expected_outputs():
    plan = get_profile("activity").build_test_plan(_spec(), [])
    example = next(c for c in plan.cases if c.origin == "example")
    assert example.expect == "envelope" and example.expected is None and example.provenance == "model"


def test_approved_examples_are_held_to_their_output():
    spec = _spec(examples=[{"input": {"shipment_no": "SH-1"}, "output": {"found": True},
                            "provenance": "approved"}])
    example = next(c for c in get_profile("activity").build_test_plan(spec, []).cases if c.origin == "example")
    assert example.expect == "success" and example.expected == {"found": True}


# ── V1 / V1b ──────────────────────────────────────────────────────────────


def _static(code, spec=None):
    spec = spec or _spec()
    plan = get_profile("activity").build_test_plan(spec, [])
    return verifiers.verify_static(code, frozenset({"random", "uuid"}), spec=spec, plan=plan)


def test_good_v3_code_passes_static():
    verdict = _static(GOOD)
    assert verdict.ok, verdict.diagnostic


def test_mock_data_module_fails_v1b():
    verdict = _static(MOCK)
    assert not verdict.ok and verdict.stage == "data_literal" and verdict.fault == "code"
    assert "Do not embed data" in verdict.diagnostic
    assert "SHP-1001" in verdict.diagnostic


def test_large_literal_table_fails_even_without_test_values():
    rows = ", ".join(f'{{"k": {i}}}' for i in range(12))
    code = GOOD + f"\n\nTABLE = [{rows}]\n"
    verdict = _static(code)
    assert not verdict.ok and "literal table of 12 records" in verdict.diagnostic


def test_declared_constant_table_is_allowed():
    rows = ", ".join(f'{{"code": "R{i}", "rank": {i}}}' for i in range(12))
    spec = _spec(constants=[{"name": "REASON_CODES", "reason": "the process document's reason-code table"}])
    verdict = _static(GOOD + f"\n\nREASON_CODES = [{rows}]\n", spec)
    assert verdict.ok, verdict.diagnostic


def test_granted_ports_never_called_fails():
    code = '''
def run(inputs, ports):
    return {"status": "success", "data": {"found": False}}
'''
    verdict = _static(code)
    assert not verdict.ok and "never calls a port" in verdict.diagnostic


@pytest.mark.parametrize("code,needle", [
    # The imports are used: an unused one is simply removed by the linter's fix.
    ("import requests\n\ndef run(inputs, ports):\n    return {'r': requests.get('x').text}\n", "requests"),
    ("from urllib import request\n\ndef run(inputs, ports):\n    return {'r': request.urlopen('x').read()}\n",
     "urllib.request"),
    ("def run(**kwargs):\n    return {}\n", "run(inputs: dict, ports: Ports)"),
    ("from datetime import datetime\n\ndef run(inputs, ports):\n    return {'t': datetime.now()}\n",
     "ports.clock"),
    ("def run(inputs, ports):\n    return {'t': ports._transport.token}\n", "reaches into the ports"),
])
def test_v3_static_rules(code, needle):
    verdict = _static(code, _spec(ports=[]))
    assert not verdict.ok and needle in verdict.diagnostic, verdict.diagnostic


def test_v2_code_is_unaffected():
    spec = SynthesisSpec.from_request(name="add_numbers", description="Adds two numbers together.",
                                      purpose="activity", parameters={"a": {"type": "number"}})
    verdict = verifiers.verify_static("def run(**kwargs):\n    return {'status': 'success', 'data': 1}\n",
                                      spec=spec)
    assert verdict.ok, verdict.diagnostic


# ── Testing in the runner ─────────────────────────────────────────────────


class _Gateway(BaseHTTPRequestHandler):
    rows = {"SH-700093": {"shipment_no": "SH-700093", "shipment_status": "in_transit"}}

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        row = self.rows.get(body["args"].get("shipment_no"))
        raw = json.dumps({"status": "success", "data": {"shipment": row}, "provenance": "copy"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


@pytest.fixture()
def gateway_url():
    server = HTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/gateway"
    server.shutdown()


def test_candidate_is_verified_in_the_runner_against_the_copy(gateway_url):
    spec = _spec(examples=[{"input": {"shipment_no": "SH-700093"},
                            "output": {"found": True, "status": "in_transit"}, "provenance": "computed"}],
                 test_gateway={"url": gateway_url, "token": "t", "mode": "copy",
                               "as_of": "2026-12-11T08:00:00Z"})
    profile = get_profile("activity")
    plan = profile.build_test_plan(spec, [])
    verdict = verifiers.verify_candidate(spec, profile, plan, GOOD)
    assert verdict.ok, verdict.diagnostic
    example = next(c for c in verdict.cases if c.origin == "example")
    assert example.ok and example.expected == {"found": True, "status": "in_transit"}


def test_mock_candidate_never_reaches_the_runner(gateway_url):
    spec = _spec(test_gateway={"url": gateway_url, "token": "t", "mode": "copy"})
    profile = get_profile("activity")
    verdict = verifiers.verify_candidate(spec, profile, profile.build_test_plan(spec, []), MOCK)
    assert not verdict.ok and verdict.stage == "data_literal"


def test_v3_writes_are_held_for_a_person():
    spec = _spec(ports=[*PORTS, {"ref": "ERP.record_receipt", "effect": "write"}])
    decision = get_profile("activity").review(spec, verifiers.Verdict(True, "verified"),
                                              get_profile("activity").build_test_plan(spec, []),
                                              auto_approve_enabled=True)
    assert not decision.auto_approve and decision.review_required


def test_v3_prompts_never_mention_credentials_or_recorded_responses():
    from app.synthesis.prompts import common

    spec = _spec(secrets=["ERP_KEY"], http_fixtures=[{"status": 200, "json": {"a": 1}}])
    block = common.spec_block(spec)
    assert "_secrets" not in block and "Sample API response" not in block and "ERP_KEY" not in block
