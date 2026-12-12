"""The caller's workspace key reaches every Mistral call; without one, the service's own is used."""

import threading

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import workspace_key
from app.database import SessionLocal
from app.llm import client as llm_client
from app.synthesis.jobs import JobManager
from tests.samples import gst_spec


def _probe_app() -> TestClient:
    app = FastAPI()
    app.add_middleware(workspace_key.WorkspaceKeyMiddleware)

    @app.get("/async")
    async def async_probe():
        return {"key": workspace_key.current_api_key()}

    @app.get("/sync")
    def sync_probe():  # runs on the thread pool
        return {"key": workspace_key.current_api_key()}

    return TestClient(app)


def test_header_sets_the_key_for_async_and_sync_endpoints():
    client = _probe_app()
    for path in ("/async", "/sync"):
        assert client.get(path, headers={"X-Mistral-Api-Key": "ws-key"}).json() == {"key": "ws-key"}


def test_no_header_uses_the_platform_key():
    assert _probe_app().get("/sync").json() == {"key": "test-key"}


def test_llm_client_is_built_with_the_callers_key(monkeypatch):
    seen = []

    class FakeMistral:
        def __init__(self, api_key, timeout_ms):
            seen.append(api_key)

    import mistralai.client

    monkeypatch.setattr(mistralai.client, "Mistral", FakeMistral)
    with workspace_key.use_api_key("ws-key"):
        llm_client._client(1000)
    llm_client._client(1000)
    assert seen == ["ws-key", "test-key"]


def test_hedge_pool_threads_keep_the_callers_key():
    with workspace_key.use_api_key("ws-key"):
        import contextvars

        future = llm_client._POOL.submit(contextvars.copy_context().run, workspace_key.current_api_key)
        assert future.result(5) == "ws-key"


def test_jobs_run_with_the_submitters_key_and_never_join_across_workspaces(clean_db):
    release, keys = threading.Event(), []

    def runner(spec, session_factory, emit=None, job_id=None):
        keys.append(workspace_key.current_api_key())
        release.wait(5)
        return {"status": "approved", "tool_name": spec.name, "message": "ok"}

    manager = JobManager(SessionLocal, runner=runner, workers=3)
    with workspace_key.use_api_key("key-a"):
        a, _ = manager.submit(gst_spec())
        a_again, joined = manager.submit(gst_spec())
    with workspace_key.use_api_key("key-b"):
        b, joined_b = manager.submit(gst_spec())
    assert a == a_again and joined
    assert b != a and not joined_b
    release.set()
    manager.wait(a, 5)
    manager.wait(b, 5)
    assert sorted(keys) == ["key-a", "key-b"]
    assert "key-a" not in str(manager.get(a))
    manager.shutdown()
