"""5.10 — HTTP connectors from an OpenAPI 3.x document (preview, off by default)."""

import asyncio
import json

import httpx
import pytest

from app.config import settings
from app.services import connector_service

DOC = {"openapi": "3.1.0", "info": {"title": "Ticket API", "description": "Tickets."},
       "paths": {"/tickets": {"get": {}, "post": {}}, "/tickets/{id}": {"get": {}}}}


def _serve(monkeypatch, body, status=200):
    """httpx.AsyncClient answering every GET with ``body``."""
    real = httpx.AsyncClient

    def transport(request):
        text = body if isinstance(body, str) else json.dumps(body)
        return httpx.Response(status, text=text, request=request)

    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(transport), **kw))


@pytest.mark.parametrize("body,problem", [
    ({"swagger": "2.0", "paths": {"/a": {}}}, "Swagger 2.0"),
    ({"openapi": "3.0.0", "paths": {}}, "no operations"),
    ("just text", "not an OpenAPI document"),
])
def test_only_openapi_3_with_operations_is_accepted(monkeypatch, body, problem):
    _serve(monkeypatch, body)
    with pytest.raises(connector_service.OpenAPIProblem, match=problem):
        asyncio.run(connector_service.fetch_openapi("https://api.example/openapi.json"))


def test_yaml_documents_are_read(monkeypatch):
    _serve(monkeypatch, "openapi: 3.0.3\ninfo: {title: Y}\npaths:\n  /x: {get: {}}\n")
    doc = asyncio.run(connector_service.fetch_openapi("https://api.example/openapi.yaml"))
    assert doc["info"]["title"] == "Y"


def test_off_by_default_refuses(monkeypatch):
    monkeypatch.setattr(settings, "HTTP_CONNECTORS_ENABLED", False, raising=False)
    with pytest.raises(connector_service.OpenAPIProblem, match="off"):
        asyncio.run(connector_service.create_http_connector({"openapi_url": "https://x"}))


def test_creates_an_http_connector(monkeypatch):
    monkeypatch.setattr(settings, "HTTP_CONNECTORS_ENABLED", True, raising=False)
    _serve(monkeypatch, DOC)
    sent = {}

    async def request(method, path, action, **kw):
        sent.update(method=method, path=path, body=kw.get("json"))
        return {"id": "conn_http", "name": kw["json"]["name"]}

    monkeypatch.setattr(connector_service, "_request", request)
    monkeypatch.setattr(connector_service, "_annotate_connector", lambda *a: None)
    out = asyncio.run(connector_service.create_http_connector({
        "openapi_url": "https://api.example/openapi.json", "headers": {"X-API-Key": "k"}}))
    body = sent["body"]
    assert (sent["method"], sent["path"]) == ("POST", "/v1/connectors")
    assert body["protocol"] == "http" and body["server"] == "https://api.example/openapi.json"
    assert body["name"] == "Ticket_API" and body["headers"] == {"X-API-Key": "k"}
    assert out["id"] == "conn_http" and out["operations"] == 3


def test_planner_suggests_openapi_url_only_when_on(monkeypatch):
    from app.build_prereqs import analysis

    raw = [{"key": "jira", "category": "integration", "label": "Jira", "service": "Jira",
                      "why": "tickets", "operations": "read tickets",
                      "openapi_url": "https://dac.example/openapi.json"}]
    monkeypatch.setattr(settings, "HTTP_CONNECTORS_ENABLED", False, raising=False)
    off = analysis.parse_items(raw, ask_information=False, ask_integrations=True)
    assert off[0].openapi_url == ""
    assert "openapi_url" not in analysis.system_prompt(ask_information=False, ask_integrations=True)
    monkeypatch.setattr(settings, "HTTP_CONNECTORS_ENABLED", True, raising=False)
    on = analysis.parse_items(raw, ask_information=False, ask_integrations=True)
    assert on[0].openapi_url == "https://dac.example/openapi.json"
    assert "openapi_url" in analysis.system_prompt(ask_information=False, ask_integrations=True)
