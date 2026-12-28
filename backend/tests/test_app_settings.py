"""Central settings: overrides, defaults, live application and the model catalog."""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.app_settings import catalog, tool_service
from app.app_settings.core import Section, SettingDef, SettingsStore, coerce
from app.app_settings.store import get_store
from app.config import resolve_agent_model, settings
from app.llm_routes import route_for


@pytest.fixture(autouse=True)
def _clean_store():
    get_store().reset()
    get_store().clear_defaults()
    yield
    get_store().reset()
    get_store().clear_defaults()


def test_override_applies_live_and_reset_restores_default():
    store = get_store()
    before = settings.DECISION_CONCURRENCY
    assert store.update({"DECISION_CONCURRENCY": before + 3}) == ["DECISION_CONCURRENCY"]
    assert settings.DECISION_CONCURRENCY == before + 3
    assert store.describe("DECISION_CONCURRENCY")["source"] == "override"

    store.reset(section="concurrency")
    assert settings.DECISION_CONCURRENCY == before
    assert store.describe("DECISION_CONCURRENCY")["source"] != "override"


def test_overrides_persist_to_disk(tmp_path):
    path = tmp_path / "rs.json"
    defs = [SettingDef("X", "s", "X", "", type="int", default=1)]
    store = SettingsStore([Section("s", "S", "")], defs, path, "backend")
    store.install(object())
    store.update({"X": 5})
    assert json.loads(path.read_text())["overrides"] == {"X": 5}

    again = SettingsStore([Section("s", "S", "")], defs, path, "backend")
    again.install(object())
    assert again.value("X") == 5


def _store(path, default=1):
    defs = [SettingDef("X", "s", "X", "", type="int", default=default)]
    store = SettingsStore([Section("s", "S", "")], defs, path, "backend", watch=False)
    store.install(object())
    return store


def test_saved_defaults_survive_a_rebuild_and_are_what_reset_returns_to(tmp_path):
    path = tmp_path / "rs.json"
    store = _store(path)
    store.update({"X": 5})
    assert store.save_defaults() == ["X"]
    row = store.describe("X")
    assert (row["value"], row["default"], row["source"], row["has_saved_default"]) == (
        5, 5, "saved_default", True)

    rebuilt = _store(path, default=2)  # new code, new shipped default, same volume
    assert rebuilt.value("X") == 5
    rebuilt.update({"X": 9})
    assert rebuilt.describe("X")["source"] == "override"
    rebuilt.reset()
    assert rebuilt.value("X") == 5

    assert rebuilt.clear_defaults() == ["X"]
    assert rebuilt.value("X") == 2 and rebuilt.describe("X")["source"] == "default"


def test_saving_the_shipped_value_as_default_forgets_the_saved_one(tmp_path):
    store = _store(tmp_path / "rs.json")
    store.update({"X": 5})
    store.save_defaults()
    store.update({"X": 1})  # differs from the saved default, equals the shipped one
    assert store.value("X") == 1
    store.save_defaults()
    assert store.value("X") == 1 and not store.is_saved("X")


def test_saved_defaults_reach_other_processes(tmp_path):
    path = tmp_path / "rs.json"
    api, worker = _store(path), _store(path)
    api.update({"X": 5})
    api.save_defaults()
    time.sleep(0.01)
    assert worker.sync() == ["X"] and worker.value("X") == 5
    api.clear_defaults()
    time.sleep(0.01)
    assert worker.sync() == ["X"] and worker.value("X") == 1


def test_a_saved_default_drives_live_settings_and_model_routes():
    store = get_store()
    before = settings.DECISION_CONCURRENCY
    store.update({"DECISION_CONCURRENCY": before + 1, "ROUTE_SPEC_AUTHOR_MODEL": "mistral-large-2512"})
    store.save_defaults()
    assert settings.DECISION_CONCURRENCY == before + 1
    assert route_for("spec_author").model == "mistral-large-2512"
    store.clear_defaults()
    assert settings.DECISION_CONCURRENCY == before
    assert route_for("spec_author").model == "mistral-medium-2604"


def test_saving_defaults_saves_nothing_when_the_tool_service_is_down(monkeypatch):
    from fastapi import HTTPException

    from app.routes import settings as routes

    async def down():
        raise ConnectionError("down")

    monkeypatch.setattr(tool_service, "save_defaults", down)
    get_store().update({"UI_ACCENT": "violet"})
    with pytest.raises(HTTPException) as err:
        asyncio.run(routes.save_defaults())
    assert err.value.status_code == 502
    assert get_store().is_overridden("UI_ACCENT")

    async def up():
        return {"saved": ["SYNTHESIS_WORKERS"]}

    async def ts_settings():
        return {"sections": []}

    monkeypatch.setattr(tool_service, "save_defaults", up)
    monkeypatch.setattr(tool_service, "get_settings", ts_settings)
    result = asyncio.run(routes.save_defaults())
    assert result["saved"] == {"backend": ["UI_ACCENT"], "tool_service": ["SYNTHESIS_WORKERS"]}


