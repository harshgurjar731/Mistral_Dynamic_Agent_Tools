"""Every workspace's model list is read with its own key, and the model settings are
checked against — and fitted to — the list they are called with."""

import asyncio
import json
import time

import pytest

from app.app_settings import catalog, model_match, tool_service
from app.app_settings.store import get_store
from app.auth import store as auth_store
from app.auth.context import use_workspace
from app.config import settings

PUBLIC, DEV = "https://api.mistral.ai", "https://dev.example"


def _card(name, *aliases, chat=True, tools=True, **extra):
    caps = {"completion_chat": chat, "function_calling": tools, **extra.pop("caps", {})}
    return {"id": name, "aliases": list(aliases), "capabilities": caps, **extra}


FULL = [_card("mistral-large-4", caps={"reasoning": True}), _card("mistral-large-latest"),
        _card("mistral-medium-2604", "mistral-medium-latest", "mistral-medium-3.5", "magistral-medium-latest"),
        _card("mistral-medium-latest", "mistral-medium-2604", "mistral-medium-3.5", "magistral-medium-latest"),
        _card("mistral-small-2603", "mistral-small-latest"), _card("mistral-small-latest", "mistral-small-2603"),
        _card("codestral-latest", "mistral-code-latest"),
        _card("mistral-embed", chat=False, tools=False),
        _card("mistral-ocr-latest", chat=False, caps={"ocr": True}),
        _card("voxtral-mini-latest", chat=False, caps={"audio_transcription": True}),
        _card("voxtral-small-latest", caps={"audio": True}),
        _card("mistral-moderation-2603", chat=False, tools=False, caps={"moderation": True})]
#: A development server: fewer models, no large one.
FEW = [_card("mistral-medium-latest"), _card("mistral-small-latest"), _card("codestral-latest")]


@pytest.fixture(autouse=True)
def world(monkeypatch):
    """Default (the platform's key), dev (its own key and URL) and broken (a refused key)."""
    keys = {"default": settings.MISTRAL_API_KEY, "dev": "dev-key", "broken": "bad-key"}
    urls = {"default": PUBLIC, "dev": DEV, "broken": PUBLIC}
    monkeypatch.setattr(auth_store, "list_workspaces", lambda: [
        {"id": i, "name": i.title(), "disabled": False} for i in keys])
    monkeypatch.setattr(auth_store, "workspace_key", keys.get)
    monkeypatch.setattr(auth_store, "workspace_base_url", urls.get)
    answers = {(settings.MISTRAL_API_KEY, PUBLIC): FULL, ("dev-key", DEV): FEW}
    calls = []

    async def fetch(key, base):
        calls.append((key, base))
        if (key, base) not in answers:
            raise RuntimeError("Mistral returned 401: Unauthorized")
        return {"fetched_at": time.time(), "source": base, "error": None,
                "models": [catalog._normalise(c) for c in answers[key, base]]}

    async def no_tool_service():
        raise ConnectionError("down")

    monkeypatch.setattr(catalog, "fetch", fetch)
    monkeypatch.setattr(tool_service, "get_settings", no_tool_service)
    yield type("World", (), {"answers": answers, "calls": calls, "keys": keys})
    get_store().reset()
    get_store().reset_workspaces()


def _ids(ws):
    return {m["id"] for m in catalog.load(ws)["models"]}


def test_each_workspace_is_read_with_its_own_key_and_url(world):
    report = asyncio.run(catalog.refresh())
    # The platform and Default share a key: one call, not two.
    assert sorted(world.calls) == sorted([(settings.MISTRAL_API_KEY, PUBLIC), ("dev-key", DEV),
                                          ("bad-key", PUBLIC)])
    assert "mistral-large-4" in _ids(None) and _ids("default") == _ids(None)
    assert _ids("dev") == {"mistral-medium-latest", "mistral-small-latest", "codestral-latest"}
    rows = {r["workspace_id"]: r for r in report["lists"]}
    assert rows["default"]["shared"] and not rows["dev"]["shared"]
    # A key that fails is reported, and claims nothing about any model.
    assert "401" in rows["broken"]["error"] and rows["dev"]["error"] is None
    assert _ids("broken") == set()
    assert catalog.model_status("anything", "chat", catalog.index(catalog.load("broken")))["status"] == "unchecked"


def test_code_working_for_a_workspace_gets_its_list():
    from app.core import decision

    asyncio.run(catalog.refresh())
    assert "mistral-large-4" in catalog.index()
    assert decision._served("mistral-large-4", "mistral-medium-2604") == "mistral-large-4"
    with use_workspace("dev"):
        assert "mistral-large-4" not in catalog.index()
        assert decision.reasoning_capable("mistral-large-4") is None
        assert decision._served("mistral-large-4", "mistral-medium-latest") is None
    with use_workspace("never-read"):
        assert "mistral-large-4" in catalog.index()


