"""``/v1/agents/{id}`` for agents that are not served on Mistral, answered here.

A designed agent (``agents_runtime.serving``) has no Mistral agent behind it,
yet a dozen places read and edit agents through Mistral's API — the agent
page, edits, rules, attachments, tier lookups, the step runner — either with
the SDK (``client.beta.agents.get/update/delete``) or with raw HTTP
(``agent_service._http_client``). Rather than teach each of them about local
agents, the HTTP clients that talk to Mistral carry this transport:

* ``GET /v1/agents/{id}`` of an agent that is not served on Mistral → its
  stored definition, in Mistral's agent JSON shape (:func:`agent_json`);
* ``PATCH`` → the stored definition is updated (Mistral's update semantics:
  each field sent replaces the stored one);
* ``DELETE`` → the stored definition is dropped (204);
* the same paths for an agent designed here and now served on Mistral, but
  addressed by its local id → sent to Mistral under its Mistral id, with the
  answer's ``id`` written back as the local id, so the app keeps one id;
* ``POST /v1/chat/completions`` for another provider's model (``openai:gpt-5``)
  → that provider, with the answer in Mistral's shape (``app.model_providers``);
* every other request → Mistral, untouched.

Listing (``GET /v1/agents``) is not touched here: ``agent_listing`` merges the
stored definitions into the list it reads.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import weakref
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.model_providers import adapter, transport

logger = logging.getLogger(__name__)

_AGENT_PATH = re.compile(r"^/v1/agents/([^/]+)(/.*)?$")
#: Agent fields a PATCH may change, as stored.
_SPEC_FIELDS = ("instructions", "tools", "completion_args", "guardrails", "metadata", "handoffs")


def _iso(value: Optional[str]) -> str:
    return value or datetime.now(timezone.utc).isoformat()


def agent_json(row: dict) -> dict:
    """A stored definition as Mistral's agent JSON (enough for the SDK's ``Agent``)."""
    from app.agents_runtime import providers

    spec = row.get("spec") or {}
    version = int(row.get("version") or 0)
    created = _iso(row.get("created_at"))
    return {
        "object": "agent",
        "id": row["agent_id"],
        "name": row.get("name") or "agent",
        "model": providers.join_model(row.get("provider") or "mistral", row.get("model") or ""),
        "description": row.get("description") or "",
        "instructions": spec.get("instructions") or "",
        "tools": spec.get("tools") or [],
        "completion_args": spec.get("completion_args") or {},
        "guardrails": spec.get("guardrails") or [],
        "metadata": spec.get("metadata") or {},
        "handoffs": spec.get("handoffs") or None,
        "version": version,
        "versions": [version],
        "created_at": created,
        "updated_at": _iso(row.get("updated_at")) if row.get("updated_at") else created,
        "deployment_chat": False,
        "source": "local",
        # Not part of Mistral's shape: where the agent runs.
        "served": bool(row.get("serve_mode")),
        "serve_mode": row.get("serve_mode") or "",
        "runtime": row.get("runtime"),
        "provider": row.get("provider"),
    }


def _json_response(request: httpx.Request, status: int, body: Any = None) -> httpx.Response:
    if body is None:
        return httpx.Response(status, request=request)
    return httpx.Response(status, request=request, json=body)


def _patch(ref: str, row: dict, body: dict) -> dict:
    from app.agents_runtime import definitions, providers

    spec = dict(row.get("spec") or {})
    for field in _SPEC_FIELDS:
        if field in body:
            spec[field] = body[field]
    fields: dict[str, Any] = {"spec": spec}
    if "name" in body:
        fields["name"] = body["name"]
    if "description" in body:
        fields["description"] = body["description"] or ""
    if body.get("model"):
        provider, model = providers.split_model(body["model"])
        fields["model"] = model
        if provider != (row.get("provider") or "mistral"):
            from app.agents_runtime.base import BETA_API, SDK

            fields["provider"] = provider
            fields["runtime"] = SDK if provider != "mistral" else (row.get("runtime") or BETA_API)
    fields["version"] = int(row.get("version") or 0) + 1
    return definitions.update(ref, **fields)


def _local_answer(request: httpx.Request, ref: str, rest: str, row: dict) -> httpx.Response:
    """The answer for an agent that is not served on Mistral."""
    from app.agents_runtime import definitions

    if rest:
        return _json_response(request, 404, {"detail": f"Agent '{ref}' is not served on Mistral"})
    method = request.method.upper()
    if method == "GET":
        return _json_response(request, 200, agent_json(row))
    if method == "PATCH":
        try:
            body = json.loads(request.content or b"{}")
        except ValueError:
            body = {}
        return _json_response(request, 200, agent_json(_patch(ref, row, body)))
    if method == "DELETE":
        definitions.forget(ref)
        return _json_response(request, 204)
    return _json_response(request, 405, {"detail": f"{method} is not available for an unserved agent"})


def route(request: httpx.Request) -> tuple[Optional[httpx.Response], Optional[str]]:
    """``(local answer, None)``, ``(None, mistral id to address instead)`` or ``(None, None)``."""
    match = _AGENT_PATH.match(request.url.path)
    if not match:
        return None, None
    ref, rest = match.group(1), match.group(2) or ""
    from app.agents_runtime import definitions

    try:
        row = definitions.get(ref)
    except Exception as e:  # noqa: BLE001 — no database: Mistral answers
        logger.debug("Agent definition lookup for %s failed: %s", ref, e)
        return None, None
    if row is None:
        if definitions.is_local(ref):
            return _json_response(request, 404, {"detail": f"No agent '{ref}'"}), None
        return None, None
    if row.get("serve_mode") == "mistral" and row.get("mistral_id"):
        return (None, row["mistral_id"]) if row["mistral_id"] != ref else (None, None)
    return _local_answer(request, ref, rest, row), None


def _readdress(request: httpx.Request, mistral_id: str) -> httpx.Request:
    path = _AGENT_PATH.sub(lambda m: f"/v1/agents/{mistral_id}{m.group(2) or ''}", request.url.path)
    return httpx.Request(request.method, request.url.copy_with(path=path), headers=request.headers,
                         content=request.content, extensions=request.extensions)


def _rename_back(response: httpx.Response, mistral_id: str, ref: str,
                 request: httpx.Request) -> httpx.Response:
    """A served local agent's answer, with the id the app knows it by."""
    if response.status_code >= 300 or "json" not in response.headers.get("content-type", ""):
        return response
    try:
        response.read()
        data = response.json()
    except Exception:  # noqa: BLE001
        return response
    if isinstance(data, dict) and data.get("id") == mistral_id:
        data["id"] = ref
        headers = {k: v for k, v in response.headers.items()
                   if k.lower() not in ("content-length", "content-encoding")}
        return httpx.Response(response.status_code, headers=headers, json=data,
                              request=request, extensions=response.extensions)
    return response


