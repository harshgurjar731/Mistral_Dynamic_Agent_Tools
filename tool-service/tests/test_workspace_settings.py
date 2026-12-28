"""A workspace's own settings are used for the work it asks for."""

import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import workspace_key
from app.config import settings
from app.database import SessionLocal
from app.llm.routes import route_for
from app.main import app
from app.runtime_settings import get_store
from app.synthesis.jobs import JobManager
from tests.samples import gst_spec


@pytest.fixture(autouse=True)
def _clean_store():
    get_store().reset()
    get_store().reset_workspaces()
    yield
    get_store().reset()
    get_store().reset_workspaces()


def _item(payload, key):
    return next(i for s in payload["sections"] for i in s["settings"] if i["key"] == key)


def test_every_platform_level_setting_says_why():
    from app.runtime_settings import PLATFORM_KEYS

    defs = get_store().defs
    assert set(PLATFORM_KEYS) <= set(defs)
    for key, d in defs.items():
        assert bool(d.scope_reason) == (d.scope == "platform"), key
    assert defs["SANDBOX_MEMORY_MB"].scope == defs["SYNTHESIS_WORKERS"].scope == "platform"
    assert defs["ROUTE_CODEGEN_MODEL"].scope == defs["VERIFY_REVIEW"].scope == "workspace"


def test_save_read_and_reset_for_a_workspace_through_the_api():
    http = TestClient(app)
    shipped = settings.TOOL_SYNTHESIS_MAX_ATTEMPTS
    body = http.put("/settings/workspaces", json={
        "values": {"TOOL_SYNTHESIS_MAX_ATTEMPTS": shipped + 1}, "workspace_ids": ["a"]}).json()
    assert body["changed"] == ["TOOL_SYNTHESIS_MAX_ATTEMPTS"]
    row = _item(body, "TOOL_SYNTHESIS_MAX_ATTEMPTS")
    assert row["value"] == shipped and row["workspace_values"] == {"a": shipped + 1}

    refused = http.put("/settings/workspaces", json={
        "values": {"SANDBOX_MEMORY_MB": 256}, "workspace_ids": ["a"]})
    assert refused.status_code == 400 and "platform-level" in refused.json()["detail"]

    assert http.post("/settings/workspaces/reset", json={"workspace_ids": ["a"]}).json()["reset"] == [
        "TOOL_SYNTHESIS_MAX_ATTEMPTS"]
    http.put("/settings/workspaces", json={
        "values": {"TOOL_SYNTHESIS_MAX_ATTEMPTS": shipped + 1}, "workspace_ids": ["a"]})
    body = http.put("/settings", json={"values": {"TOOL_SYNTHESIS_MAX_ATTEMPTS": shipped + 2},
                                       "everywhere": True}).json()
    assert _item(body, "TOOL_SYNTHESIS_MAX_ATTEMPTS")["workspace_values"] == {}


def test_the_header_selects_the_workspaces_settings():
    get_store().update({"ROUTE_CODEGEN_MODEL": "m-ws", "VERIFY_PROPERTY_CASES": 3}, workspaces=["a"])
    probe = FastAPI()
    probe.add_middleware(workspace_key.WorkspaceKeyMiddleware)

    @probe.get("/")
    def read():  # runs on the thread pool
        return [route_for("codegen").model, settings.VERIFY_PROPERTY_CASES]

    shipped = [route_for("codegen").model, settings.VERIFY_PROPERTY_CASES]
    client = TestClient(probe)
    assert client.get("/", headers={"X-Workspace-Id": "a"}).json() == ["m-ws", 3]
    assert client.get("/", headers={"X-Workspace-Id": "b"}).json() == shipped
    assert client.get("/").json() == shipped


def test_a_job_runs_with_the_submitters_settings(clean_db):
    get_store().update({"VERIFY_PROPERTY_CASES": 3}, workspaces=["a"])
    release, seen = threading.Event(), {}

    def runner(spec, session_factory, emit=None, job_id=None):
        seen[workspace_key.current_workspace_id()] = settings.VERIFY_PROPERTY_CASES
        release.wait(5)
        return {"status": "approved", "tool_name": spec.name, "message": "ok"}

    manager = JobManager(SessionLocal, runner=runner, workers=2)
    ids = []
    for ws in ("a", "b"):  # the same key and spec, but not the same settings
        with workspace_key.use_api_key("key", None, ws):
            ids.append(manager.submit(gst_spec())[0])
    assert ids[0] != ids[1]
    release.set()
    for job_id in ids:
        manager.wait(job_id, 5)
    manager.shutdown()
    assert seen == {"a": 3, "b": settings.VERIFY_PROPERTY_CASES}