def test_one_workspace_can_be_refreshed_alone_and_keeps_its_models_when_that_fails(world):
    asyncio.run(catalog.refresh(["dev"]))
    assert world.calls == [("dev-key", DEV)] and catalog.load(None)["models"] == []
    world.answers.clear()
    with pytest.raises(RuntimeError, match="401"):
        asyncio.run(catalog.refresh(["dev"]))
    assert "mistral-medium-latest" in _ids("dev") and "401" in catalog.load("dev")["error"]
    catalog.forget("dev")
    assert not catalog.has_own("dev")


def test_the_file_of_an_older_version_is_the_platforms_list(world):
    catalog._path().write_text(json.dumps({"fetched_at": time.time(), "source": "x", "models": FULL}))
    assert "mistral-large-4" in _ids(None) and _ids("dev") == _ids(None)
    assert catalog._any_stale()  # the workspaces' own were never read
    asyncio.run(catalog.refresh())
    assert "mistral-large-4" not in _ids("dev")


def test_models_a_workspace_cannot_use_are_replaced_there_only(monkeypatch):
    before = {k: get_store().value(k) for k in get_store().defs}
    report = asyncio.run(catalog.refresh())
    assert {k: get_store().value(k) for k in get_store().defs} == before  # the platform's all work
    assert {u["workspace_id"] for u in report["upgraded"]} == {"dev"}
    with use_workspace("dev"):
        assert settings.MISTRAL_ORCHESTRATOR_MODEL == "mistral-medium-latest"
        assert settings.AGENT_MODEL_SMALL == "mistral-small-latest"  # worked, so untouched
        # The fallback is never the model it backs up.
        assert settings.ORCHESTRATOR_FALLBACK_MODEL == "mistral-small-latest"
        assert set(settings.agent_model_choices) == {
            "mistral-medium-latest", "mistral-small-latest", "codestral-latest"}
        idx = catalog.index()
        for key, d in get_store().defs.items():
            if d.key.startswith("ROUTE_") and d.type == "model":
                value = get_store().effective(key)
                assert value in idx and "codestral" not in value or value == "none", (key, value)
    # Nothing on that list reads documents: said, not guessed.
    left = {i["key"] for i in report["issues"] if i.get("workspace_id") == "dev"}
    assert "KNOWLEDGE_OCR_MODEL" in left and "CHAT_DEFAULT_MODEL" not in left
    # A second refresh has nothing more to do.
    assert asyncio.run(catalog.refresh())["upgraded"] == []


def test_switched_off_it_only_warns():
    get_store().update({"AUTO_MATCH_MODELS": False})
    report = asyncio.run(catalog.refresh())
    assert report["upgraded"] == [] and get_store()._workspaces == {}
    assert any(i["key"] == "MISTRAL_ORCHESTRATOR_MODEL" and i["workspace_id"] == "dev"
               and i["status"] == "unknown" for i in report["issues"])


def test_a_deprecated_model_is_left_alone_unless_mistral_names_another(world):
    get_store().update({"CHAT_DEFAULT_MODEL": "old-chat", "RAG_EXTRACTION_MODEL": "old-rag",
                        "AUTO_UPGRADE_DEPRECATED_MODELS": True})
    later = "2099-01-01T00:00:00Z"
    world.answers[settings.MISTRAL_API_KEY, PUBLIC] = FULL + [
        _card("old-chat", deprecation=later, deprecation_replacement_model="mistral-large-latest"),
        _card("old-rag", deprecation=later)]
    asyncio.run(catalog.refresh(["default"]))
    assert get_store().value("CHAT_DEFAULT_MODEL") == "mistral-large-latest"
    assert get_store().value("RAG_EXTRACTION_MODEL") == "old-rag"


def test_an_odd_answer_changes_nothing(world):
    world.answers[settings.MISTRAL_API_KEY, PUBLIC] = []
    assert asyncio.run(catalog.refresh())["upgraded"] and get_store()._overrides == {}
    assert "mistral-medium-latest" in _ids("dev")


def test_other_providers_and_the_embedding_model_are_never_swapped(world):
    get_store().update({"AGENT_MODEL_CHOICES": ["openai:gpt-5", "gone-model"]}, workspaces=["dev"])
    world.answers[settings.MISTRAL_API_KEY, PUBLIC] = [c for c in FULL if c["id"] != "mistral-embed"]
    report = asyncio.run(catalog.refresh())
    with use_workspace("dev"):
        assert settings.agent_model_choices == ["openai:gpt-5", "mistral-medium-latest"]
    assert settings.KNOWLEDGE_EMBED_MODEL == "mistral-embed"
    assert any(i["key"] == "KNOWLEDGE_EMBED_MODEL" for i in report["issues"])


