"""An o2c_customer_onboarding run failed at its first step: "The read operation timed out".

The agent had been given the document library of the very input its prompt already
carried in full. An agent with a library can only be run by Mistral's agent runtime:
a 120 s limit, one try, no other model, and no images. Now such a step runs without
the library; the library is attached only when a document does not fit the prompt;
and an agent that does need the runtime gets the Settings limit and a second try.
"""

import asyncio
from types import SimpleNamespace
from unittest import mock

import pytest

from app.services.workflow_engine import agent_call, step_runners
from app.services.workflow_engine.models import StepType, WorkflowStep
from app.workflow_inputs import documents, schema
from tests.test_workflow_inputs import REF, _definition, _upload, mistral  # noqa: F401 — fixture

LIB = REF["$document"]["library_id"]
FN = {"type": "function", "function": {"name": "look_up"}}


def _library(*ids):
    return {"type": "document_library", "library_ids": list(ids)}


def _profile(*tools, **over):
    return {"version": 1, "model": "mistral-large-latest", "instructions": "Read.", "tools": list(tools),
            "guardrails": [], "completion_args": {}, "handoffs": False, "provider": "mistral",
            "portable": all(t["type"] == "function" for t in tools), **over}


# ── Which libraries an agent can do without ──────────────────────────────────


@pytest.mark.parametrize("tools, unneeded, kept", [
    ([_library("a")], {"a"}, []),
    ([_library("a", "b"), FN], {"a", "b"}, [FN]),
    ([_library("a", "policies")], {"a"}, None),                  # it searches its own library too
    ([_library("a"), {"type": "code_interpreter"}], {"a"}, None),  # needs the runtime anyway
    ([FN], {"a"}, None)])
def test_a_definition_without_the_libraries_a_call_does_not_need(tools, unneeded, kept):
    light = agent_call.without_libraries(_profile(*tools), unneeded)
    assert (light and light["tools"]) == kept
    assert light is None or light["portable"]


@pytest.mark.parametrize("over", [{"handoffs": True}, {"provider": "openai"}])
def test_an_agent_that_hands_off_or_runs_elsewhere_is_left_alone(over):
    assert agent_call.without_libraries(_profile(_library("a"), **over), {"a"}) is None


# ── The step ─────────────────────────────────────────────────────────────────


def _run(monkeypatch, tools, *, text="Claim 42.", errors=(), local=True, step_type=StepType.AGENT):
    """Run one agent step that reads a document; returns (result, chat calls, conversation calls)."""
    documents._TEXT_CACHE.clear()
    chats, talks, failing = [], [], list(errors)

    def answer(log, reply):
        def call(**kw):
            log.append(kw)
            if failing:
                raise Exception(failing.pop(0))
            return reply
        return call

    said = SimpleNamespace(content='{"claim": 42}', tool_calls=None)
    client = SimpleNamespace(
        chat=SimpleNamespace(complete=answer(chats, SimpleNamespace(
            choices=[SimpleNamespace(message=said, finish_reason="stop")]))),
        beta=SimpleNamespace(conversations=SimpleNamespace(start=answer(talks, SimpleNamespace(
            conversation_id="c1", outputs=[SimpleNamespace(type="message.output", content='{"claim": 42}')]))),
            libraries=SimpleNamespace(documents=SimpleNamespace(
                text_content=mock.Mock(side_effect=text if isinstance(text, Exception) else None,
                                       return_value=mock.Mock(text=text))))))
    prof = _profile(*tools)
    monkeypatch.setattr(agent_call, "TRANSIENT_WAIT", 0)
    monkeypatch.setattr(agent_call, "profile", lambda *a: prof)
    monkeypatch.setattr("app.agents_runtime.serving.target", lambda ref: None if local else "ag_m")
    monkeypatch.setattr("app.agents_runtime.serving.profile", lambda ref: prof)
    monkeypatch.setattr("app.dependencies.get_mistral_client", lambda: client)
    monkeypatch.setattr(documents, "_client", lambda: client)
    monkeypatch.setattr(documents, "_input_libraries", lambda ids: set())
    monkeypatch.setattr(step_runners, "_resolve_agent_id", lambda c, a: "local_reader")
    monkeypatch.setattr("app.rules.store.rules_for_agent", lambda agent_id: [])
    if local:
        monkeypatch.setattr("app.services.local_conversations._canonical_agent", lambda a: a)
        monkeypatch.setattr("app.services.local_conversations.create",
                            lambda a, **k: {"id": "lconv_1", "agent_id": a, "summarised_upto": 0})
        monkeypatch.setattr("app.services.local_conversations.entries", lambda *a, **k: [])
        monkeypatch.setattr("app.services.local_conversations.add_entries", lambda *a: None)
        monkeypatch.setattr("app.services.local_conversations.delete", lambda *a: True)
    step_runners.CONVERSATION_ONLY_AGENTS.discard("local_reader")
    step = WorkflowStep(id="read", type=step_type, next_steps=[],
                        config={"agent_id": "local_reader", "query_template": "Read {{claim_form}}"})
    return asyncio.run(step_runners.run_step(step, {"claim_form": REF})), chats, talks


