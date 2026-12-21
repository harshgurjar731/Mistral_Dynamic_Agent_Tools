"""Each workspace's Mistral environment and base URL, chosen when it is created.

No Mistral calls: the key check is stubbed and records the URL it was asked about.
"""

import os
import tempfile

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import dependencies
from app.auth import context, mistral_keys, store, workers
from app.auth.mistral_keys import BadBaseUrl, KeyCheck
from app.auth.store import AuthError
from app.config import settings

KEY_A = "a" * 20 + "AAAA"
KEY_B = "b" * 20 + "BBBB"
SERVERLESS = "https://api.mistral.ai"
DEVELOPMENT = "https://dev-api.mistral.example"


@pytest.fixture
def ws_db(monkeypatch):
    """A fresh auth database; a key is accepted only at the URL it is registered for."""
    import app.auth.models  # noqa: F401
    from app.database import Base

    path = os.path.join(tempfile.mkdtemp(prefix="wsurl_"), "auth.db")
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(store, "SessionLocal", sessionmaker(bind=engine))
    valid_at = {KEY_A: SERVERLESS, KEY_B: DEVELOPMENT}
    asked: list[tuple[str, str]] = []

    def verify(key, base_url=None):
        asked.append((key, base_url))
        if valid_at.get(key.strip()) == (base_url or SERVERLESS):
            return KeyCheck(True, "valid", "ok", 3)
        return KeyCheck(False, "invalid", "Mistral rejected this key.")

    monkeypatch.setattr(mistral_keys, "verify", verify)
    monkeypatch.setattr(mistral_keys, "same_workspace", lambda old, new, base_url=None: None)
    monkeypatch.setattr(settings, "MISTRAL_API_KEY", "platform-key-" + "x" * 20)
    monkeypatch.setattr(settings, "MISTRAL_API_BASE_URL", SERVERLESS)
    monkeypatch.setattr(settings, "MISTRAL_SERVERLESS_BASE_URL", SERVERLESS)
    monkeypatch.setattr(settings, "MISTRAL_DEVELOPMENT_BASE_URL", DEVELOPMENT)
    store._key_cache.clear()
    yield asked
    store._key_cache.clear()


# ── The URL itself ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("given, stored", [
    ("https://api.mistral.ai", "https://api.mistral.ai"),
    ("https://api.mistral.ai/", "https://api.mistral.ai"),
    ("https://api.mistral.ai/v1", "https://api.mistral.ai"),
    ("  https://dev.example.com/mistral/v1/ ", "https://dev.example.com/mistral"),
    ("http://localhost:8080", "http://localhost:8080"),
])
def test_a_base_url_is_stored_without_slash_or_v1(given, stored):
    assert mistral_keys.normalise_base_url(given) == stored


@pytest.mark.parametrize("bad", [
    "", "api.mistral.ai", "ftp://api.mistral.ai", "https://", "http://api.mistral.ai",
    "https://api.mistral.ai/?x=1", "https://user:pw@api.mistral.ai",
])
def test_an_unusable_base_url_is_refused(bad):
    # Plain http only to this machine: the key travels with every request.
    with pytest.raises(BadBaseUrl):
        mistral_keys.normalise_base_url(bad)


def test_the_environments_are_prefilled_from_the_platform_settings(ws_db):
    out = store.mistral_environments()
    assert out["default"] == "serverless"
    assert {e["id"]: e["suggested_url"] for e in out["environments"]} == {
        "serverless": SERVERLESS, "development": DEVELOPMENT}


# ── Creating a workspace ────────────────────────────────────────────────────

def test_a_workspace_takes_its_environments_suggested_url(ws_db):
    ws = store.create_workspace(name="Dev team", api_key=KEY_B, environment="development")
    assert (ws["mistral_environment"], ws["mistral_base_url"]) == ("development", DEVELOPMENT)
    assert ws["base_url_inherited"] is False
    # The key was checked at the development URL, not the platform's.
    assert ws_db[-1] == (KEY_B, DEVELOPMENT)
    assert store.workspace_base_url(ws["id"]) == DEVELOPMENT


