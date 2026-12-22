"""Mistral 2.0 step 5.1 — approved tools run inside the backend (app/services/local_tools.py).

Offline: the Tool Service's version list and settings are faked.
"""

import asyncio
import json

import pytest

from app.config import settings
from app.services import bundled_tools, local_tools, tool_registry
from app.services import tool_resolver as tr

GST = '''
def run(subtotal, rate=18):
    return {"status": "success", "data": {"total": round(subtotal * (1 + rate / 100), 2)}}
'''
GST_V2 = '''
def run(subtotal, rate=18):
    return {"status": "success", "data": {"total": subtotal, "v": 2}}
'''
SCHEMA = {"type": "function", "function": {"name": "apply_gst", "description": "Add GST.",
          "parameters": {"type": "object", "properties": {"subtotal": {"type": "number"},
                                                          "rate": {"type": "number"}},
                         "required": ["subtotal"]}}}
OUT = {"type": "object", "properties": {"total": {"type": "number"}}, "required": ["total"]}


def _record(source=GST, *, version_no=1, active=True, status="approved", purpose="tool",
            secrets=None, name="apply_gst", output_schema=OUT):
    return {"id": version_no, "name": name, "hash": f"{name}-{version_no}-{hash(source)}",
            "version_no": version_no, "is_active": active, "status": status, "purpose": purpose,
            "schema": SCHEMA, "output_schema": output_schema, "source_code": source,
            "secrets": secrets or []}


@pytest.fixture
def service(monkeypatch):
    """A fake Tool Service: version lists by name, a settings export, and /execute."""
    state = {"versions": {}, "fallback": False, "lookups": 0, "remote_calls": []}

    async def get_tool_versions(name, *, wait=15):
        state["lookups"] += 1
        return state["versions"].get(name, [])

    async def execute_tool(name, arguments, version=None):
        state["remote_calls"].append(name)
        return {"result": {"status": "success", "data": {"remote": True}}, "tool_name": name}

    async def get_settings():
        return {"target": "tool_service", "sections": [{"id": "ts_runtime", "settings": [
            {"key": "TOOL_RUNTIME_FALLBACK", "value": state["fallback"]}]}]}

    from app.app_settings import tool_service

    monkeypatch.setattr(tr.tool_resolver, "get_tool_versions", get_tool_versions)
    monkeypatch.setattr(tr.tool_resolver, "execute_tool", execute_tool)
    monkeypatch.setattr(tool_service, "get_settings", get_settings)
    monkeypatch.setattr(settings, "TOOL_EXECUTION_IN_BACKEND", True)
    local_tools.forget()
    with local_tools._lock:
        local_tools._runs.clear()
        local_tools._remote_only.clear()
    yield state
    local_tools.forget()


def _run(name, args, version=None):
    return asyncio.run(local_tools.execute(name, args, version))


def test_runs_the_active_version_with_coercion_and_output_check(service):
    service["versions"]["apply_gst"] = [_record(GST_V2, version_no=2, active=False), _record()]
    reply = _run("apply_gst", {"subtotal": "100"})
    assert reply["result"] == {"status": "success", "data": {"total": 118.0}}
    assert reply["version"] == 1


def test_a_pinned_version_runs_that_version(service):
    service["versions"]["apply_gst"] = [_record(GST_V2, version_no=2, active=False), _record()]
    assert _run("apply_gst@2", {"subtotal": 5})["result"]["data"]["v"] == 2
    assert _run("apply_gst", {"subtotal": 5}, version=2)["result"]["data"]["v"] == 2


def test_bad_arguments_are_refused_like_the_tool_service(service):
    service["versions"]["apply_gst"] = [_record()]
    reply = _run("apply_gst", {"rate": 5})
    assert reply["reason"] == "bad_arguments" and "subtotal" in reply["error"]