@pytest.mark.parametrize("local", [True, False])
def test_a_document_in_the_prompt_is_not_also_searched(monkeypatch, local):
    result, chats, talks = _run(monkeypatch, [_library(LIB)], local=local)
    assert result.status == "completed", result.error
    assert result.output["claim"] == 42 and talks == []
    assert "tools" not in chats[0] and "Claim 42." in str(chats[0]["messages"])
    assert chats[0]["timeout_ms"] == 180_000


def test_a_slow_answer_no_longer_fails_the_step(monkeypatch):
    result, chats, _ = _run(monkeypatch, [_library(LIB)], errors=["The read operation timed out"])
    assert result.status == "completed", result.error
    assert [c["model"] for c in chats] == ["mistral-large-latest", "mistral-medium-2604"]


def test_a_document_cut_short_in_the_prompt_is_still_searched(monkeypatch):
    result, chats, talks = _run(monkeypatch, [_library(LIB)], text="x" * (documents.MAX_PROMPT_CHARS + 1))
    assert result.status == "completed", result.error
    assert chats == [] and talks[0]["tools"] == [_library(LIB)]


def test_an_agent_on_the_runtime_gets_the_time_limit_and_a_second_try(monkeypatch):
    tools = [{"type": "code_interpreter"}]
    result, _, talks = _run(monkeypatch, tools, errors=["The read operation timed out"])
    assert result.status == "completed", result.error
    assert [t["timeout_ms"] for t in talks] == [180_000, 180_000]
    assert [t["model"] for t in talks] == ["mistral-large-latest", "mistral-medium-2604"]
    assert all(t["tools"] == tools for t in talks)


def test_an_agent_that_may_have_acted_elsewhere_is_not_asked_twice(monkeypatch):
    result, _, talks = _run(monkeypatch, [{"type": "connector", "connector_id": "mail"}],
                            errors=["The read operation timed out"])
    assert result.status == "failed" and "timed out" in result.error and len(talks) == 1


def test_a_document_that_cannot_be_read_stops_the_step(monkeypatch):
    result, chats, talks = _run(monkeypatch, [], text=RuntimeError("Status 503"))
    assert result.status == "failed" and "claim.pdf" in result.error and "503" in result.error
    assert chats == talks == []


def test_a_compiled_agent_step_has_room_for_two_calls():
    from app.services.mistral_workflows_compiler import AGENT_ACTIVITY_SECONDS

    assert AGENT_ACTIVITY_SECONDS * 1000 > 2 * agent_call.call_timeout_ms()


# ── Attaching ────────────────────────────────────────────────────────────────


@pytest.fixture
def attached(monkeypatch, mistral):  # noqa: F811
    state = {}

    async def real(client, ref):
        return ref

    async def set_attached(client, agent_id, library_id, on):
        state[agent_id] = on
        return True

    monkeypatch.setattr(documents, "_real_agent_id", real)
    monkeypatch.setattr(documents, "_set_attached", set_attached)
    return state


def test_a_short_document_leaves_the_agents_without_its_library(attached):
    assert _upload()["agent_ids"] == [] and attached == {}


def test_a_long_document_gives_them_the_library_to_search(monkeypatch, attached):
    async def read(*_):
        return "x" * (documents.MAX_PROMPT_CHARS + 1)

    monkeypatch.setattr(documents, "_wait_for_text", read)
    assert _upload()["agent_ids"] == ["ag_1", "ag_2"] and attached == {"ag_1": True, "ag_2": True}


def test_a_library_attached_before_is_taken_off_at_the_next_upload(attached):
    documents._save_library("claim_check", "claim_form", "lib1", ["ag_1"])
    assert _upload()["agent_ids"] == [] and attached == {"ag_1": False}


def test_a_library_of_another_runs_input_is_never_needed(attached):
    documents._save_library("claim_check", "claim_form", "lib1", [])
    assert documents.unneeded_libraries({"lib1", "policies"}, {}) == {"lib1"}


# ── File names ───────────────────────────────────────────────────────────────


def _reader(template):
    return WorkflowStep(id="store", type=StepType.TOOL, next_steps=[], config={"arguments": template})


def test_a_step_can_read_a_documents_name_apart_from_its_text(monkeypatch):
    client = mock.MagicMock()
    client.beta.libraries.documents.text_content.return_value = mock.Mock(text="Claim 42.")
    monkeypatch.setattr(documents, "_client", lambda: client)
    documents._TEXT_CACHE.clear()
    out = asyncio.run(documents.materialise({"claim_form": [REF], "email": "Dear all"}, _reader(
        {"a": "{{run_documents.claim_form.file_name}}", "b": "{{run_documents.email.file_name}}"})))
    assert out["run_documents"]["claim_form"]["file_name"] == "claim.pdf"
    assert out["run_documents"]["claim_form"]["files"][0]["text"] == "Claim 42."
    assert out["run_documents"]["email"]["file_name"] == "email.txt"


def test_reading_a_documents_name_reads_that_input():
    assert schema.refs_of(_reader("{{run_documents.claim_form.file_name}}")) == {"run_documents", "claim_form"}
    assert not schema.valid_name("run_documents")
