"""Chat calls for another provider's model (``openai:gpt-5``), sent to that provider.

The backend says which providers the caller can use (``app.workspace_key``,
``X-Model-Providers``); :mod:`.provider_adapter` speaks each one's format.
"""

from __future__ import annotations

from typing import Union

import httpx

from app.llm import provider_adapter as adapter


def _target(request: httpx.Request) -> Union[adapter.Target, httpx.Response, None]:
    from app.workspace_key import current_providers

    if request.url.path != adapter.CHAT_PATH or request.method != "POST":
        return None
    slug, sep, model = adapter.requested_model(request.content).partition(":")
    found = current_providers()
    if not sep:
        return None
    if slug not in found:
        # Known by name only: refused here, so the prompt does not go to Mistral.
        return adapter.refusal(request, f"No provider '{slug}' is connected for this workspace "
                               "(Settings → AI models).") if slug in ("openai", "anthropic") else None
    p = found[slug]
    return adapter.Target(slug=slug, kind=str(p.get("kind") or ""), base_url=str(p.get("base_url") or ""),
                          key=str(p.get("key") or ""), model=model, label=str(p.get("label") or slug))


class ProviderTransport(httpx.HTTPTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.read()
        where = _target(request)
        if isinstance(where, httpx.Response):
            return where
        send = super().handle_request
        return send(request) if where is None else adapter.send(request, where, send)


class AsyncProviderTransport(httpx.AsyncHTTPTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        where = _target(request)
        if isinstance(where, httpx.Response):
            return where
        send = super().handle_async_request
        return await send(request) if where is None else await adapter.asend(request, where, send)


def clients() -> dict:
    """The HTTP clients of a Mistral SDK client whose caller has other providers."""
    return {"client": httpx.Client(follow_redirects=True, transport=ProviderTransport()),
            "async_client": httpx.AsyncClient(follow_redirects=True, transport=AsyncProviderTransport())}
