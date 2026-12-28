"""Settings per workspace: which can differ, whose value is used, and applying them."""

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.app_settings import catalog, tool_service
from app.app_settings.core import Section, SettingDef, SettingsStore
from app.app_settings.registry import UI_KEYS
from app.app_settings.store import get_store
from app.auth import store as auth_store
from app.auth.context import Principal, set_process_workspace, unscoped, use_principal, use_workspace
from app.config import settings
from app.llm_routes import route_for

BASE = f"{settings.API_PREFIX}/settings"


@pytest.fixture(autouse=True)
def _clean_store():
    def clean():
        get_store().reset()
        get_store().clear_defaults()
        get_store().reset_workspaces()

    clean()
    yield
    clean()


# ── Levels ──────────────────────────────────────────────────────────────────

def test_every_platform_level_setting_says_why():
    for key, d in get_store().defs.items():
        assert d.scope in ("platform", "workspace")
        assert bool(d.scope_reason) == (d.scope == "platform"), key


def test_restart_env_only_and_shared_settings_are_platform_level():
    defs = get_store().defs
    for d in defs.values():
        if d.apply == "restart" or not d.editable or d.type == "secret":
            assert d.scope == "platform", d.key
    for key in ("TOOL_SERVICE_URL", "NEO4J_URI", "RUNNER_URL", "KNOWLEDGE_EMBED_MODEL",
                "GUIDANCE_AUTO_APPROVE", "MODEL_CATALOG_REFRESH_HOURS"):
        assert defs[key].scope == "platform", key
    for key in ("MISTRAL_ORCHESTRATOR_MODEL", "ROUTE_SPEC_AUTHOR_MODEL", "PLAN_REVIEW",
                "VAULT_ALLOW_REVEAL", *UI_KEYS):
        assert defs[key].scope == "workspace", key


def test_settings_with_a_change_hook_are_platform_level():
    """A hook rebuilds one shared object, so its setting cannot differ per workspace."""
    store = get_store()
    for keys, _fn in store._hooks:
        assert all(store.defs[k].scope == "platform" for k in keys), keys


def test_every_named_key_exists():
    from app.app_settings import levels

    store = get_store()
    assert {*levels.PLATFORM_KEYS, *levels.WORKSPACE_KEYS} <= set(store.defs)
    assert {*levels.WORKSPACE_SECTIONS, *levels.SECTION_REASONS} <= {s.id for s in store.sections}


# ── Whose value is used ─────────────────────────────────────────────────────

def test_a_workspace_uses_its_own_value_and_others_the_platforms():
    store, before = get_store(), settings.DECISION_CONCURRENCY
    assert store.update({"DECISION_CONCURRENCY": before + 1}, workspaces=["a"]) == ["DECISION_CONCURRENCY"]
    with use_workspace("a"):
        assert settings.DECISION_CONCURRENCY == before + 1
        with unscoped():
            assert settings.DECISION_CONCURRENCY == before
    with use_workspace("b"):
        assert settings.DECISION_CONCURRENCY == before
    assert settings.DECISION_CONCURRENCY == before

    store.update({"DECISION_CONCURRENCY": before + 2})  # the platform's: a keeps its own
    with use_workspace("a"):
        assert settings.DECISION_CONCURRENCY == before + 1
    with use_workspace("b"):
        assert settings.DECISION_CONCURRENCY == before + 2


def test_model_routes_and_model_lists_follow_the_workspace():
    get_store().update({"ROUTE_SPEC_AUTHOR_MODEL": "mistral-large-2512",
                        "AGENT_MODEL_CHOICES": ["m-1", "m-2"]}, workspaces=["a"])
    shipped = settings.agent_model_choices
    with use_workspace("a"):
        assert route_for("spec_author").model == "mistral-large-2512"
        assert settings.AGENT_MODEL_CHOICES == "m-1,m-2"
        assert settings.agent_model_choices == ["m-1", "m-2"]
    assert route_for("spec_author").model == "mistral-medium-2604"
    assert settings.agent_model_choices == shipped


def test_threads_and_tasks_and_a_workspaces_worker_keep_its_value():
    before = settings.DECISION_CONCURRENCY
    get_store().update({"DECISION_CONCURRENCY": before + 1}, workspaces=["a"])

    async def main():
        with use_workspace("a"):
            task = asyncio.create_task(asyncio.to_thread(lambda: settings.DECISION_CONCURRENCY))
        return await task

    assert asyncio.run(main()) == before + 1
    set_process_workspace("a")  # a per-workspace workflow worker
    try:
        assert settings.DECISION_CONCURRENCY == before + 1
    finally:
        set_process_workspace(None)


