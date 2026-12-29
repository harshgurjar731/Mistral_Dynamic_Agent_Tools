"""Reading a workflow's inputs out of a playground chat message — no model is called."""

import asyncio
import json

import pytest

from app.services import chat_service
from app.services.workflow_engine.models import WorkflowDefinition
from app.workflow_inputs import chat_intake


def _definition():
    return WorkflowDefinition(
        name="order_check", entry_step="read",
        steps=[{"id": "read", "type": "agent", "next_steps": [],
                "config": {"agent_id": "ag_1", "query_template": "{{customer}} {{region}} {{note}}"}}],
        input_schema=[
            {"name": "customer", "type": "string"},
            {"name": "quantity", "type": "integer", "min": 1},
            {"name": "ship_date", "type": "string", "format": "date"},
            {"name": "region", "type": "string", "enum": ["North", "South"]},
            {"name": "urgent", "type": "boolean", "required": False},
            {"name": "tags", "type": "array", "items": "string", "required": False},
            {"name": "order_form", "type": "file"},
        ],
    )


@pytest.fixture
def model(monkeypatch):
    """The chat model, answering what the test sets; keeps what it was sent."""
    state = {"answer": {}, "sent": None}

    async def complete(client, data):
        state["sent"] = data
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        text = state["answer"] if isinstance(state["answer"], str) else json.dumps(state["answer"])
        return {"choices": [{"message": {"content": text}}]}

    monkeypatch.setattr(chat_service, "chat_completion", complete)
    return state


def _read(message, **kwargs):
    return asyncio.run(chat_intake.read_message(None, _definition(), message=message, **kwargs))


def test_values_are_converted_to_the_inputs_types(model):
    model["answer"] = {"intent": "provide", "reply": "Got it.", "values": {
        "customer": "Asha", "quantity": "1,200", "region": "north", "urgent": "yes", "tags": "a, b"}}
    out = _read("for Asha, 1,200 of them, north, urgent, tags a and b")
    assert out["values"] == {"customer": "Asha", "quantity": 1200, "region": "North",
                             "urgent": True, "tags": ["a", "b"]}
    assert out["problems"] == {} and out["reply"] == "Got it."


def test_a_value_the_run_would_refuse_is_reported_not_kept(model):
    model["answer"] = {"values": {"quantity": 0, "ship_date": "soon", "region": "East", "customer": "B"}}
    out = _read("0, soon, East, B")
    assert out["values"] == {"customer": "B"}
    assert set(out["problems"]) == {"quantity", "ship_date", "region"}


def test_unknown_inputs_and_documents_are_never_filled(model):
    model["answer"] = {"values": {"made_up": 1, "order_form": "text", "note": "hello"}}
    # "note" is read by the first step without being declared, so a run accepts it.
    assert _read("x")["values"] == {"note": "hello"}


def test_the_whole_message_is_kept_exactly(model):
    model["answer"] = {"values": {"note": "$MESSAGE"}}
    text = "Line one\n\n  line “two” — 3 % off"
    assert _read(text)["values"]["note"] == text


def test_the_example_is_used_only_when_there_is_one(model):
    model["answer"] = {"values": {"customer": "$EXAMPLE"}}
    out = _read("use the example")
    assert out["values"] == {} and "no example" in out["problems"]["customer"]


@pytest.mark.parametrize("message,intent", [
    ("yes, run it", "run"), ("go", "run"),
    ("don't run it yet", "provide"), ("wait", "provide"), ("Asha", "provide"),
])
def test_a_run_needs_the_message_to_ask_for_it(model, message, intent):
    model["answer"] = {"intent": "run", "values": {}}
    assert _read(message)["intent"] == intent


def test_a_plain_answer_still_counts_when_the_model_is_down(model):
    model["answer"] = RuntimeError("503 service unavailable")
    out = _read("12", asked="quantity")
    assert out["values"] == {"quantity": 12} and "503" in out["model_error"]
    out = _read("a dozen", asked="quantity")
    assert out["values"] == {} and "quantity" in out["problems"]
    assert _read("claim.pdf", asked="order_form")["values"] == {}


def test_attached_files_travel_with_the_message(model):
    model["answer"] = "```json\n{\"values\": {\"customer\": \"C\"}}\n```"
    out = _read("", attachments=[{"upload_id": "u1", "filename": "a.pdf", "kind": "document"}])
    assert out["values"] == {"customer": "C"}
    parts = model["sent"]["messages"][1]["content"]
    assert parts[1]["type"] == "attachment" and parts[1]["upload_id"] == "u1"


def test_the_route_reads_a_message_and_starts_nothing(model, monkeypatch):
    import app.main
    from fastapi.testclient import TestClient

    from app.dependencies import get_mistral_client
    from app.routes import workflows

    monkeypatch.setattr(workflows, "get_workflow", lambda n: _definition() if n == "order_check" else None)
    app.main.app.dependency_overrides[get_mistral_client] = lambda: None
    try:
        client = TestClient(app.main.app, base_url="http://testserver")
        model["answer"] = {"values": {"customer": "Asha"}}
        ok = client.post("/api/workflows/order_check/inputs/read", json={"message": "Asha", "asked": "customer"})
        assert ok.status_code == 200 and ok.json()["values"] == {"customer": "Asha"}
        assert client.post("/api/workflows/nope/inputs/read", json={"message": "x"}).status_code == 404
        assert client.post("/api/workflows/order_check/inputs/read", json={}).status_code == 422
    finally:
        app.main.app.dependency_overrides.pop(get_mistral_client, None)