def test_route_override_wins_over_code_default():
    assert route_for("spec_author").model == "mistral-medium-2604"
    get_store().update({"ROUTE_SPEC_AUTHOR_MODEL": "mistral-large-2512",
                        "ROUTE_SPEC_AUTHOR_EFFORT": "omit",
                        "ROUTE_SPEC_AUTHOR_FALLBACK": "none"})
    route = route_for("spec_author")
    assert route.model == "mistral-large-2512"
    assert route.reasoning_effort is None
    assert route.fallback_model is None


def test_model_list_round_trips_as_comma_string():
    get_store().update({"AGENT_MODEL_CHOICES": ["a-model", "b-model", "a-model"]})
    assert settings.AGENT_MODEL_CHOICES == "a-model,b-model"
    assert settings.agent_model_choices == ["a-model", "b-model"]


def test_json_setting_is_validated_and_kept_compact():
    defn = SettingDef("J", "s", "Nav", "", type="json", default="")
    assert coerce(defn, "") == ""
    assert coerce(defn, {"order": ["/a"], "hidden": []}) == '{"order":["/a"],"hidden":[]}'
    assert coerce(defn, '{ "hidden": ["/b"] }') == '{"hidden":["/b"]}'
    with pytest.raises(ValueError):
        coerce(defn, "{not json")


def test_nav_layout_is_a_public_ui_setting():
    from app.app_settings.registry import UI_KEYS

    assert "UI_NAV_LAYOUT" in UI_KEYS
    get_store().update({"UI_NAV_LAYOUT": {"order": ["/settings", "/"], "hidden": ["/logs"]}})
    assert json.loads(get_store().value("UI_NAV_LAYOUT"))["hidden"] == ["/logs"]


def test_nav_layout_keeps_custom_sections_and_their_order():
    layout = {"sections": [{"id": "s-ops", "label": "Équipe Ops", "pages": ["/logs", "/agents"]},
                           {"id": "build", "label": "Create", "pages": ["/"]}],
              "hidden": []}
    get_store().update({"UI_NAV_LAYOUT": json.dumps(layout)})
    assert json.loads(get_store().value("UI_NAV_LAYOUT")) == layout
    get_store().update({"UI_NAV_LAYOUT": ""})
    assert get_store().value("UI_NAV_LAYOUT") == ""


def test_tier_labels_resolve_to_configured_models():
    get_store().update({"AGENT_MODEL_SMALL": "ministral-8b-latest",
                        "DEFAULT_AGENT_MODEL": "mistral-medium-latest"})
    assert resolve_agent_model("mistral-small-latest") == "ministral-8b-latest"
    assert resolve_agent_model("not-a-model") == "mistral-medium-latest"


def test_validation_rejects_bad_values_and_secrets():
    store = get_store()
    with pytest.raises(ValueError):
        store.update({"DECISION_CONCURRENCY": 0})
    with pytest.raises(ValueError):
        store.update({"MISTRAL_API_KEY": "sk-leak"})
    with pytest.raises(ValueError):
        store.update({"NOT_A_SETTING": 1})
    assert store.describe("MISTRAL_API_KEY")["value"] in ("", "••••••••")


def test_coerce_types():
    assert coerce(SettingDef("b", "s", "B", "", type="bool"), "off") is False
    assert coerce(SettingDef("f", "s", "F", "", type="model", allow_none=True), "None") == "none"
    with pytest.raises(ValueError):
        coerce(SettingDef("e", "s", "E", "", type="enum", options=("a",)), "b")


def _write_catalog(models):
    catalog._save({"fetched_at": time.time(), "source": "test", "models": models})


def test_model_status_flags_deprecated_unknown_and_incapable():
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    _write_catalog([
        {"id": "m-ok", "aliases": ["m-ok-latest"], "capabilities": {"completion_chat": True}},
        {"id": "m-old", "deprecation": future, "deprecation_replacement_model": "m-ok",
         "capabilities": {"completion_chat": True}},
        {"id": "m-gone", "deprecation": past, "capabilities": {"completion_chat": True}},
        {"id": "m-mod", "capabilities": {"moderation": True}},
    ])
    idx = catalog.index()
    assert catalog.model_status("m-ok-latest", "chat", idx)["status"] == "ok"
    assert catalog.model_status("m-old", "chat", idx)["replacement"] == "m-ok"
    assert catalog.model_status("m-gone", "chat", idx)["status"] == "retired"
    assert catalog.model_status("nope", "chat", idx)["status"] == "unknown"
    assert catalog.model_status("m-mod", "chat", idx)["status"] == "incapable"


