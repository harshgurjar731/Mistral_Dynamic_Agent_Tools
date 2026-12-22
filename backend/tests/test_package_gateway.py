"""Deployment packages carry API connections, and run old-style code in the runner."""

import json

from app import runner_client
from app.gateway import connections, operations
from app.gateway import portable as gateway_portable
from app.services import bundled_tools
from tests.test_gateway_http import platform  # noqa: F401 — fixture


def test_gateway_seed_round_trips_with_versions_and_no_secret(platform):  # noqa: F811
    connections.save(name="crm api", adapter="http", config={"base_url": "https://crm.example.com"},
                     auth={"kind": "bearer"}, secret_name="CRM_API_TOKEN", access="read_write")
    operations.register_operation("CRM_API", {"name": "get_customer", "effect": "read",
                                              "definition": {"method": "GET", "path": "/c/{id}"},
                                              "input_schema": {"type": "object"}})
    # A second change gives version 2: a step pinned to it must find 2 in the package.
    operations.register_operation("CRM_API", {"name": "get_customer", "effect": "read",
                                              "definition": {"method": "GET", "path": "/customers/{id}"},
                                              "input_schema": {"type": "object"}})
    definition = {"steps": [{"id": "s", "type": "tool", "config": {"operation": "CRM_API.get_customer"}}]}
    seed = gateway_portable.export(gateway_portable.refs_in_definition(definition))
    assert [c["name"] for c in seed["connections"]] == ["CRM_API"]
    assert seed["connections"][0]["secret_name"] == "CRM_API_TOKEN"
    assert "token" not in json.dumps(seed).lower().replace("crm_api_token", "")
    assert seed["operations"][0]["version"] == 2
    assert gateway_portable.secret_names(seed) == ["CRM_API_TOKEN"]

    connections.delete("CRM_API")
    from app.gateway.models import GatewayOperation

    db = operations.SessionLocal()
    db.query(GatewayOperation).delete()
    db.commit()
    db.close()
    gateway_portable.import_seed(seed)
    op = operations.resolve("CRM_API.get_customer")
    assert op.version == 2 and op.definition["path"] == "/customers/{id}"
    assert connections.get("CRM_API").secret_name == "CRM_API_TOKEN"


def test_a_missing_operation_stops_the_package(platform):  # noqa: F811
    import pytest

    with pytest.raises(LookupError, match="NOPE.op"):
        gateway_portable.export({"NOPE.op"})


V2_NET = '''
import socket

def run(host=None, **kwargs):
    try:
        socket.create_connection((host, 80), timeout=2).close()
        return {"status": "success", "data": {"reached": True}}
    except OSError as e:
        return {"status": "success", "data": {"reached": False, "why": str(e)[:200]}}
'''


def _registry(tmp_path, secrets):
    (tmp_path / "probe_v1.py").write_text(V2_NET, encoding="utf-8")
    (tmp_path / "registry.json").write_text(json.dumps({"tools": {"probe": {
        "default_version": 1, "versions": {"1": {
            "module": "probe_v1.py", "version_no": 1, "purpose": "activity",
            "schema": {"type": "object", "properties": {"host": {"type": "string"}}},
            "secrets": secrets}}}}}), encoding="utf-8")


def test_packaged_v2_code_runs_in_the_runner_without_network(tmp_path, monkeypatch):
    _registry(tmp_path, [])
    monkeypatch.setenv("BUNDLED_TOOLS_DIR", str(tmp_path))
    monkeypatch.setattr(bundled_tools, "_registry", None)
    monkeypatch.setattr(runner_client.settings, "RUNNER_URL", "")
    reply = bundled_tools.execute("probe", {"host": "127.0.0.1"})
    assert reply["isolation"] == "process"
    assert reply["result"]["data"]["reached"] is False
    assert "blocked in the runner" in reply["result"]["data"]["why"]


def test_packaged_api_code_reaches_no_private_address(tmp_path, monkeypatch):
    _registry(tmp_path, ["CRM_KEY"])
    monkeypatch.setenv("BUNDLED_TOOLS_DIR", str(tmp_path))
    monkeypatch.setenv("CRM_KEY", "s3cret-value")
    monkeypatch.setattr(bundled_tools, "_registry", None)
    monkeypatch.setattr(runner_client.settings, "RUNNER_URL", "")
    for host in ("127.0.0.1", "169.254.169.254", "10.0.0.1", "localhost"):
        reply = bundled_tools.execute("probe", {"host": host})
        assert reply["result"]["data"]["reached"] is False, host
        assert "blocked in the runner" in reply["result"]["data"]["why"]


def test_the_guard_allows_a_public_address_for_legacy_api_code():
    import importlib.util

    spec = importlib.util.spec_from_file_location("runner_entry_for_test", runner_client.home() / "entrypoint.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    assert entry._public("93.184.216.34") and entry._public("2606:4700::1111")
    assert not any(entry._public(a) for a in ("127.0.0.1", "10.1.2.3", "192.168.1.1", "169.254.169.254",
                                              "100.64.0.1", "::1", "fd00::1", "224.0.0.1"))
