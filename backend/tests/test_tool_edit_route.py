"""Saving an edited activity: a refused edit reaches the page as an error, with the reason.

The route used to pass the tool service's refusal on as a 200, so the page
closed the editor as if the edit had been saved and showed the old version.
"""

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI

from app.routes import tools as tools_route

REFUSED = "The edited code failed verification at 'example_mismatch': 1 test case(s) failed"


def _save(monkeypatch, service, tool_id="41"):
    """PUT /tools/{id} with ``service`` standing in for the tool service."""

    async def go():
        client = httpx.AsyncClient(base_url="http://tools", transport=httpx.MockTransport(service))
        monkeypatch.setattr(tools_route.tool_resolver, "_client", client, raising=False)
        app = FastAPI()
        app.include_router(tools_route.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://api") as page:
            return await page.put(f"/tools/{tool_id}", json={"source_code": "x", "description": "d",
                                                             "purpose": "activity"})

    return asyncio.run(go())


def test_a_refused_edit_is_an_error_with_the_full_reason(monkeypatch):
    resp = _save(monkeypatch, lambda r: httpx.Response(400, json={"detail": REFUSED}))
    assert resp.status_code == 400
    assert resp.json()["detail"] == REFUSED


def test_a_saved_edit_names_the_new_version(monkeypatch):
    seen = {}

    def service(request):
        seen.update(json.loads(request.content), path=request.url.path)
        return httpx.Response(200, json={"status": "updated", "message": "Saved as version 5",
                                         "tool_id": 42, "version": 5})

    resp = _save(monkeypatch, service)
    assert resp.status_code == 200 and resp.json()["version"] == 5
    assert seen == {"path": "/tools/41", "source_code": "x", "description": "d", "purpose": "activity"}


@pytest.mark.parametrize("failure, says", [
    (httpx.ReadTimeout(""), "check the version list"),
    (httpx.ConnectError("refused"), "refused"),
])
def test_an_unreachable_or_slow_service_is_not_a_save(monkeypatch, failure, says):
    def service(request):
        raise failure

    resp = _save(monkeypatch, service)
    assert resp.status_code == 502 and says in resp.json()["detail"]


def test_an_answer_that_confirms_nothing_is_not_a_save(monkeypatch):
    resp = _save(monkeypatch, lambda r: httpx.Response(200, json={}))
    assert resp.status_code == 502 and "did not confirm" in resp.json()["detail"]


def test_built_in_tools_cannot_be_edited(monkeypatch):
    resp = _save(monkeypatch, lambda r: pytest.fail("the service must not be asked"), "native-sql_query")
    assert resp.status_code == 400 and "built-in" in resp.json()["detail"]
