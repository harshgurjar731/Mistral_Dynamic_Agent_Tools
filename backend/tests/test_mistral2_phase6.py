"""Mistral 2.0 phase 6: deployment packages carry agent runtimes and pinned versions."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import shutil
import zipfile
from pathlib import Path

import pytest

from app.config import settings
from app.services import agent_service, deploy_knowledge, workflow_packager
from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep

_TEMPLATES = Path(workflow_packager.__file__).resolve().parent / "deploy_templates"


@pytest.fixture
def one_agent_workflow(monkeypatch):
    """A workflow with one plain agent (no tools: nothing to fetch from the Tool Service)."""
    async def list_agents(client, **kw):
        return {"items": [{"id": "a1", "name": "summariser", "model": "mistral-medium-latest",
                           "instructions": "Summarise the claim.", "tools": []}]}

    monkeypatch.setattr(agent_service, "list_agents", list_agents)
    monkeypatch.setattr(deploy_knowledge, "export_rules", lambda agent_ids: {"tables": {}})
    return WorkflowDefinition(name="claim_summary", entry_step="s", steps=[
        WorkflowStep(id="s", type=StepType.AGENT, config={"agent_id": "a1"})])


def _runtime_row(monkeypatch, row):
    from app.agents_runtime import definitions

    monkeypatch.setattr(definitions, "get", lambda agent_id: row if agent_id == "a1" else None)


def _package(workflow) -> tuple[object, dict[str, str]]:
    manifest = asyncio.run(workflow_packager.build_deployment_manifest(workflow, client=None))
    data = workflow_packager.build_package_zip(workflow, manifest)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        wanted = {"backend/requirements-tools.txt", "backend/constraints.txt", "backend/Dockerfile", "run.sh",
                  "backend/deploy_manifest.json"}
        return manifest, {n: zf.read(n).decode("utf-8") for n in zf.namelist() if n in wanted}


def test_an_agent_without_a_row_is_packaged_mistral_hosted(one_agent_workflow, monkeypatch):
    _runtime_row(monkeypatch, None)
    manifest, files = _package(one_agent_workflow)
    assert (manifest.agents[0].runtime, manifest.agents[0].provider) == ("beta_api", "mistral")
    assert "mistralai-agents" not in files["backend/requirements-tools.txt"]


def test_an_sdk_agent_brings_its_runtime_and_the_sdk(one_agent_workflow, monkeypatch):
    _runtime_row(monkeypatch, {"runtime": "sdk", "provider": "anthropic"})
    manifest, files = _package(one_agent_workflow)
    agent = json.loads(files["backend/deploy_manifest.json"])["agents"][0]
    assert (agent["runtime"], agent["provider"]) == ("sdk", "anthropic")
    sdk_pin = workflow_packager._requirement_lines("requirements-agents.txt")
    assert sdk_pin and sdk_pin[0].startswith("mistralai-agents")
    assert sdk_pin[0] in files["backend/requirements-tools.txt"].splitlines()


def test_packages_pin_the_platform_versions(one_agent_workflow, monkeypatch):
    from importlib import metadata

    _runtime_row(monkeypatch, None)
    _manifest, files = _package(one_agent_workflow)
    pins = files["backend/constraints.txt"].splitlines()
    assert f"httpx=={metadata.version('httpx')}" in pins
    assert f"pydantic=={metadata.version('pydantic')}" in pins
    assert all("==" in p for p in pins if p and not p.startswith("#"))
    assert "-c constraints.txt" in files["backend/Dockerfile"] and "constraints.tx[t]" in files["backend/Dockerfile"]
    assert "-c backend/constraints.txt" in files["run.sh"]

    monkeypatch.setattr(settings, "PACKAGE_PIN_VERSIONS", False)
    _manifest, files = _package(one_agent_workflow)
    assert "backend/constraints.txt" not in files, "off: no pins, the newest compatible versions"


def _bootstrap(tmp_path, monkeypatch, agents):
    shutil.copy(_TEMPLATES / "bootstrap_deploy.py", tmp_path / "bootstrap_deploy.py")
    (tmp_path / "deploy_manifest.json").write_text(json.dumps({"workflow_name": "wf", "agents": agents}))
    monkeypatch.setenv("MISTRAL_API_KEY", "deploy-key")
    spec = importlib.util.spec_from_file_location("bootstrap_under_test", tmp_path / "bootstrap_deploy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bootstrap_records_runtimes_for_the_created_agents(tmp_path, monkeypatch, capsys):
    from app import db_setup
    from app.agents_runtime import definitions

    recorded = []
    monkeypatch.setattr(db_setup, "prepare_database", lambda **kw: None)
    monkeypatch.setattr(definitions, "record", lambda *a, **kw: recorded.append((a, kw)))
    module = _bootstrap(tmp_path, monkeypatch, [
        {"source_agent_id": "a1", "name": "summariser", "model": "m", "runtime": "sdk", "provider": "mistral"},
        {"source_agent_id": "a2", "name": "plain", "model": "m"},  # a package from before phase 6
        # Another provider's agent is stored by design_external, not recorded here.
        {"source_agent_id": "a3", "name": "gpt", "model": "openai:gpt-5", "runtime": "sdk", "provider": "openai"},
    ])
    module.record_runtimes({"a1": "new-1", "a2": "new-2", "a3": "local_x"})
    assert recorded == [(("new-1", "summariser"), {"model": "m", "origin": "package",
                                                    "runtime": "sdk", "provider": "mistral"})]
    assert "[runtime] agent 'summariser' -> sdk (mistral)" in capsys.readouterr().out


def test_bootstrap_keeps_another_providers_agent_local(tmp_path, monkeypatch, capsys):
    from app import db_setup
    from app.agents_runtime import definitions

    designed = []
    monkeypatch.setattr(db_setup, "prepare_database", lambda **kw: None)
    monkeypatch.setattr(definitions, "create_design",
                        lambda name, **kw: designed.append((name, kw)) or {"local_id": "local_abc"})
    module = _bootstrap(tmp_path, monkeypatch, [
        {"source_agent_id": "a3", "name": "gpt", "model": "openai:gpt-5", "runtime": "sdk",
         "provider": "openai", "instructions": "Be brief.", "tool_defs": []}])
    assert module.design_external(module.manifest["agents"][0]) == "local_abc"
    name, kw = designed[0]
    assert name == "gpt" and kw["model"] == "gpt-5" and kw["provider"] == "openai" and kw["runtime"] == "sdk"
    assert "[local]  agent 'gpt' -> local_abc" in capsys.readouterr().out


def test_bootstrap_keeps_going_when_runtimes_cannot_be_recorded(tmp_path, monkeypatch, capsys):
    from app import db_setup

    def broken(**kw):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(db_setup, "prepare_database", broken)
    module = _bootstrap(tmp_path, monkeypatch, [
        {"source_agent_id": "a1", "name": "summariser", "model": "m", "runtime": "sdk"}])
    module.record_runtimes({"a1": "new-1"})
    assert "run Mistral-hosted" in capsys.readouterr().out
