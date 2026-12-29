"""Chat calls whose model belongs to another provider, sent there instead of to Mistral.

Used by the HTTP transports under every Mistral client this backend builds
(``app.agents_runtime.local_agents_http``).
"""

from __future__ import annotations

from typing import Optional, Union

import httpx

from app.model_providers import adapter, store


def is_chat(request: httpx.Request) -> bool:
    return request.url.path == adapter.CHAT_PATH and request.method == "POST"


def target(request: httpx.Request) -> Union[adapter.Target, httpx.Response, None]:
    """Where to send a chat request (read already): a provider, a refusal, or None for Mistral.

    A model of a provider this workspace cannot use is refused here, so its
    name and the conversation are not sent to Mistral.
    """
    model = adapter.requested_model(request.content)
    if ":" not in model or store.split(model)[0] is None:
        return None
    try:
        return store.resolve(model)
    except store.ProviderUnavailable as e:
        return adapter.refusal(request, str(e))