def test_review_upgrades_deprecated_models(monkeypatch):
    future = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    _write_catalog([
        {"id": "new-large", "capabilities": {"completion_chat": True, "function_calling": True}},
        {"id": "old-large", "deprecation": future, "deprecation_replacement_model": "new-large",
         "capabilities": {"completion_chat": True, "function_calling": True}},
    ])
    get_store().update({"DEFAULT_AGENT_MODEL": "old-large"})

    async def unreachable():
        raise ConnectionError("down")

    monkeypatch.setattr(tool_service, "get_settings", unreachable)

    report = asyncio.run(catalog.review(apply=False))
    assert any(i["key"] == "DEFAULT_AGENT_MODEL" for i in report["issues"])
    assert settings.DEFAULT_AGENT_MODEL == "old-large"

    report = asyncio.run(catalog.review(apply=True))
    assert [(u["target"], u["key"], u["from"], u["model"]) for u in report["upgraded"]] == [
        ("backend", "DEFAULT_AGENT_MODEL", "old-large", "new-large")]
    assert settings.DEFAULT_AGENT_MODEL == "new-large"


def test_change_saved_by_another_process_is_picked_up(tmp_path):
    """Two stores on one file stand in for the API and the workflows worker."""
    path = tmp_path / "rs.json"
    defs = [SettingDef("X", "s", "X", "", type="int", default=1)]

    class Obj:  # a pydantic-like settings object with field X
        model_fields = {"X": type("F", (), {"default": 1})()}
        X = 1

    api = SettingsStore([Section("s", "S", "")], defs, path, "backend", watch=False)
    worker = SettingsStore([Section("s", "S", "")], defs, path, "backend", watch=False)
    obj = Obj()
    worker.install(obj)
    api.install(Obj())
    fired = []
    worker.on_change(["X"], lambda: fired.append(obj.X))

    api.update({"X": 7})
    time.sleep(0.01)
    assert worker.sync() == ["X"]
    assert obj.X == 7 and fired == [7]

    api.reset()
    assert worker.sync() == ["X"]
    assert obj.X == 1


def test_hook_runs_on_save_and_reset():
    calls = []
    store = get_store()
    store.on_change(["UPLOAD_MAX_MB"], lambda: calls.append(settings.UPLOAD_MAX_MB))
    try:
        store.update({"UPLOAD_MAX_MB": 33})
        store.reset(keys=["UPLOAD_MAX_MB"])
    finally:
        store._hooks.pop()  # the store is shared with the other tests
    assert calls == [33, 20]


def test_ui_settings_have_defaults_and_validate():
    store = get_store()
    assert store.value("UI_ACCENT") == "ember"
    assert store.value("UI_SIDEBAR_COLLAPSED") is True
    store.update({"UI_ACCENT": "violet"})
    assert store.value("UI_ACCENT") == "violet"
    with pytest.raises(ValueError):
        store.update({"UI_ACCENT": "neon"})


def test_every_setting_is_described():
    for key, defn in get_store().defs.items():
        assert defn.description.strip(), f"{key} has no description"
        assert defn.impact, f"{key} has no impact areas"
        assert defn.used_in, f"{key} has no code locations"


def test_every_guidance_and_process_knowledge_setting_is_on_the_settings_page():
    from app.config import Settings

    feature = [k for k in Settings.model_fields
               if k.startswith(("GUIDANCE_", "KNOWLEDGE_", "PROCESS_"))]
    missing = [k for k in feature if k not in get_store().defs]
    assert not missing, f"not on the Settings page: {missing}"


def test_guidance_switches_and_weights_apply_live():
    from app.knowledge import retrieval

    store = get_store()
    store.update({"GUIDANCE_GOAL_WEIGHT": 9.5, "GUIDANCE_PROCESS_RANKING": False})
    assert retrieval.weight("GUIDANCE_GOAL_WEIGHT") == 9.5
    assert settings.GUIDANCE_PROCESS_RANKING is False
    store.reset()
    assert retrieval.weight("GUIDANCE_GOAL_WEIGHT") == 6.0


def test_every_numeric_setting_has_bounds_and_what_they_mean():
    from app.app_settings.registry import EFFECTS

    store = get_store()
    for key, defn in store.defs.items():
        if defn.type not in ("int", "float"):
            continue
        assert defn.minimum is not None and defn.maximum is not None, f"{key} needs min and max"
        assert defn.low_effect and defn.high_effect, f"{key} needs min/max effects"
        row = store.describe(key)
        assert row["min_effect"] == defn.low_effect and row["max_effect"] == defn.high_effect
    assert not set(EFFECTS) - set(store.defs), "effects for settings that do not exist"
