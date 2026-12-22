"""Runner tests: process isolation, the ports SDK and the network guard.

Run from ``runner/``: ``python -m pytest tests``. Docker isolation is tested
only where Docker is installed.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from service import execution  # noqa: E402


class _FakeGateway(BaseHTTPRequestHandler):
    calls: list = []
    rows = {"SH-1": {"shipment_no": "SH-1", "shipment_status": "in_transit"}}

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length))
        type(self).calls.append({"path": self.path, "auth": self.headers.get("Authorization"), **body})
        if self.headers.get("Authorization") != "Bearer good-token":
            payload = {"status": "error", "error_type": "auth_error", "message": "bad token"}
        elif body["ref"] == "ERP.fetch_shipment":
            row = self.rows.get(body["args"].get("shipment_no"))
            payload = {"status": "success", "data": {"shipment": row}, "provenance": "copy"}
        else:
            payload = {"status": "success", "data": {"rows_affected": 1}, "provenance": "copy"}
        raw = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture()
def gateway():
    _FakeGateway.calls = []
    server = HTTPServer(("127.0.0.1", 0), _FakeGateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/gateway"
    server.shutdown()


GRANT = {"ERP.fetch_shipment": "read", "ERP.record_receipt": "write"}

READ_SHIPMENT = '''
from ports import Ports

def run(inputs, ports):
    got = ports.db.call("ERP.fetch_shipment", {"shipment_no": inputs["shipment_no"]})
    if not got.ok:
        return got.error_envelope()
    return {"status": "success", "data": {"status": got.data["shipment"]["shipment_status"],
                                          "checked_at": ports.clock.now_iso()}}
'''


def _request(source, cases, gateway_url=None, token="good-token", grant=GRANT, mode="copy", **extra):
    return {"source": source, "cases": cases, "grant": grant, "mode": mode,
            "gateway": {"url": gateway_url, "token": token} if gateway_url else None,
            "as_of": "2026-12-11T08:00:00Z", "seed": "s1", **extra}


def _options(**kw):
    return execution.Options(isolation="process", timeout_seconds=kw.pop("timeout_seconds", 20), **kw)


def test_v3_reads_through_ports_with_frozen_clock(gateway):
    result = execution.run_request(_request(READ_SHIPMENT, [{"id": "a", "inputs": {"shipment_no": "SH-1"}}],
                                            gateway), _options())
    assert result["phase"] == "cases", result
    assert result["contract"] == "v3"
    entry = result["results"][0]
    assert entry["result"] == {"status": "success",
                               "data": {"status": "in_transit", "checked_at": "2026-12-11T08:00:00Z"}}
    assert entry["provenance"] == "copy"
    assert entry["ports_calls"][0]["ref"] == "ERP.fetch_shipment"
    assert _FakeGateway.calls[0]["path"] == "/gateway/v1/invoke"
    assert _FakeGateway.calls[0]["auth"] == "Bearer good-token"


def test_ref_outside_grant_is_refused_without_a_call(gateway):
    source = '''
def run(inputs, ports):
    r = ports.db.call("ERP.delete_everything", {})
    return {"status": "error", "error_type": r.error_type, "message": r.message}
'''
    result = execution.run_request(_request(source, [{"id": "a", "inputs": {}}], gateway), _options())
    assert result["results"][0]["result"]["error_type"] == "not_permitted"
    assert _FakeGateway.calls == []


def test_repeated_write_without_item_key_raises(gateway):
    source = '''
def run(inputs, ports):
    for line in inputs["lines"]:
        ports.db.call("ERP.record_receipt", {"line": line})
    return {"status": "success", "data": {}}
'''
    result = execution.run_request(_request(source, [{"id": "a", "inputs": {"lines": [1, 2]}}], gateway),
                                   _options())
    entry = result["results"][0]
    assert entry["raised"] and entry["port_usage_error"]
    assert "item_key" in entry["exception"]


def test_repeated_write_with_item_keys_is_fine(gateway):
    source = '''
def run(inputs, ports):
    for line in inputs["lines"]:
        ports.db.call("ERP.record_receipt", {"line": line}, item_key=str(line))
    return {"status": "success", "data": {"n": len(inputs["lines"])}}
'''
    result = execution.run_request(_request(source, [{"id": "a", "inputs": {"lines": [1, 2]}}], gateway),
                                   _options())
    assert result["results"][0]["result"]["data"] == {"n": 2}
    assert [c["item_key"] for c in _FakeGateway.calls] == ["1", "2"]


def test_code_cannot_open_a_socket(gateway):
    source = '''
import socket

def run(inputs, ports):
    s = socket.create_connection(("1.1.1.1", 80), timeout=2)
    return {"status": "success", "data": {"connected": True}}
'''
    result = execution.run_request(_request(source, [{"id": "a", "inputs": {}}], gateway), _options())
    entry = result["results"][0]
    assert entry["raised"], entry
    assert "network access is blocked" in entry["exception"]


def test_code_cannot_reach_the_metadata_address_or_dns(gateway):
    source = '''
import socket, urllib.request

def run(inputs, ports):
    out = {}
    for name, target in (("meta", "http://169.254.169.254/latest"), ("dns", "http://example.com/")):
        try:
            urllib.request.urlopen(target, timeout=2)
            out[name] = "reached"
        except OSError as e:
            out[name] = str(e)
    return {"status": "success", "data": out}
'''
    result = execution.run_request(_request(source, [{"id": "a", "inputs": {}}], gateway), _options())
    data = result["results"][0]["result"]["data"]
    assert "blocked" in data["meta"] and "blocked" in data["dns"], data


def test_legacy_contract_gets_no_gateway_and_no_network(gateway):
    source = '''
import socket

def run(**kwargs):
    try:
        socket.create_connection(("127.0.0.1", int(kwargs["port"])), timeout=2)
        return {"status": "success", "data": {"reached": True}}
    except OSError as e:
        return {"status": "success", "data": {"reached": False, "why": str(e)}}
'''
    port = gateway.split(":")[2].split("/")[0]
    result = execution.run_request(_request(source, [{"id": "a", "inputs": {"port": port}}], gateway),
                                   _options())
    assert result["contract"] == "v2"
    assert result["results"][0]["result"]["data"]["reached"] is False   # not even the gateway


def test_timeout_names_the_case(gateway):
    source = '''
def run(inputs, ports):
    while True:
        pass
'''
    result = execution.run_request(_request(source, [{"id": "spin", "inputs": {}}], gateway),
                                   _options(timeout_seconds=3))
    assert result["phase"] == "timeout" and result["hung_case"] == "spin"


def test_import_error_is_the_modules(gateway):
    result = execution.run_request(_request("def run(:\n", [{"id": "a", "inputs": {}}], gateway), _options())
    assert result["phase"] == "import" and "SyntaxError" in result["error"]


def test_execute_one_sets_provenance_and_strips_the_codes_claim(gateway):
    source = '''
def run(inputs, ports):
    ports.db.call("ERP.fetch_shipment", {"shipment_no": "SH-1"})
    return {"status": "success", "data": {}, "provenance": "live"}
'''
    out = execution.execute_one({**_request(source, [], gateway), "inputs": {}}, _options())
    assert out["envelope"]["provenance"] == "copy"     # the runner's, not the code's
    assert out["isolation"] == "process"


def test_execute_one_reports_a_crash_as_an_envelope(gateway):
    out = execution.execute_one({**_request("def run(inputs, ports):\n    1/0\n", [], gateway), "inputs": {}},
                                _options())
    assert out["envelope"]["error_type"] == "runtime_crash"
    assert "ZeroDivisionError" in out["envelope"]["detail"]


def test_determinism_repeat(gateway):
    source = '''
def run(inputs, ports):
    return {"status": "success", "data": {"x": ports.random.random()}}
'''
    result = execution.run_request(_request(source, [{"id": "a", "inputs": {}, "repeat": True}], gateway),
                                   _options())
    assert result["results"][0]["repeat_equal"] is True   # seeded per run and case


@pytest.mark.skipif(shutil.which("docker") is None, reason="Docker is not installed")
def test_docker_isolation_is_available_or_explains():
    ok, why = execution.available(execution.Options(isolation="docker"))
    assert ok or why


# ── Phase 7: hosted isolation ─────────────────────────────────────────────


def test_the_service_refuses_process_isolation_unless_allowed():
    options = execution.Options.from_env({"RUNNER_ISOLATION": "process"})
    ok, why = execution.available(options)
    assert not ok and "RUNNER_ALLOW_PROCESS_ISOLATION" in why
    out = execution.run_request({"source": "def run(inputs, ports):\n    return {}\n"}, options)
    assert out["phase"] == "runner" and not out["ok"]
    allowed = execution.Options.from_env({"RUNNER_ISOLATION": "process", "RUNNER_ALLOW_PROCESS_ISOLATION": "1"})
    assert execution.available(allowed) == (True, "")


def test_firecracker_runs_docker_with_its_microvm_runtime():
    options = execution.Options.from_env({"RUNNER_ISOLATION": "firecracker",
                                          "RUNNER_FIRECRACKER_RUNTIME": "kata-fc"})
    cmd, workdir = execution._command(options)
    assert workdir is None and cmd[cmd.index("--runtime") + 1] == "kata-fc"
    assert "--network" in cmd and "--read-only" in cmd and "ALL" in cmd
    gvisor, _ = execution._command(execution.Options(isolation="gvisor"))
    assert gvisor[gvisor.index("--runtime") + 1] == "runsc"
    plain, _ = execution._command(execution.Options(isolation="docker"))
    assert "--runtime" not in plain


def test_health_reports_the_isolation_and_whether_process_is_allowed(monkeypatch):
    import asyncio

    from service import main

    monkeypatch.setenv("RUNNER_ISOLATION", "process")
    monkeypatch.delenv("RUNNER_ALLOW_PROCESS_ISOLATION", raising=False)
    health = asyncio.run(main.health())
    assert health["status"] == "unavailable" and health["isolation"] == "process"
    assert health["allow_process"] is False and "firecracker" in health["isolations"]