def test_an_edited_url_is_the_one_saved(ws_db):
    ws = store.create_workspace(name="Proxy team", api_key=KEY_B, environment="development",
                                base_url=DEVELOPMENT + "/v1/")
    assert ws["mistral_base_url"] == DEVELOPMENT


def test_a_key_from_another_environment_is_refused(ws_db):
    with pytest.raises(AuthError) as e:
        store.create_workspace(name="Mixed", api_key=KEY_A, environment="development")
    assert e.value.code == "key_invalid"
    assert store.list_workspaces() == []


def test_an_environment_without_a_suggested_url_needs_one(ws_db, monkeypatch):
    monkeypatch.setattr(settings, "MISTRAL_DEVELOPMENT_BASE_URL", "")
    with pytest.raises(AuthError) as e:
        store.create_workspace(name="Dev", api_key=KEY_B, environment="development")
    assert e.value.code == "base_url"
    ws = store.create_workspace(name="Dev", api_key=KEY_B, environment="development",
                                base_url=DEVELOPMENT)
    assert ws["mistral_base_url"] == DEVELOPMENT


def test_an_unknown_environment_is_refused(ws_db):
    with pytest.raises(AuthError) as e:
        store.create_workspace(name="X", api_key=KEY_A, environment="staging")
    assert e.value.code == "environment"


def test_the_test_key_button_checks_at_the_chosen_url(ws_db):
    out = store.check_key(KEY_B, environment="development", base_url="")
    assert out["mistral_base_url"] == DEVELOPMENT and ws_db[-1] == (KEY_B, DEVELOPMENT)
    with pytest.raises(AuthError):
        store.check_key(KEY_B, environment="serverless")


# ── Changing it later ───────────────────────────────────────────────────────

def test_moving_a_workspace_checks_its_key_at_the_new_url_first(ws_db, monkeypatch):
    ws = store.create_workspace(name="Ops", api_key=KEY_A)
    assert ws["mistral_base_url"] == SERVERLESS
    with pytest.raises(AuthError) as e:
        store.update_workspace(ws["id"], environment="development")
    assert e.value.code == "key_invalid"
    assert store.workspace_base_url(ws["id"]) == SERVERLESS  # unchanged

    eu = "https://eu.mistral.example"
    monkeypatch.setattr(mistral_keys, "verify",
                        lambda key, base_url=None: ws_db.append((key, base_url))
                        or KeyCheck(base_url == eu, "valid" if base_url == eu else "invalid", ""))
    moved = store.update_workspace(ws["id"], environment="custom", base_url=eu + "/")
    assert (moved["mistral_environment"], moved["mistral_base_url"]) == ("custom", eu)
    assert ws_db[-1] == (KEY_A, eu)
    # The cached URL is dropped, so the next call already goes to the new one.
    assert store.workspace_base_url(ws["id"]) == eu


def test_a_workspace_saved_before_urls_existed_uses_the_platforms(ws_db, monkeypatch):
    ws = store.create_workspace(name="Old", api_key=KEY_A)
    with store._db() as db:
        row = db.get(store.Workspace, ws["id"])
        row.mistral_base_url, row.mistral_environment = None, None
        db.commit()
    store._key_cache.clear()
    monkeypatch.setattr(settings, "MISTRAL_API_BASE_URL", "https://platform.example")
    assert store.workspace_base_url(ws["id"]) == "https://platform.example"
    got = store.get_workspace(ws["id"])
    assert got["base_url_inherited"] is True and got["mistral_environment"] == "custom"


# ── Calls follow the caller's workspace ─────────────────────────────────────

@pytest.fixture
def two_workspaces(monkeypatch):
    urls = {"ws-serverless": SERVERLESS, "ws-dev": DEVELOPMENT}
    monkeypatch.setattr(dependencies, "_workspace_key", lambda ws: "key-" + ws)
    monkeypatch.setattr(dependencies, "_workspace_base_url", lambda ws: urls[ws])
    monkeypatch.setattr(settings, "MISTRAL_API_BASE_URL", SERVERLESS)