@pytest.mark.parametrize("wanted,on_list,expected", [
    ("mistral-large-4", ["mistral-large-latest", "mistral-medium-latest"], "mistral-large-latest"),
    ("mistral-large-4", ["mistral-small-latest", "mistral-medium-2604", "codestral-latest"], "mistral-medium-2604"),
    ("mistral-small-latest", ["ministral-8b-latest", "mistral-large-latest"], "ministral-8b-latest"),
    ("something-new", ["zai-glm-5", "mistral-medium-latest"], "mistral-medium-latest"),
    ("mistral-medium-latest", ["codestral-latest"], "codestral-latest"),
])
def test_the_closest_model_is_chosen(wanted, on_list, expected):
    idx = catalog.index({"models": [_card(n) for n in on_list]})
    assert model_match.choose({"key": "X_MODEL", "capability": "chat"}, wanted, idx)[0] == expected


def test_the_latest_name_wins_over_the_dated_one_whichever_is_listed_first():
    idx = catalog.index({"models": [_card("mistral-large-2512", "mistral-large-latest"),
                                    _card("mistral-large-latest", "mistral-large-2512")]})
    assert model_match.choose({"key": "X_MODEL"}, "mistral-large-4", idx)[0] == "mistral-large-latest"


# ── The routes ──────────────────────────────────────────────────────────────

@pytest.fixture
def http():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.auth.context import Principal, use_principal
    from app.routes import settings as routes

    app = FastAPI()
    app.include_router(routes.router, prefix=settings.API_PREFIX)
    client = TestClient(app)
    admin = Principal(kind="admin", id="1", email="a@x", name="A", session_id="s")

    class As:
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            with use_principal(client.who):
                await self.inner(scope, receive, send)

    app.add_middleware(As)
    client.who = admin
    client.user = Principal(kind="user", id="2", email="u@x", name="U", session_id="t", workspace_id="dev",
                            workspace_name="Dev")
    return client


BASE = f"{settings.API_PREFIX}/settings"


def test_the_page_gets_every_list_and_the_status_in_each(http):
    get_store().update({"AUTO_MATCH_MODELS": False})
    assert http.post(f"{BASE}/models/refresh").status_code == 200
    body = http.get(BASE).json()
    lists = {c["workspace_id"]: c for c in body["catalogs"]}
    assert lists["dev"]["own"] and lists["dev"]["model_count"] == 3 and not lists["default"]["own"]
    row = next(i for s in body["sections"] for i in s["settings"] if i["key"] == "CHAT_DEFAULT_MODEL")
    assert row["model_status"]["mistral-large-4"]["status"] == "ok"
    assert row["workspace_model_status"]["dev"]["mistral-large-4"]["status"] == "unknown"
    assert "default" not in row["workspace_model_status"]
    assert http.get(f"{BASE}/models/catalog?workspace_id=dev").json()["model_count"] == 3
    assert http.post(f"{BASE}/models/refresh", json={"workspace_ids": ["nope"]}).status_code == 400


def test_matching_shows_first_and_saves_when_asked(http):
    get_store().update({"AUTO_MATCH_MODELS": False})
    http.post(f"{BASE}/models/refresh")
    shown = http.post(f"{BASE}/models/match", json={"workspace_ids": ["dev"]}).json()
    assert shown["changes"] and get_store()._workspaces == {}
    assert any(u["key"] == "KNOWLEDGE_OCR_MODEL" for u in shown["unmatched"])
    done = http.post(f"{BASE}/models/match", json={"workspace_ids": ["dev"], "apply": True}).json()
    assert done["changes"] == shown["changes"] and done["failed"] == []
    assert get_store().workspace_values("CHAT_DEFAULT_MODEL") == {"dev": "mistral-medium-latest"}
    assert http.post(f"{BASE}/models/match", json={"workspace_ids": ["dev"]}).json()["changes"] == []


def test_a_user_sees_only_their_own_workspaces_list(http, monkeypatch):
    from app.auth import middleware

    async def nobody(*_a, **_k):
        return None

    monkeypatch.setattr(middleware, "_resolve_admin", nobody)
    http.post(f"{BASE}/models/refresh")
    http.who = http.user
    assert http.get(f"{BASE}/models/catalog").json()["model_count"] == 3
    assert http.get(f"{BASE}/models/catalog?workspace_id=default").status_code == 404
    assert [c["workspace_id"] for c in http.get(BASE).json()["catalogs"]] == ["dev"]