def _sync_definition(request: httpx.Request, ref: str, response: httpx.Response) -> None:
    """After an edit of an agent on Mistral, keep its stored definition in step: that
    definition is what runs once the agent is unserved. An agent without one is skipped."""
    if request.method.upper() != "PATCH" or response.status_code >= 300:
        return
    try:
        from app.agents_runtime import definitions

        data = response.json()
        # Null counts: it is how a cleared field (guardrails switched off) comes back.
        spec = {k: data[k] for k in _SPEC_FIELDS if k in data}
        definitions.update(ref, name=data.get("name"), model=data.get("model") or None,
                           description=data.get("description"),
                           spec={**((definitions.get(ref) or {}).get("spec") or {}), **spec},
                           version=data.get("version"))
    except Exception as e:  # noqa: BLE001 — Mistral holds the truth; the copy catches up later
        logger.debug("Stored definition of %s not refreshed: %s", ref, e)


def _ref(request: httpx.Request) -> str:
    match = _AGENT_PATH.match(request.url.path)
    return match.group(1) if match else ""


class LocalAgentsTransport(httpx.BaseTransport):
    """Sync transport: local agents here, everything else to ``inner``."""

    def __init__(self, inner: Optional[httpx.BaseTransport] = None) -> None:
        self._inner = inner or httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if not _AGENT_PATH.match(request.url.path):
            if transport.is_chat(request):
                request.read()
                where = transport.target(request)
                if isinstance(where, httpx.Response):
                    return where
                if where is not None:
                    return adapter.send(request, where, self._inner.handle_request)
            return self._inner.handle_request(request)
        request.read()
        answer, mistral_id = route(request)
        if answer is not None:
            return answer
        if mistral_id:
            ref = _ref(request)
            response = self._inner.handle_request(_readdress(request, mistral_id))
            response = _rename_back(response, mistral_id, ref, request)
            _sync_definition(request, ref, response)
            return response
        response = self._inner.handle_request(request)
        if request.method.upper() == "PATCH":  # an agent known by its Mistral id
            response.read()
            _sync_definition(request, _ref(request), response)
        return response

    def close(self) -> None:
        self._inner.close()


class AsyncLocalAgentsTransport(httpx.AsyncBaseTransport):
    """Async transport; the inner transport is one per event loop (its
    connections belong to the loop that opened them)."""

    def __init__(self, **transport_kwargs) -> None:
        self._kwargs = transport_kwargs
        self._inner: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncHTTPTransport]" = (
            weakref.WeakKeyDictionary())

    def _transport(self) -> httpx.AsyncHTTPTransport:
        loop = asyncio.get_running_loop()
        transport = self._inner.get(loop)
        if transport is None:
            transport = httpx.AsyncHTTPTransport(**self._kwargs)
            self._inner[loop] = transport
        return transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if _AGENT_PATH.match(request.url.path):
            await request.aread()
            answer, mistral_id = await asyncio.to_thread(route, request)
            if answer is not None:
                return answer
            if mistral_id:
                ref = _ref(request)
                response = await self._transport().handle_async_request(_readdress(request, mistral_id))
                await response.aread()
                response = _rename_back(response, mistral_id, ref, request)
                await asyncio.to_thread(_sync_definition, request, ref, response)
                return response
            if request.method.upper() == "PATCH":  # an agent known by its Mistral id
                response = await self._transport().handle_async_request(request)
                await response.aread()
                await asyncio.to_thread(_sync_definition, request, _ref(request), response)
                return response
        elif transport.is_chat(request):
            await request.aread()
            if ":" in adapter.requested_model(request.content):
                where = await asyncio.to_thread(transport.target, request)
                if isinstance(where, httpx.Response):
                    return where
                if where is not None:
                    return await adapter.asend(request, where, self._transport().handle_async_request)
        return await self._transport().handle_async_request(request)

    async def aclose(self) -> None:
        for transport in list(self._inner.values()):
            await transport.aclose()
        self._inner.clear()
