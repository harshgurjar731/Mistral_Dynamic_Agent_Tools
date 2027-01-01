"""A decision on a human review reaches the run that waits for it, and the run goes on or ends."""

import asyncio
import importlib
import inspect
import sys
import types
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.services.mistral_workflows_compiler import compile_workflow_to_python
from app.services.workflow_engine import executions, reviews
from app.services.workflow_engine.models import StepType, WorkflowDefinition, WorkflowStep

NAME = "rev_wf"


@pytest.fixture(autouse=True)
def store(monkeypatch, tmp_path):
    """Reviews in a throwaway database; published modules in a throwaway folder."""
    from app.config import settings

    db = create_engine(f"sqlite:///{tmp_path / 'r.db'}", connect_args={"check_same_thread": False})
    reviews.HumanReview.__table__.create(db)
    monkeypatch.setattr(reviews, "SessionLocal", sessionmaker(bind=db))
    monkeypatch.setattr(settings, "MISTRAL_WORKFLOWS_DIR", str(tmp_path))
    return tmp_path


def _source(**config):
    return compile_workflow_to_python(WorkflowDefinition(name=NAME, entry_step="r", steps=[
        WorkflowStep(id="r", type=StepType.HUMAN_REVIEW, config=config, next_steps=["after"]),
        WorkflowStep(id="after", type=StepType.TRANSFORM, config={"transform_code": "x"})]))


def _review(name=NAME):
    return reviews.open_review(execution_id="run-1", step_id="r", workflow_name=name, engine="mistral")


@pytest.fixture
def sent(monkeypatch):
    """What the API sends to Mistral."""
    calls = []

    async def send(execution_id, name, payload=None):
        calls.append((execution_id, name, payload))
        return {"delivered": True}

    monkeypatch.setattr(executions, "send_signal", send)
    return calls


@pytest.fixture
def workflow_class(monkeypatch, tmp_path):
    """The compiled module, loaded with the real Workflows SDK, and its activities faked."""
    pytest.importorskip("mistralai.workflows")

    def load(**config):
        module_name = f"compiled_{tmp_path.name.replace('-', '_')}"
        (tmp_path / f"{module_name}.py").write_text(_source(**config), encoding="utf-8")
        monkeypatch.syspath_prepend(str(tmp_path))
        module = importlib.import_module(module_name)
        monkeypatch.setitem(sys.modules, module_name, module)

        async def opened(variables):
            return {"review_id": 1, "sla_seconds": 60, "on_timeout": config.get("on_timeout") or "fail"}

        async def after(variables):
            return {"done": True}

        async def wait_condition(predicate, timeout=None):
            if not predicate():
                raise asyncio.TimeoutError

        monkeypatch.setattr(module, f"run_{NAME}_r", opened)
        monkeypatch.setattr(module, f"run_{NAME}_after", after)
        monkeypatch.setattr(module, "workflow", types.SimpleNamespace(
            now=lambda: datetime.now(timezone.utc), wait_condition=wait_condition))
        return module

    return load


def _run(module, payload=None):
    instance = module.RevWf()
    if payload is not None:
        instance.review_decision(payload)   # the SDK's own handler: it checks the shape
    # The SDK only lets a worker call run(); the code under its wrapper is ours.
    return asyncio.run(inspect.unwrap(module.RevWf.run)(instance, module.DynamicInput()))


def test_the_compiled_workflow_registers_its_handlers(workflow_class):
    from temporalio import workflow as temporal

    cls = workflow_class().RevWf
    signals = {d.name for v in vars(cls).values() if (d := temporal._SignalDefinition.from_fn(v))}
    queries = {d.name for v in vars(cls).values() if (d := temporal._QueryDefinition.from_fn(v))}
    assert signals == {"review_decision", "user_message"}
    assert queries == {"get_pending_review", "get_progress", "get_last_result"}


@pytest.mark.parametrize("decision, status, edits", [("approve", "approved", {}), ("edit", "edited", {"amount": 5})])
def test_an_approval_sent_by_the_api_lets_the_run_go_on(workflow_class, sent, decision, status, edits):
    settled = asyncio.run(reviews.decide(_review()["id"], decision, edits=edits, decided_by="kim"))
    (execution_id, name, payload), = sent
    assert (settled["status"], execution_id, name) == (status, "run-1", "review_decision")
    out = _run(workflow_class(), payload)
    assert out["after"] == {"done": True}
    assert out["r"]["review"]["decided_by"] == "kim"
    assert {k: out["r"][k] for k in edits} == edits


@pytest.mark.parametrize("decision", ["reject", None])
def test_a_rejection_or_a_missed_deadline_ends_the_run(workflow_class, sent, decision):
    from temporalio.exceptions import FailureError

    payload = None
    if decision:
        asyncio.run(reviews.decide(_review()["id"], decision, comment="too low"))
        payload = sent[0][2]
    # Only a FailureError ends a run; any other error makes the server retry it for ever.
    with pytest.raises(FailureError, match="too low" if decision else "timed_out"):
        _run(workflow_class(), payload)


def test_a_decision_that_does_not_arrive_is_not_saved(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.routes.reviews import router

    async def fails(*_a, **_k):
        return {"delivered": False, "detail": "run not found"}

    monkeypatch.setattr(executions, "send_signal", fails)
    api = FastAPI()
    api.include_router(router)
    review = _review()
    answer = TestClient(api).post(f"/reviews/{review['id']}/decision", json={"decision": "approve", "comment": "ok"})
    assert answer.status_code == 502 and "run not found" in answer.json()["detail"]
    now = reviews.get(review["id"])
    assert (now["status"], now["comment"], now["decided_by"], now["decided_at"]) == ("pending", "", None, None)


@pytest.mark.parametrize("name_on_review", [NAME, None])
def test_a_module_without_handlers_must_be_published_again_first(monkeypatch, store, sent, name_on_review):
    async def detail(execution_id, with_steps=True):
        return types.SimpleNamespace(workflow_name=NAME)

    monkeypatch.setattr(executions, "fetch_execution", detail)
    published = store / f"workflow_{NAME}.py"
    published.write_text(_source().replace("workflow.signal()", "workflow.signal"), encoding="utf-8")
    review = _review(name_on_review)
    with pytest.raises(reviews.DecisionNotDelivered, match="Publish it again"):
        asyncio.run(reviews.decide(review["id"], "approve"))
    assert reviews.get(review["id"])["status"] == "pending" and sent == []

    published.write_text(_source(), encoding="utf-8")
    assert asyncio.run(reviews.decide(review["id"], "approve"))["status"] == "approved"
    assert len(sent) == 1


@pytest.mark.parametrize("decision, status", [("approve", "completed"), ("reject", "failed")])
def test_a_local_run_goes_on_after_the_decision(decision, status):
    from app.services.workflow_engine import execution_logs
    from app.services.workflow_engine.step_runners import run_human_review_step

    async def scenario():
        execution_logs.CURRENT_EXECUTION.set("local-1")
        waiting = asyncio.create_task(run_human_review_step(WorkflowStep(id="r", type=StepType.HUMAN_REVIEW), {}))
        await asyncio.sleep(0.05)
        await reviews.decide(reviews.list_reviews()[0]["id"], decision)
        return await asyncio.wait_for(waiting, 5)

    assert asyncio.run(scenario()).status == status
