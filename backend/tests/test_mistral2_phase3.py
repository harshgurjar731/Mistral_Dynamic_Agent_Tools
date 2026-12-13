"""Mistral 2.0 phase 3: Workflows SDK v4 readiness.

Compiled modules load on SDK v3 and v4, registration is left to the worker
and only labels the record, and the worker is set up for v4 (events, drain).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import uuid
from types import SimpleNamespace

from app.core.context import PipelineContext
from app.services import remote_workflows
from app.services.mistral_workflows_compiler import compile_workflow_to_python
from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep


def _definition(name: str, *, connector: bool = False, review: bool = False) -> WorkflowDefinition:
    steps = [WorkflowStep(id="draft", type=StepType.TOOL, config={"tool_name": "x"},
                          next_steps=["check"] if review else (["call"] if connector else []))]
    if review:
        steps.append(WorkflowStep(id="check", type=StepType.HUMAN_REVIEW, config={},
                                  next_steps=["call"] if connector else []))
    if connector:
        steps.append(WorkflowStep(id="call", type=StepType.CONNECTOR,
                                  config={"connector_name": "github", "tool_name": "create_issue",
                                          "arguments": {"title": "{{title}}"}}))
    return WorkflowDefinition(name=name, description="Files an issue.", entry_step="draft", steps=steps)


# ── Compiler ─────────────────────────────────────────────────────────────────

def test_define_carries_only_arguments_both_sdk_majors_accept():
    code = compile_workflow_to_python(_definition("wf_plain"))
    assert "workflow_display_name" not in code
    assert "workflow_description" not in code
    assert "    name='wf_plain'," in code or '    name="wf_plain",' in code


def test_connector_module_imports_the_client_under_either_name():
    code = compile_workflow_to_python(_definition("wf_conn", connector=True))
    assert "import ConnectorClient" in code
    assert "except ImportError:" in code and "ToolCallClient as ConnectorClient" in code
    assert "_client: ConnectorClient = Depends(" in code


def _load(code: str, tmp_path):
    name = f"wf_mod_{uuid.uuid4().hex[:8]}"
    path = tmp_path / f"{name}.py"
    path.write_text(code, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


def test_compiled_modules_load_on_the_installed_sdk(tmp_path):
    """The worker imports these modules; whichever SDK major is installed must accept them."""
    for i, kwargs in enumerate(({}, {"review": True}, {"connector": True, "review": True})):
        wf = f"wf_load_{uuid.uuid4().hex[:6]}_{i}"
        module = _load(compile_workflow_to_python(_definition(wf, **kwargs)), tmp_path)
        classes = [v for v in vars(module).values() if isinstance(v, type) and v.__module__ == module.__name__
                   and hasattr(v, "run")]
        assert classes, f"no workflow class in module for {kwargs}"


# ── Metadata ─────────────────────────────────────────────────────────────────

def test_metadata_body_uses_only_documented_fields():
    assert remote_workflows.display_name("invoice_triage") == "Invoice Triage"
    assert remote_workflows.metadata_body("invoice_triage", "Sorts invoices.") == {
        "display_name": "Invoice Triage", "description": "Sorts invoices."}
    assert remote_workflows.metadata_body("a_b", None) == {"display_name": "A B", "description": "A B"}


def test_sync_metadata_puts_and_never_raises(monkeypatch):
    calls = []

    def fake_put(url, headers=None, json=None, timeout=None):
        calls.append((url, json, headers))
        return SimpleNamespace(status_code=200, text="")

    monkeypatch.setattr(remote_workflows.httpx, "put", fake_put)
    assert remote_workflows.sync_metadata("wf_123", "my_flow", "Does it.", api_key="k") is True
    url, body, headers = calls[0]
    assert url.endswith("/v1/workflows/wf_123")
    assert body == {"display_name": "My Flow", "description": "Does it."}
    assert headers["Authorization"] == "Bearer k"

    def broken_put(*a, **k):
        raise remote_workflows.httpx.ConnectError("down")

    monkeypatch.setattr(remote_workflows.httpx, "put", broken_put)
    assert remote_workflows.sync_metadata("wf_123", "my_flow", None, api_key="k") is False


# ── Registration (planner finalize stage) ────────────────────────────────────

def _registration_ctx(monkeypatch, found):
    from app.layers.workflow import finalize_layers as fl
    from app.core.specs import WorkflowSpec
    from app.services.workflow_engine import engine

    spec = WorkflowSpec(goal="g", workflow_name="disputes")
    spec.definition = _definition("disputes")
    ctx = PipelineContext(workflow_spec=spec)
    ctx.metadata[fl.ACCEPTED_KEY] = True

    lookups, synced = [], []

    def fake_find(name, api_key=None, timeout=8.0):
        lookups.append(name)
        return found(len(lookups))

    monkeypatch.setattr(remote_workflows, "find_remote_workflow", fake_find)
    monkeypatch.setattr(remote_workflows, "sync_metadata",
                        lambda rid, name, desc, api_key=None, **kw: synced.append((rid, name, desc)) or True)
    monkeypatch.setattr(fl, "current_mistral_api_key", lambda: "k")
    monkeypatch.setattr(fl, "REGISTRATION_POLL_SECONDS", 0.01)
    monkeypatch.setattr(engine, "save_workflow", lambda d: d.name)

    def forbidden(*a, **k):
        raise AssertionError("registration must not create or delete workflow records")

    import httpx
    for verb in ("post", "delete", "patch"):
        monkeypatch.setattr(httpx, verb, forbidden)
    return fl, ctx, lookups, synced


async def _done(ctx):
    return ctx


def _payload(ctx, event):
    return [json.loads(e.data) for e in ctx.events if e.event == event][0]


def test_registration_labels_the_record_the_worker_created(monkeypatch):
    fl, ctx, lookups, synced = _registration_ctx(monkeypatch, lambda n: {"id": "wf_9", "name": "disputes"})
    asyncio.run(fl.WorkflowRegistrationLayer().process(ctx, _done))
    assert synced == [("wf_9", "disputes", "Files an issue.")]
    assert _payload(ctx, "done")["mistral_workflow_id"] == "wf_9"
    assert ctx.workflow_spec.definition.is_deployed is True


def test_registration_waits_for_the_worker(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "MISTRAL_WORKER_ENABLED", True)
    monkeypatch.setattr(settings, "WORKFLOW_REGISTRATION_WAIT", 5.0)
    fl, ctx, lookups, synced = _registration_ctx(
        monkeypatch, lambda n: {"id": "wf_late", "name": "disputes"} if n >= 3 else None)
    asyncio.run(fl.WorkflowRegistrationLayer().process(ctx, _done))
    assert len(lookups) == 3
    assert synced[0][0] == "wf_late"


def test_registration_without_a_worker_does_not_wait_or_create(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "MISTRAL_WORKER_ENABLED", False)
    fl, ctx, lookups, synced = _registration_ctx(monkeypatch, lambda n: None)
    asyncio.run(fl.WorkflowRegistrationLayer().process(ctx, _done))
    assert lookups == ["disputes"] and synced == []
    assert _payload(ctx, "done")["mistral_workflow_id"] is None


# ── Worker and packaging ─────────────────────────────────────────────────────

def test_worker_asks_for_activity_events_and_sets_deployment_name():
    from pathlib import Path

    source = Path("app/services/_worker_inner.py").read_text(encoding="utf-8")
    head = source.split("import mistralai.workflows as workflows", 1)[0]
    assert 'os.environ["DEPLOYMENT_NAME"] = _deployment' in head
    assert '"EMITTED_EVENT_CATEGORIES", "WORKFLOW,CUSTOM_TASK,ACTIVITY"' in head


def test_worker_stop_waits_for_the_configured_drain(monkeypatch):
    from app.config import settings
    from app.services import mistral_worker

    monkeypatch.setattr(settings, "WORKER_STOP_GRACE_SECONDS", 0.05)

    class _Proc:
        returncode = None
        pid = 1
        killed = False

        def terminate(self):
            pass

        def send_signal(self, sig):
            pass

        def kill(self):
            self.killed = True

        async def wait(self):
            if not self.killed:
                await asyncio.sleep(10)
            return 0

    proc = _Proc()
    asyncio.run(mistral_worker._kill_process(proc))
    assert proc.killed


def test_compose_gives_the_worker_time_to_drain():
    import inspect

    from app.services import workflow_packager

    assert "stop_grace_period: 40s" in inspect.getsource(workflow_packager._render_compose)


def test_deployer_reads_the_queue_from_either_sdk_log_line():
    import re

    from app.remote_servers import deployers

    source = __import__("inspect").getsource(deployers._wait_for_worker)
    pattern = re.search(r're\.search\(r"(.+?)", ready\)', source).group(1)
    for line in ("Starting Temporal worker task_queue=default-ab12 namespace=x",
                 "Starting Temporal worker deployment_name=default-ab12 namespace=x"):
        assert re.search(pattern, line).group(1) == "default-ab12"


# ── Run monitoring ───────────────────────────────────────────────────────────

def test_cancel_event_ends_running_steps_as_cancelled():
    from app.services.workflow_engine import executions

    events = [
        {"event_type": "ACTIVITY_TASK_STARTED", "event_timestamp": 1_000_000_000,
         "attributes": {"activity_name": "run_wf_a", "task_id": "t1"}},
        {"event_type": "ACTIVITY_TASK_COMPLETED", "event_timestamp": 2_000_000_000,
         "attributes": {"activity_name": "run_wf_a", "task_id": "t1"}},
        {"event_type": "ACTIVITY_TASK_STARTED", "event_timestamp": 3_000_000_000,
         "attributes": {"activity_name": "run_wf_b", "task_id": "t2"}},
        {"event_type": "WORKFLOW_EXECUTION_CANCELED", "event_timestamp": 4_000_000_000, "attributes": {}},
    ]
    steps, failure = executions.steps_from_workflow_events(events, "wf")
    by_task = {s.attributes["task_id"]: s for s in steps}
    assert by_task["t1"].status == "COMPLETED"
    assert by_task["t2"].status == "CANCELLED"
    assert by_task["t2"].error == "Cancelled with the run."
    assert failure is None


def test_cancel_in_history_ends_running_steps_as_cancelled():
    from app.services.workflow_engine import executions

    history = {"events": [
        {"eventType": "EVENT_TYPE_ACTIVITY_TASK_SCHEDULED", "eventId": "5", "eventTime": "2026-12-12T10:00:00Z",
         "activityTaskScheduledEventAttributes": {"activityType": {"name": "run_wf_a"}}},
        {"eventType": "EVENT_TYPE_WORKFLOW_EXECUTION_CANCELED", "eventId": "9",
         "eventTime": "2026-12-12T10:00:05Z"},
    ]}
    steps, _ = executions.steps_from_history(history, "wf")
    assert [s.status for s in steps] == ["CANCELLED"]


def test_a_stream_event_makes_the_status_pump_read_at_once(monkeypatch):
    from app.services.workflow_engine import executions

    reads = []

    async def fake_fetch(execution_id):
        reads.append(asyncio.get_running_loop().time())
        status = "COMPLETED" if len(reads) >= 2 else "RUNNING"
        return SimpleNamespace(status=status, total_duration_ms=1,
                               model_dump=lambda: {"status": status, "n": len(reads)})

    monkeypatch.setattr(executions, "fetch_execution", fake_fetch)
    monkeypatch.setattr(executions, "_POLL_FAST_SECONDS", 30.0)   # would time the test out
    monkeypatch.setattr(executions, "_NUDGE_MIN_SECONDS", 0.01)

    async def body():
        queue, nudge = asyncio.Queue(), asyncio.Event()
        pump = asyncio.create_task(executions._pump_status("ex_1", queue, nudge))
        await asyncio.sleep(0.05)
        nudge.set()   # what _pump_workflow_stream does on every event
        await asyncio.wait_for(pump, timeout=2.0)
        names = []
        while not queue.empty():
            names.append(queue.get_nowait()[0])
        return names

    names = asyncio.run(body())
    assert len(reads) == 2
    assert names[-1] == "done"