def test_shared_http_clients_go_to_the_callers_environment(two_workspaces):
    seen = []
    client = httpx.Client(base_url=dependencies.PUBLIC_MISTRAL_URL,
                          auth=dependencies.MistralKeyAuth(),
                          transport=httpx.MockTransport(
                              lambda r: seen.append((str(r.url), r.headers["Host"],
                                                     r.headers["Authorization"]))
                              or httpx.Response(200, json={})))
    with context.use_workspace("ws-dev"):
        client.get("/v1/agents", params={"page": 0})
    with context.use_workspace("ws-serverless"):
        client.get("/v1/agents")
    assert seen[0] == (DEVELOPMENT + "/v1/agents?page=0", "dev-api.mistral.example",
                       "Bearer key-ws-dev")
    assert seen[1] == (SERVERLESS + "/v1/agents", "api.mistral.ai", "Bearer key-ws-serverless")


def test_only_requests_for_mistral_are_redirected(two_workspaces):
    request = httpx.Request("GET", "http://tool-service/tools")
    with context.use_workspace("ws-dev"):
        dependencies.rebase_request(request)
    assert str(request.url) == "http://tool-service/tools"


def test_the_sdk_client_is_built_for_the_callers_url(two_workspaces, monkeypatch):
    built = []
    monkeypatch.setattr(dependencies, "_mistral_client", object())
    monkeypatch.setattr(dependencies, "build_mistral_client",
                        lambda key, base=None: built.append((key, base)) or object())
    monkeypatch.setattr("app.observability.instrument_client", lambda c: c)
    dependencies._workspace_clients.clear()
    with context.use_workspace("ws-dev"):
        first = dependencies.get_mistral_client()
        assert dependencies.get_mistral_client() is first  # cached per (key, URL)
    assert built == [("key-ws-dev", DEVELOPMENT)]
    dependencies._workspace_clients.clear()


def test_outside_a_workspace_calls_use_the_platform_url(two_workspaces, monkeypatch):
    monkeypatch.setattr(settings, "MISTRAL_API_BASE_URL", "https://platform.example/")
    assert dependencies.current_mistral_base_url() == "https://platform.example"
    assert dependencies.mistral_url("/v1/models") == "https://platform.example/v1/models"


# ── Workers and traces ──────────────────────────────────────────────────────

def test_a_worker_polls_its_workspaces_environment_and_restarts_when_it_changes():
    ws = {"id": "w1", "name": "W1", "disabled": False, "key_status": "valid",
          "mistral_base_url": DEVELOPMENT}
    spec = workers.desired_workers([ws], {"w1": "k"}, {"w1": ["a.py"]})["w1"]
    assert spec.base_url == DEVELOPMENT
    moved = workers.desired_workers([{**ws, "mistral_base_url": SERVERLESS}],
                                    {"w1": "k"}, {"w1": ["a.py"]})["w1"]
    assert not spec.same_process(moved)


def test_traces_go_to_each_workspaces_environment(monkeypatch):
    from app.observability import tracing

    monkeypatch.setattr(settings, "OBSERVABILITY_ENDPOINT", "")
    monkeypatch.delenv("MISTRAL_OTLP_TRACES_ENDPOINT", raising=False)
    assert tracing._endpoint(DEVELOPMENT) == DEVELOPMENT + "/telemetry/v1/traces"
    monkeypatch.setattr(settings, "OBSERVABILITY_ENDPOINT", "https://otel.example/v1/traces")
    assert tracing._endpoint(DEVELOPMENT) == "https://otel.example/v1/traces"


# ── An existing database ────────────────────────────────────────────────────

def test_an_older_workspaces_table_gets_the_new_columns(monkeypatch):
    from sqlalchemy import inspect, text

    from app import database
    from app.auth import setup

    path = os.path.join(tempfile.mkdtemp(prefix="wsmig_"), "old.db")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE auth_workspaces (id VARCHAR PRIMARY KEY, name VARCHAR)"))
        conn.execute(text("INSERT INTO auth_workspaces VALUES ('w1', 'Old')"))
    monkeypatch.setattr(database, "engine", engine)
    assert setup.ensure_auth_columns() == 2
    assert setup.ensure_auth_columns() == 0  # idempotent
    cols = {c["name"] for c in inspect(engine).get_columns("auth_workspaces")}
    assert {"mistral_environment", "mistral_base_url"} <= cols
    with engine.connect() as conn:
        assert conn.execute(text("SELECT mistral_base_url FROM auth_workspaces")).scalar() is None