def test_output_contract_violation(service):
    bad = 'def run(subtotal, rate=18):\n    return {"status": "success", "data": {"oops": 1}}\n'
    service["versions"]["apply_gst"] = [_record(bad)]
    assert _run("apply_gst", {"subtotal": 1})["result"]["error_type"] == "contract_violation"


def test_a_crash_is_an_error_envelope(service):
    service["versions"]["apply_gst"] = [_record("def run(subtotal, rate=18):\n    return 1 / 0\n")]
    result = _run("apply_gst", {"subtotal": 1})["result"]
    assert result["error_type"] == "runtime_crash" and "ZeroDivisionError" in result["detail"]


@pytest.mark.parametrize("record", [
    None,
    _record(status="pending_approval"),
    _record(source=""),
    _record('def run(**kw):\n    return {"_needs_file_write": True, "content": "x"}\n'),
], ids=["unknown", "not-approved", "no-source", "writes-documents"])
def test_goes_to_the_tool_service_when_it_cannot_run_here(service, record):
    if record:
        service["versions"]["apply_gst"] = [record]
    assert _run("apply_gst", {"subtotal": 1}) is None


def test_a_missing_package_is_remembered_and_not_retried(service):
    source = "import package_the_backend_does_not_have\n\ndef run(subtotal):\n    return {}\n"
    service["versions"]["apply_gst"] = [_record(source)]
    assert _run("apply_gst", {"subtotal": 1}) is None
    assert _run("apply_gst", {"subtotal": 1}) is None
    remote = local_tools.status()["remote_only"]
    assert len(remote) == 1 and "ModuleNotFoundError" in next(iter(remote.values()))


def test_llm_fallback_on_sends_agent_tools_to_the_tool_service(service):
    service["fallback"] = True
    service["versions"]["apply_gst"] = [_record()]
    assert _run("apply_gst", {"subtotal": 1}) is None


def test_legacy_activities_never_run_in_the_backend(service, monkeypatch):
    """Phase 7: a legacy (v2) activity goes to the Tool Service, which runs it in the
    runner without a network; only LEGACY_ACTIVITIES_IN_PROCESS keeps it here."""
    service["versions"]["sum_rows"] = [_record(name="sum_rows", purpose="activity")]
    assert _run("sum_rows", {"subtotal": 1}) is None
    monkeypatch.setattr(settings, "LEGACY_ACTIVITIES_IN_PROCESS", True)
    local_tools.forget()
    assert _run("sum_rows", {"subtotal": 1})["result"]["status"] == "success"


def test_setting_off_means_the_tool_service(service, monkeypatch):
    service["versions"]["apply_gst"] = [_record()]
    monkeypatch.setattr(settings, "TOOL_EXECUTION_IN_BACKEND", False)
    assert _run("apply_gst", {"subtotal": 1}) is None
    assert service["lookups"] == 0


def test_lookups_are_cached_and_forget_drops_them(service):
    service["versions"]["apply_gst"] = [_record()]
    _run("apply_gst", {"subtotal": 1})
    _run("apply_gst", {"subtotal": 2})
    assert service["lookups"] == 1
    local_tools.forget("apply_gst")
    _run("apply_gst", {"subtotal": 3})
    assert service["lookups"] == 2


def test_platform_tool_changes_forget_the_cache(service, monkeypatch):
    service["versions"]["apply_gst"] = [_record()]
    _run("apply_gst", {"subtotal": 1})
    assert local_tools.status()["tools"] == ["apply_gst"]

    class Resp:
        def json(self):
            return {"status": "approved"}

    async def send(*a, **k):
        return Resp()

    monkeypatch.setattr(tr.tool_resolver, "_send", send)
    asyncio.run(tr.tool_resolver.approve_tool(7))
    assert local_tools.status()["tools"] == []


class _Resolution:
    def __init__(self, values, problems=None):
        self.values, self.problems = values, problems or {}


SECRET_SOURCE = '''
def run(subtotal, rate=18, _secrets=None):
    return {"status": "success", "data": {"total": subtotal, "echo": _secrets["GST_KEY"]}}
'''