# ── The store ───────────────────────────────────────────────────────────────

def _store(path):
    defs = [SettingDef("X", "s", "X", "", type="int", default=1, scope="workspace"),
            SettingDef("Y", "s2", "Y", "", type="int", default=1, scope="workspace"),
            SettingDef("P", "s", "P", "", type="int", default=1)]
    store = SettingsStore([Section("s", "S", ""), Section("s2", "S2", "")], defs, path, "backend",
                          watch=False)
    store.install(object())
    return store


def test_a_platform_level_setting_is_refused_for_a_workspace(tmp_path):
    store = _store(tmp_path / "rs.json")
    with pytest.raises(ValueError, match="platform-level"):
        store.update({"X": 2, "P": 2}, workspaces=["a"])
    assert store.workspace_values("X") == {}  # nothing half-saved


def test_applying_everywhere_replaces_what_workspaces_had(tmp_path):
    store = _store(tmp_path / "rs.json")
    store.update({"X": 5, "Y": 5}, workspaces=["a", "b"])
    assert store.update({"X": 7}, everywhere=True) == ["X"]
    assert store.value("X") == 7 and store.workspace_values("X") == {}
    assert store.workspace_values("Y") == {"a": 5, "b": 5}
    # Already the platform's value, but a workspace differs: still a change.
    store.update({"X": 9}, workspaces=["a"])
    assert store.update({"X": 7}, everywhere=True) == ["X"]
    assert store.workspace_values("X") == {}


def test_the_platforms_value_is_not_kept_as_a_workspaces_own(tmp_path):
    store = _store(tmp_path / "rs.json")
    store.update({"X": 5}, workspaces=["a"])
    assert store.update({"X": 1}, workspaces=["a"]) == ["X"]
    assert store.workspace_values("X") == {}


def test_reset_by_workspace_section_and_key(tmp_path):
    store = _store(tmp_path / "rs.json")
    store.update({"X": 5, "Y": 5}, workspaces=["a", "b"])
    store.reset()  # the platform's values only
    assert store.workspace_values("X") == {"a": 5, "b": 5}
    assert store.reset_workspaces(["a"], section="s2") == ["Y"]
    assert store.reset_workspaces(["a"], keys=["X"]) == ["X"]
    assert store.workspace_values("X") == store.workspace_values("Y") == {"b": 5}
    assert store.reset_workspaces() == ["X", "Y"]


def test_workspace_values_survive_a_restart_and_reach_other_processes(tmp_path):
    path = tmp_path / "rs.json"
    api, worker = _store(path), _store(path)
    worker.workspace_of = lambda: "a"
    api.update({"X": 5}, workspaces=["a"])
    assert json.loads(path.read_text())["workspaces"] == {"a": {"X": 5}}
    time.sleep(0.01)
    worker.sync()
    assert worker.effective("X") == 5 and worker.value("X") == 1
    assert _store(path).workspace_values("X") == {"a": 5}


def test_capture_and_restore_put_back_both_levels(tmp_path):
    store = _store(tmp_path / "rs.json")
    store.update({"X": 3})
    store.update({"X": 5}, workspaces=["a"])
    seen = store.capture(["X"])
    store.update({"X": 8}, everywhere=True)
    store.update({"X": 9}, workspaces=["b"])
    store.restore(seen)
    assert store.value("X") == 3 and store.workspace_values("X") == {"a": 5}


# ── The API ─────────────────────────────────────────────────────────────────

ADMIN = Principal(kind="admin", id="adm", email="root@example.com", name="Root", session_id="s")
USER = Principal(kind="user", id="u", email="u@example.com", name="U", session_id="s",
                 workspace_id="a", workspace_name="Alpha", permissions=frozenset({"settings.view"}))


