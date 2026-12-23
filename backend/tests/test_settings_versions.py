"""Settings versions: named, complete configurations of both services."""

import pytest
from fastapi.testclient import TestClient

from app.app_settings import tool_service, versions
from app.app_settings.core import Section, SettingDef, SettingsStore
from app.app_settings.store import get_store
from app.config import settings
from app.llm_routes import route_for
from app.main import app


@pytest.fixture
def http(monkeypatch, tmp_path):
    """The API with a stand-in Tool Service that is a real settings store."""
    remote = SettingsStore([Section("t", "T", "")],
                           [SettingDef("T", "t", "T", "", type="int", default=1)],
                           tmp_path / "ts.json", "tool_service", watch=False)
    remote.install(object())

    async def get_settings():
        return remote.export()

    async def apply_version(values):
        changed, skipped = remote.apply_version({k: v for k, v in values.items() if k == "T"})
        return {"changed": changed, "skipped": skipped}

    monkeypatch.setattr(tool_service, "get_settings", get_settings)
    monkeypatch.setattr(tool_service, "apply_version", apply_version)
    store = get_store()

    def clean():
        store.reset()
        store.clear_defaults()
        versions._path().unlink(missing_ok=True)

    clean()
    client = TestClient(app)
    client.remote = remote
    yield client
    clean()


def _in_use(http, base):
    return [v["name"] for v in http.get(f"{base}/versions").json()["versions"] if v["in_use"]]


@pytest.fixture
def base():
    return f"{settings.API_PREFIX}/settings"


def test_save_switch_and_return(http, base):
    assert _in_use(http, base) == ["Default"]
    shipped = settings.UPLOAD_MAX_MB
    get_store().update({"UPLOAD_MAX_MB": 33})
    http.remote.update({"T": 7})
    assert _in_use(http, base) == []

    mine = http.post(f"{base}/versions", json={"name": " My  setup "}).json()["id"]
    assert _in_use(http, base) == ["My setup"]

    http.post(f"{base}/versions/large-models/apply")
    assert settings.UPLOAD_MAX_MB == shipped and http.remote.value("T") == 1
    assert settings.RAG_EXTRACTION_MODEL == "mistral-large-4"
    assert route_for("database_query").model == "mistral-large-4"

    body = http.post(f"{base}/versions/{mine}/apply").json()
    assert body["skipped"] == []
    assert settings.UPLOAD_MAX_MB == 33 and http.remote.value("T") == 7
    assert route_for("database_query").model == "mistral-medium-2604"

    http.post(f"{base}/versions/default/apply")
    assert _in_use(http, base) == ["Default"] and settings.UPLOAD_MAX_MB == shipped


def test_versions_and_saved_defaults_do_not_disturb_each_other(http, base):
    shipped = settings.UPLOAD_MAX_MB
    get_store().update({"UPLOAD_MAX_MB": 33})
    get_store().save_defaults()
    http.post(f"{base}/versions/default/apply")
    assert settings.UPLOAD_MAX_MB == shipped and _in_use(http, base) == ["Default"]
    get_store().reset()
    assert settings.UPLOAD_MAX_MB == 33, "the saved default is still what Reset returns to"


def test_overwrite_delete_and_what_is_refused(http, base):
    mine = http.post(f"{base}/versions", json={"name": "A"}).json()["id"]
    for name in ("a", "DEFAULT", "  ", "x" * 61):
        assert http.post(f"{base}/versions", json={"name": name}).status_code == 400
    get_store().update({"UPLOAD_MAX_MB": 44})
    http.put(f"{base}/versions/{mine}")
    assert versions.get(mine)["values"]["backend"]["UPLOAD_MAX_MB"] == 44
    assert http.delete(f"{base}/versions/{mine}").status_code == 200
    assert settings.UPLOAD_MAX_MB == 44
    assert http.post(f"{base}/versions/{mine}/apply").status_code == 404
    assert http.delete(f"{base}/versions/default").status_code == 400
    assert http.put(f"{base}/versions/large-models").status_code == 400


def test_nothing_changes_when_the_tool_service_is_down(http, base, monkeypatch):
    async def down(values):
        raise ConnectionError("down")

    monkeypatch.setattr(tool_service, "apply_version", down)
    before = settings.RAG_EXTRACTION_MODEL
    assert http.post(f"{base}/versions/large-models/apply").status_code == 502
    assert settings.RAG_EXTRACTION_MODEL == before


def test_versions_hold_no_secrets_or_deployment_values(http, base, monkeypatch):
    store = get_store()
    monkeypatch.setitem(store._baseline, "TOOL_SERVICE_URL", "http://elsewhere")
    values = versions.snapshot(store.export()["sections"])["backend"]
    assert "TOOL_SERVICE_URL" not in values
    assert not [k for k in values if store.defs[k].type == "secret"]


def test_the_built_in_versions_only_name_real_settings():
    store = get_store()
    for v in versions.BUILTIN:
        _, skipped = store.apply_version(v["values"]["backend"])
        assert skipped == []
    store.reset()
