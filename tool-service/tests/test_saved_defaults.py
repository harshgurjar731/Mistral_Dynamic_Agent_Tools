"""Settings page → "Save as my defaults": kept in the settings file, reset returns to them."""

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.llm.routes import route_for
from app.main import app
from app.runtime_settings import get_store


@pytest.fixture(autouse=True)
def _clean_store():
    get_store().reset()
    get_store().clear_defaults()
    yield
    get_store().reset()
    get_store().clear_defaults()


def _item(payload, key):
    return next(i for s in payload["sections"] for i in s["settings"] if i["key"] == key)


def test_save_reset_and_clear_defaults_through_the_api():
    http = TestClient(app)
    shipped = settings.SANDBOX_TIMEOUT_SECONDS
    http.put("/settings", json={"values": {"SANDBOX_TIMEOUT_SECONDS": 70,
                                           "ROUTE_CODEGEN_MODEL": "mistral-large-2512"}})
    body = http.post("/settings/defaults").json()
    assert sorted(body["saved"]) == ["ROUTE_CODEGEN_MODEL", "SANDBOX_TIMEOUT_SECONDS"]
    assert _item(body, "SANDBOX_TIMEOUT_SECONDS")["source"] == "saved_default"

    http.put("/settings", json={"values": {"SANDBOX_TIMEOUT_SECONDS": 90}})
    http.post("/settings/reset", json={})
    assert settings.SANDBOX_TIMEOUT_SECONDS == 70
    assert route_for("codegen").model == "mistral-large-2512"

    http.delete("/settings/defaults")
    assert settings.SANDBOX_TIMEOUT_SECONDS == shipped
    assert route_for("codegen").model == "mistral-medium-2604"


def test_a_version_becomes_the_whole_configuration():
    http = TestClient(app)
    shipped = settings.SANDBOX_MEMORY_MB
    http.put("/settings", json={"values": {"SANDBOX_MEMORY_MB": 1024}})
    body = http.put("/settings/version", json={"values": {
        "SANDBOX_TIMEOUT_SECONDS": 70, "GONE_SETTING": 1, "SANDBOX_USER": None}}).json()
    assert sorted(body["changed"]) == ["SANDBOX_MEMORY_MB", "SANDBOX_TIMEOUT_SECONDS"]
    assert "GONE_SETTING" in body["skipped"]
    assert settings.SANDBOX_TIMEOUT_SECONDS == 70 and settings.SANDBOX_MEMORY_MB == shipped