@pytest.fixture
def http(monkeypatch, tmp_path):
    """The routes, called as ``client.who``, with a real settings store as Tool Service."""
    from fastapi import FastAPI

    from app.routes import settings as routes

    remote = _store(tmp_path / "ts.json")

    async def get_settings():
        return json.loads(json.dumps(remote.export()))

    async def update(values, everywhere=False):
        return {"changed": remote.update(values, everywhere=everywhere)}

    async def update_workspaces(values, workspace_ids):
        return {"changed": remote.update(values, workspaces=workspace_ids)}

    async def reset(keys=None, section=None):
        return {"reset": remote.reset(keys=keys, section=section)}

    async def reset_workspaces(workspace_ids=None, keys=None, section=None):
        return {"reset": remote.reset_workspaces(workspace_ids, keys=keys, section=section)}

    for fn in (get_settings, update, update_workspaces, reset, reset_workspaces):
        monkeypatch.setattr(tool_service, fn.__name__, fn)
    monkeypatch.setattr(auth_store, "list_workspaces", lambda: [
        {"id": "a", "name": "Alpha", "disabled": False}, {"id": "b", "name": "Beta", "disabled": False}])

    app = FastAPI()
    app.include_router(routes.router, prefix=settings.API_PREFIX)
    client = TestClient(app)

    class AsPrincipal:
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            with use_principal(client.who):
                await self.inner(scope, receive, send)

    app.add_middleware(AsPrincipal)
    client.who, client.remote = ADMIN, remote
    return client


def _item(body, key):
    return next(i for s in body["sections"] for i in s["settings"] if i["key"] == key)


