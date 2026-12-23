"""The planning fallback model is one the server serves (dev servers serve fewer models)."""
from app.app_settings import catalog
from app.config import settings
from app.core import decision


def _served(monkeypatch, *names):
    monkeypatch.setattr(catalog, "load", lambda: {"models": [{"id": n} for n in names]})
    decision._SWAPPED.clear()


def test_a_served_fallback_is_kept(monkeypatch):
    _served(monkeypatch, "mistral-medium-2604", "mistral-medium-latest", "mistral-large-latest")
    monkeypatch.setattr(settings, "ORCHESTRATOR_FALLBACK_MODEL", "mistral-medium-2604")
    assert decision._orchestrator_fallback("mistral-large-latest") == "mistral-medium-2604"


def test_an_unserved_fallback_becomes_its_served_alias(monkeypatch):
    _served(monkeypatch, "mistral-medium-latest", "mistral-large-latest")
    monkeypatch.setattr(settings, "ORCHESTRATOR_FALLBACK_MODEL", "mistral-medium-2604")
    assert decision._orchestrator_fallback("mistral-large-latest") == "mistral-medium-latest"


def test_never_the_primary_itself(monkeypatch):
    _served(monkeypatch, "mistral-medium-latest", "mistral-large-latest")
    monkeypatch.setattr(settings, "ORCHESTRATOR_FALLBACK_MODEL", "mistral-medium-2604")
    assert decision._orchestrator_fallback("mistral-medium-latest") == "mistral-large-latest"


def test_no_fallback_when_nothing_suitable_is_served(monkeypatch):
    _served(monkeypatch, "mistral-medium-latest")
    monkeypatch.setattr(settings, "ORCHESTRATOR_FALLBACK_MODEL", "mistral-medium-2604")
    assert decision._orchestrator_fallback("mistral-medium-latest") is None


def test_an_unfetched_catalog_changes_nothing(monkeypatch):
    _served(monkeypatch)
    monkeypatch.setattr(settings, "ORCHESTRATOR_FALLBACK_MODEL", "mistral-medium-2604")
    assert decision._orchestrator_fallback("mistral-large-latest") == "mistral-medium-2604"


def test_a_routes_unserved_default_model_is_swapped(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    _served(monkeypatch, "mistral-medium-latest", "mistral-large-latest", "mistral-large-4")
    seen = {}

    async def fake_complete(client, model, system, user, temperature, timeout_ms, effort, fallback):
        seen.update(model=model, fallback=fallback)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))])

    monkeypatch.setattr(decision, "_complete", fake_complete)
    asyncio.run(decision.decide(object(), system="s", user="u", route="argument_wiring", phase="test"))
    # Route defaults: mistral-medium-2604 (not served) with mistral-large-4 as fallback.
    assert seen == {"model": "mistral-medium-latest", "fallback": "mistral-large-4"}