def _with_vault(monkeypatch, *, enabled, values=None, problems=None):
    from app.vault import store as vault

    monkeypatch.setattr(vault, "enabled", lambda: enabled)
    monkeypatch.setattr(vault, "resolve", lambda names, consumer, **k: _Resolution(values or {}, problems))


def test_vault_secrets_are_passed_and_masked(service, monkeypatch):
    service["versions"]["apply_gst"] = [_record(SECRET_SOURCE, secrets=["GST_KEY"], output_schema=None)]
    _with_vault(monkeypatch, enabled=True, values={"GST_KEY": "s3cr3t-value"})
    monkeypatch.setattr(settings, "VAULT_REDACT_RESULTS", True)
    reply = _run("apply_gst", {"subtotal": 1})
    assert "s3cr3t-value" not in json.dumps(reply)
    assert reply["result"]["status"] == "success"


def test_secrets_the_vault_cannot_supply_go_to_the_tool_service(service, monkeypatch):
    service["versions"]["apply_gst"] = [_record(SECRET_SOURCE, secrets=["GST_KEY"], output_schema=None)]
    _with_vault(monkeypatch, enabled=False)
    assert _run("apply_gst", {"subtotal": 1}) is None
    _with_vault(monkeypatch, enabled=True, problems={"GST_KEY": "missing"})
    monkeypatch.setattr(settings, "VAULT_ENV_FALLBACK", True)
    assert _run("apply_gst", {"subtotal": 1}) is None


def test_vault_only_mode_runs_here_with_empty_values(service, monkeypatch):
    source = 'def run(subtotal, _secrets=None):\n    return {"status": "success", "data": dict(_secrets)}\n'
    service["versions"]["apply_gst"] = [_record(source, secrets=["GST_KEY"], output_schema=None)]
    _with_vault(monkeypatch, enabled=True, problems={"GST_KEY": "missing"})
    monkeypatch.setattr(settings, "VAULT_ENV_FALLBACK", False)
    assert _run("apply_gst", {"subtotal": 1})["result"]["data"] == {"GST_KEY": ""}


def test_router_runs_in_process_and_falls_back_to_the_tool_service(service, monkeypatch):
    from app.rules import runtime as rules_runtime

    monkeypatch.setattr(rules_runtime, "guard_tool_call", lambda *a, **k: None)
    monkeypatch.setattr(bundled_tools, "enabled", lambda: False)
    service["versions"]["apply_gst"] = [_record()]
    here = json.loads(asyncio.run(tool_registry._route_tool("apply_gst", {"subtotal": 100})))
    assert here["data"]["total"] == 118.0 and service["remote_calls"] == []

    there = json.loads(asyncio.run(tool_registry._route_tool("unknown_tool", {})))
    assert there["data"] == {"remote": True} and service["remote_calls"] == ["unknown_tool"]


def test_bundled_execute_keeps_its_contract(tmp_path, monkeypatch):
    (tmp_path / "apply_gst_v1.py").write_text(GST, encoding="utf-8")
    (tmp_path / "registry.json").write_text(json.dumps({"tools": {"apply_gst": {
        "default_version": 1, "versions": {"1": {
            "module": "apply_gst_v1.py", "version_no": 1, "purpose": "tool", "schema": SCHEMA,
            "output_schema": OUT, "secrets": []}}}}}), encoding="utf-8")
    monkeypatch.setenv("BUNDLED_TOOLS_DIR", str(tmp_path))
    monkeypatch.setattr(bundled_tools, "_registry", None)
    monkeypatch.setattr(bundled_tools, "_loaded", {})
    reply = bundled_tools.execute("apply_gst", {"subtotal": "10"})
    assert reply["result"]["data"] == {"total": 11.8}
    assert "not in this deployment package" in bundled_tools.execute("nope", {})["error"]
    monkeypatch.setattr(bundled_tools, "_registry", None)
