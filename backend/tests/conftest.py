"""Backend tests. No test here calls a model or the tool service."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# Never read the developer's .env (real models, a real key): code defaults only.
os.environ["APP_ENV_FILE"] = ""
os.environ.setdefault("MISTRAL_API_KEY", "test-key")
# Never read or write the developer's saved Settings-page values or model catalog.
import tempfile  # noqa: E402

_SETTINGS_TMP = tempfile.mkdtemp(prefix="backend_settings_")
os.environ["RUNTIME_SETTINGS_PATH"] = os.path.join(_SETTINGS_TMP, "runtime_settings.json")
os.environ["MODEL_CATALOG_PATH"] = os.path.join(_SETTINGS_TMP, "model_catalog.json")


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_model_catalog_between_tests():
    """A model list one test writes must not change another: the served-model check
    (app.core.decision._served) swaps models the list lacks."""
    yield
    try:
        os.remove(os.environ["MODEL_CATALOG_PATH"])
    except OSError:
        pass


@pytest.fixture(scope="session")
def _empty_knowledge_db():
    """An empty database for the knowledge store, created once per session."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import app.catalog.models  # noqa: F401
    import app.knowledge.models  # noqa: F401
    import app.process.models  # noqa: F401
    from app.database import Base

    engine = create_engine(f"sqlite:///{os.path.join(_SETTINGS_TMP, 'knowledge.db')}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


@pytest.fixture(autouse=True)
def _isolated_knowledge(monkeypatch, _empty_knowledge_db):
    """Every pipeline run reads the knowledge store (guidance is on by default).
    Point it at an empty database so no test sees the developer's real one.
    Tests that need knowledge patch ``SessionLocal`` again with their own."""
    from app.knowledge import store as knowledge_store

    monkeypatch.setattr(knowledge_store, "SessionLocal", _empty_knowledge_db)


class _LazyPlatformDb:
    """A sessionmaker for a throwaway platform database, made on first use, so
    the many tests that never open one pay nothing."""

    def __init__(self, path):
        self.path, self._maker = path, None

    def __call__(self, *args, **kwargs):
        if self._maker is None:
            from sqlalchemy import create_engine
            from sqlalchemy.orm import sessionmaker

            from tests._platform_db import create_tables

            engine = create_engine(f"sqlite:///{self.path}", connect_args={"check_same_thread": False})
            create_tables(engine)
            self._maker = sessionmaker(bind=engine)
        return self._maker(*args, **kwargs)


@pytest.fixture(autouse=True)
def _isolated_platform_records(monkeypatch, tmp_path):
    """Connections, saved queries, the gateway, the system catalog and verification
    keep their records in a database of this test's own — never the developer's
    sql_app.db — now that database steps go through the gateway by default.
    Tests with their own database patch the same modules again
    (tests._platform_db.use_platform_db)."""
    from tests._platform_db import reset_gateway_caches, use_platform_db

    use_platform_db(monkeypatch, _LazyPlatformDb(tmp_path / "platform_records.db"))
    reset_gateway_caches()
    yield
    reset_gateway_caches()


@pytest.fixture(autouse=True)
def _tools_via_tool_service(monkeypatch):
    """Dynamic tool calls go to the (faked) Tool Service, as these tests were
    written for; tests of the in-process runner (local_tools) turn it back on."""
    from app.config import settings
    from app.services import local_tools

    monkeypatch.setattr(settings, "TOOL_EXECUTION_IN_BACKEND", False)
    local_tools.forget()


@pytest.fixture(autouse=True)
def _no_model_providers(monkeypatch):
    """No test sees the developer's connections to other model providers
    (app.model_providers); the tests that need some patch in their own database."""
    from app.model_providers import store

    monkeypatch.setattr(store, "SessionLocal", None)
    store.forget()
    store._snapshot["rows"] = []


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_auth: run with the real sign-in checks instead of a signed-in test user")


@pytest.fixture(autouse=True)
def _signed_in(request, monkeypatch):
    """Requests made through the app run as a user holding every permission
    (and, for admin-only routes, as a platform admin), outside any workspace —
    so the tests that predate accounts keep testing what they test.
    Tests marked ``real_auth`` get the real middleware."""
    if request.node.get_closest_marker("real_auth"):
        return
    from app.auth import middleware, permissions
    from app.auth.context import Principal

    user = Principal(kind="user", id="test-user", email="test@example.com", name="Test user",
                     session_id="test-session", permissions=permissions.PERMISSION_KEYS)
    # The same person as the user: an admin cookie grants nothing to someone else
    # signed in to the app (middleware.admin_for).
    admin = Principal(kind="admin", id="test-admin", email="test@example.com",
                      name="Test admin", session_id="test-admin-session")

    async def _resolve(kind, token):
        return admin if kind == "admin" else user

    monkeypatch.setattr(middleware, "resolve", _resolve)


@pytest.fixture(autouse=True)
def _no_agent_version_lookups(monkeypatch):
    """Publishing pins agent versions (agent_versions.pin) by reading each
    agent from Mistral. No test reaches Mistral: report every version as
    unknown unless a test patches it."""
    from app.services.workflow_engine import agent_versions

    monkeypatch.setattr(agent_versions, "live_version", lambda agent_id: None)
