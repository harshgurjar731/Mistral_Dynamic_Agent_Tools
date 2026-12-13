"""Mistral 2.0 phase 5: schema-checked JSON answers and the prompts registry.

No model and no registry is called: the client's ``_call`` and the SDK
client's ``beta.prompts`` are replaced.
"""

from types import SimpleNamespace

import pytest

from app import prompt_registry
from app.config import settings
from app.database import SessionLocal
from app.llm import client
from app.synthesis.layers.planning import cases_schema
from app.synthesis.pipeline import run_synthesis
from app.synthesis.prompts import common, testplan
from app.synthesis.spec import SynthesisSpec
from tests.samples import GOOD_WORD_COUNT, TOOL_SPEC

# ── Structured outputs ──────────────────────────────────────────────────────


def test_response_format_for_each_mode():
    assert client.response_format(False) is None
    assert client.response_format(True) == {"type": "json_object"}
    fmt = client.response_format({"name": "test_plan", "schema": {"type": "object"}})
    assert fmt == {"type": "json_schema",
                   "json_schema": {"name": "test_plan", "schema": {"type": "object"}, "strict": False}}


def test_complete_json_sends_the_schema(monkeypatch):
    sent = []

    def fake_call(route, model, messages, *, json_mode, use_effort):
        sent.append(json_mode)
        return '{"cases": []}', None

    monkeypatch.setattr(client, "_call", fake_call)
    data, _model = client.complete_json("testplan", [], schema={"type": "object"}, schema_name="test_plan")
    assert data == {"cases": []}
    assert sent == [{"name": "test_plan", "schema": {"type": "object"}}]

    monkeypatch.setattr(settings, "STRUCTURED_OUTPUTS", False)
    client.complete_json("testplan", [], schema={"type": "object"})
    assert sent[-1] is True, "the setting turns schemas off: plain JSON mode"


def test_a_refused_schema_is_asked_again_in_json_mode(monkeypatch):
    sent = []

    def fake_call(route, model, messages, *, json_mode, use_effort):
        sent.append(json_mode)
        if isinstance(json_mode, dict):
            raise RuntimeError("Status 400: response_format json_schema is not supported for this model")
        return '{"cases": [{"input": {"text": "a"}}]}', None

    monkeypatch.setattr(client, "_call", fake_call)
    data, model = client.complete_json("testplan", [], schema={"type": "object"})
    assert data["cases"][0]["input"] == {"text": "a"}
    assert model == client.route_for("testplan").model, "the same model, not the fallback"
    assert sent[1] is True


def test_the_test_plan_schema_is_built_from_the_tool_inputs():
    spec = SynthesisSpec.from_request(**TOOL_SPEC)
    schema = cases_schema(spec.input_schema)
    item = schema["properties"]["cases"]["items"]
    assert schema["required"] == ["cases"] and item["required"] == ["input"]
    assert item["properties"]["input"]["properties"] == spec.input_schema["properties"]


def test_the_test_plan_stage_asks_for_its_schema(clean_db, fake_llm):
    fake = fake_llm([GOOD_WORD_COUNT], {"testplan": {"cases": [{"input": {"text": "hello world"}}]}})
    result = run_synthesis(SynthesisSpec.from_request(**TOOL_SPEC), SessionLocal)
    assert result["status"] == "approved", result
    assert "text" in fake.schemas["testplan"]["properties"]["cases"]["items"]["properties"]["input"]["properties"]


# ── Prompts registry ────────────────────────────────────────────────────────


class FakePrompts:
    """``client.beta.prompts`` with two pages and per-alias versions."""

    def __init__(self, texts, fail=False):
        self.texts = texts  # (name, alias) → content
        self.fail = fail
        self.calls = []
        names = sorted({n for n, _ in texts})
        self.ids = {n: f"id-{i}" for i, n in enumerate(names)}

    def list(self, page_size=None, page_token=None):
        self.calls.append(("list", page_token))
        if self.fail:
            raise RuntimeError("connection refused")
        items = [SimpleNamespace(name=n, id=i) for n, i in self.ids.items()]
        items.append(SimpleNamespace(name="someone-elses-prompt", id="other"))
        half = len(items) // 2
        if page_token is None:
            return SimpleNamespace(result=SimpleNamespace(data=items[:half], next_page_token="p2"))
        return SimpleNamespace(result=SimpleNamespace(data=items[half:], next_page_token=None))

    def get(self, prompt_id, alias=None):
        self.calls.append(("get", prompt_id, alias))
        name = next(n for n, i in self.ids.items() if i == prompt_id)
        if (name, alias) not in self.texts:
            raise RuntimeError("Status 404: no version with this alias")
        return SimpleNamespace(definition=SimpleNamespace(content=self.texts[(name, alias)]))

    def create(self, **kwargs):
        self.calls.append(("create", kwargs))
        return SimpleNamespace(id="new-id")

    def create_version(self, **kwargs):
        self.calls.append(("create_version", kwargs))