def test_apply_to_selected_workspaces_on_both_services(http):
    platform = settings.PLAN_REVIEW_MAX_ROUNDS
    r = http.put(BASE, json={"backend": {"PLAN_REVIEW_MAX_ROUNDS": platform + 1},
                             "tool_service": {"X": 4}, "workspace_ids": ["a", "b"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] == {"backend": ["PLAN_REVIEW_MAX_ROUNDS"], "tool_service": ["X"]}
    assert [w["name"] for w in body["workspaces"]] == ["Alpha", "Beta"]
    row = _item(body, "PLAN_REVIEW_MAX_ROUNDS")
    assert row["value"] == platform and row["workspace_values"] == {"a": platform + 1, "b": platform + 1}
    assert row["scope"] == "workspace"
    assert _item(body, "X")["workspace_values"] == {"a": 4, "b": 4}

    r = http.post(f"{BASE}/reset", json={"workspace_ids": ["a"]})
    assert r.json()["reset"] == {"backend": ["PLAN_REVIEW_MAX_ROUNDS"], "tool_service": ["X"]}
    assert _item(r.json(), "X")["workspace_values"] == {"b": 4}


def test_apply_to_every_workspace_can_replace_or_keep_their_own(http):
    platform = settings.PLAN_REVIEW_MAX_ROUNDS
    http.put(BASE, json={"backend": {"PLAN_REVIEW_MAX_ROUNDS": platform + 1}, "workspace_ids": ["a"]})
    keep = http.put(BASE, json={"backend": {"PLAN_REVIEW_MAX_ROUNDS": platform + 2}}).json()
    assert _item(keep, "PLAN_REVIEW_MAX_ROUNDS")["workspace_values"] == {"a": platform + 1}
    replace = http.put(BASE, json={"backend": {"PLAN_REVIEW_MAX_ROUNDS": platform + 3},
                                   "replace_workspace_values": True}).json()
    row = _item(replace, "PLAN_REVIEW_MAX_ROUNDS")
    assert row["value"] == platform + 3 and row["workspace_values"] == {}


@pytest.mark.parametrize("body,says", [
    ({"backend": {"PLAN_REVIEW": False}, "workspace_ids": []}, "at least one workspace"),
    ({"backend": {"PLAN_REVIEW": False}, "workspace_ids": ["nope"]}, "No such workspace"),
    ({"backend": {"TOOL_SERVICE_URL": "http://x"}, "workspace_ids": ["a"]}, "platform-level"),
])
def test_bad_targets_are_refused(http, body, says):
    r = http.put(BASE, json=body)
    assert r.status_code == 400 and says in r.json()["detail"]
    assert not get_store()._workspaces


def test_a_failing_tool_service_leaves_nothing_half_applied(http, monkeypatch):
    platform = settings.PLAN_REVIEW_MAX_ROUNDS
    http.put(BASE, json={"backend": {"PLAN_REVIEW_MAX_ROUNDS": platform + 1}, "workspace_ids": ["a"]})

    async def down(*_a, **_k):
        raise ConnectionError("down")

    monkeypatch.setattr(tool_service, "update_workspaces", down)
    monkeypatch.setattr(tool_service, "update", down)
    for extra in ({"workspace_ids": ["a", "b"]}, {"replace_workspace_values": True}, {}):
        r = http.put(BASE, json={"backend": {"PLAN_REVIEW_MAX_ROUNDS": platform + 2},
                                 "tool_service": {"X": 4}, **extra})
        assert r.status_code == 502
        assert get_store().value("PLAN_REVIEW_MAX_ROUNDS") == platform
        assert get_store().workspace_values("PLAN_REVIEW_MAX_ROUNDS") == {"a": platform + 1}


def test_a_user_sees_only_their_own_workspaces_values(http):
    platform = settings.PLAN_REVIEW_MAX_ROUNDS
    http.put(BASE, json={"backend": {"PLAN_REVIEW_MAX_ROUNDS": platform + 1},
                         "tool_service": {"X": 4}, "workspace_ids": ["a", "b"]})
    http.who = USER
    body = http.get(BASE).json()
    assert body["workspaces"] == [{"id": "a", "name": "Alpha", "disabled": False}]
    assert _item(body, "PLAN_REVIEW_MAX_ROUNDS")["value"] == platform
    assert _item(body, "PLAN_REVIEW_MAX_ROUNDS")["workspace_values"] == {"a": platform + 1}
    assert _item(body, "X")["workspace_values"] == {"a": 4}


def test_an_admin_signed_in_as_a_user_too_sees_every_workspace(http, monkeypatch):
    from app.auth import middleware

    async def admin_session(_jar, _user=None, *, user_known=False):
        return ADMIN

    monkeypatch.setattr(middleware, "_resolve_admin", admin_session)
    http.who = USER
    assert len(http.get(BASE).json()["workspaces"]) == 2


def test_the_interface_gets_its_workspaces_look(http, monkeypatch):
    from app.auth import middleware

    get_store().update({"UI_ACCENT": "violet", "CHAT_DEFAULT_MODEL": "m-ws"}, workspaces=["a"])
    shipped = get_store().value("UI_ACCENT")
    assert http.get(f"{BASE}/public").json()["ui"]["UI_ACCENT"] == shipped  # nobody signed in

    async def session(_kind, _token):
        return USER

    monkeypatch.setattr(middleware, "resolve", session)
    body = http.get(f"{BASE}/public").json()
    assert body["ui"]["UI_ACCENT"] == "violet" and body["models"]["chat_default_model"] == "m-ws"
    assert http.get(f"{BASE}/public?platform=true").json()["ui"]["UI_ACCENT"] == shipped


def test_deprecated_models_are_upgraded_in_workspaces_too(http, tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    monkeypatch.setenv("MODEL_CATALOG_PATH", str(path))
    path.write_text(json.dumps({"models": [
        {"id": "old-model", "deprecation": "2020-01-01T00:00:00Z",
         "deprecation_replacement_model": "new-model", "capabilities": {"completion_chat": True}},
        {"id": "new-model", "capabilities": {"completion_chat": True}}]}))
    get_store().update({"CHAT_DEFAULT_MODEL": "old-model"}, workspaces=["a"])
    report = asyncio.run(catalog.review(apply=True))
    assert [(u["key"], u["model"], u["workspace_id"]) for u in report["upgraded"]] == [
        ("CHAT_DEFAULT_MODEL", "new-model", "a")]
    assert get_store().workspace_values("CHAT_DEFAULT_MODEL") == {"a": "new-model"}


def test_a_deleted_workspaces_values_go_with_it(http):
    from app.routes.admin import _forget_settings

    http.put(BASE, json={"backend": {"PLAN_REVIEW": not settings.PLAN_REVIEW},
                         "tool_service": {"X": 4}, "workspace_ids": ["a", "b"]})
    asyncio.run(_forget_settings("a"))
    assert list(get_store()._workspaces) == ["b"] and http.remote.workspace_values("X") == {"b": 4}


def test_cleanup_resets_workspaces_values_too(http):
    from app.cleanup import targets

    http.put(BASE, json={"backend": {"PLAN_REVIEW": not settings.PLAN_REVIEW},
                         "tool_service": {"X": 4}, "workspace_ids": ["a", "b"]})
    assert asyncio.run(targets._count_settings()) == {"changed settings": 4}
    asyncio.run(targets._purge_settings())
    assert not get_store()._workspaces and not http.remote._workspaces