@pytest.fixture
def registry(monkeypatch):
    def install(texts, alias="production", fail=False):
        prompts = FakePrompts(texts, fail)
        fake_client = SimpleNamespace(beta=SimpleNamespace(prompts=prompts))
        monkeypatch.setattr(prompt_registry, "_client", lambda: fake_client)
        monkeypatch.setattr(settings, "PROMPT_REGISTRY_ALIAS", alias)
        prompt_registry.clear()
        return prompts

    yield install
    prompt_registry.clear()


def test_off_by_default_and_never_called(monkeypatch):
    monkeypatch.setattr(prompt_registry, "_client", lambda: pytest.fail("the registry was called"))
    monkeypatch.setattr(settings, "PROMPT_REGISTRY_ALIAS", "")
    assert prompt_registry.text("testplan.system", "built-in") == "built-in"


def test_the_alias_version_is_used_and_cached(registry):
    prompts = registry({("tool-service.testplan.system", "production"): "registry text"})
    assert prompt_registry.text("testplan.system", "built-in") == "registry text"
    assert prompt_registry.text("testplan.system", "built-in") == "registry text"
    assert [c[0] for c in prompts.calls] == ["list", "list", "get"], "one listing (two pages), one fetch"


def test_missing_prompts_and_aliases_fall_back(registry):
    registry({("tool-service.testplan.system", "staging"): "staging only"})
    assert prompt_registry.text("testplan.system", "built-in") == "built-in"  # no production version
    assert prompt_registry.text("oracle.system", "oracle built-in") == "oracle built-in"  # no prompt


def test_an_unreachable_registry_falls_back_once_per_ttl(registry):
    prompts = registry({("tool-service.testplan.system", "production"): "x"}, fail=True)
    assert prompt_registry.text("testplan.system", "built-in") == "built-in"
    assert prompt_registry.text("testplan.system", "built-in") == "built-in"
    assert len(prompts.calls) == 1, "a failure is cached too"


def test_synthesis_prompts_come_from_the_registry(registry, clean_db, fake_llm):
    registry({("tool-service.testplan.system", "production"): "REGISTRY TESTPLAN",
              ("tool-service.common.prime_directive", "production"): "REGISTRY DIRECTIVE"})
    fake = fake_llm([GOOD_WORD_COUNT], {"testplan": {"cases": [{"input": {"text": "a b"}}]}})
    run_synthesis(SynthesisSpec.from_request(**TOOL_SPEC), SessionLocal)
    by_role = {role: messages for role, messages in fake.calls}
    assert by_role["testplan"][0]["content"] == "REGISTRY TESTPLAN"
    codegen_system = by_role["codegen"][0]["content"]
    assert "REGISTRY DIRECTIVE" in codegen_system and common.PRIME_DIRECTIVE not in codegen_system
    assert common.ENVELOPE in codegen_system, "sections without a registry version stay built-in"


def test_builtin_prompts_and_publish(registry):
    prompts = registry({("tool-service.testplan.system", "staging"): "old"})
    builtin = prompt_registry.builtin_prompts()
    assert builtin["testplan.system"] == testplan.SYSTEM
    assert set(builtin) >= {"oracle.system", "common.prime_directive", "common.http_rules"}

    versioned = prompt_registry.publish("testplan.system", "new text", "staging")
    created = prompt_registry.publish("oracle.system", "oracle text", "staging")
    assert versioned["action"] == "versioned" and created["action"] == "created"
    kinds = {c[0]: c[1] for c in prompts.calls if c[0] in ("create", "create_version")}
    assert kinds["create_version"] == {"prompt_id": prompts.ids["tool-service.testplan.system"],
                                       "definition": {"content": "new text"}, "aliases": ["staging"]}
    assert kinds["create"]["name"] == "tool-service.oracle.system"


def test_publish_script_lists_without_writing(capsys, monkeypatch):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "publish_prompts.py"
    spec = importlib.util.spec_from_file_location("publish_prompts", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(prompt_registry, "_client", lambda: pytest.fail("nothing is uploaded without --write"))
    assert module.main(["--only", "testplan.system"]) == 0
    assert "tool-service.testplan.system" in capsys.readouterr().out
