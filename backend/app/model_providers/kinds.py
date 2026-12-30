"""The providers a connection can be made to, and reading the models each offers."""

from __future__ import annotations

import asyncio
import ipaddress
import re
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx

from app.model_providers.adapter import (VERTEX, VERTEX_URL, Unsupported, auth_headers, google_hint,
                                         google_metadata)

#: ``key``: required | optional | none. ``url``: fixed by the provider, or for the admin to enter.
KINDS: list[dict] = [
    {"id": "openai", "name": "OpenAI", "base_url": "https://api.openai.com/v1", "key": "required",
     "ask_url": False, "lists_details": False, "url_hint": "", "note": ""},
    {"id": "anthropic", "name": "Anthropic", "base_url": "https://api.anthropic.com", "key": "required",
     "ask_url": False, "lists_details": True, "url_hint": "", "note": ""},
    {"id": "google", "name": "Google Gemini",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "key": "required",
     "ask_url": False, "lists_details": True, "url_hint": "", "note": ""},
    {"id": VERTEX, "name": "Google Cloud", "base_url": "", "key": "none", "ask_url": False,
     "lists_details": False, "url_hint": "",
     "note": "Gemini models on Vertex AI, called as the service account of the Google Cloud VM this runs on. "
             "There is no key to create or enter."},
    {"id": "azure", "name": "Azure OpenAI", "base_url": "", "key": "required", "ask_url": True,
     "lists_details": False, "url_hint": "https://my-resource.openai.azure.com/openai/v1",
     "note": "Azure calls a model by the name of your deployment. Add each deployment by name."},
    {"id": "openai_compatible", "name": "Other service", "base_url": "", "key": "optional", "ask_url": True,
     "lists_details": True, "url_hint": "https://openrouter.ai/api/v1",
     "note": "Any service with an OpenAI-compatible API, such as OpenRouter, Groq, vLLM or Ollama."},
]
BY_ID = {k["id"]: k for k in KINDS}

CAPABILITIES = ("completion_chat", "function_calling", "vision", "reasoning", "audio")
#: Models on a provider's list that do not answer chat requests.
_NOT_CHAT = re.compile(r"embed|whisper|tts|dall-e|image|moderation|realtime|transcribe|sora|babbage|davinci"
                       r"|rerank|guard|speech|veo|imagen|aqa|codex-mini|-instruct-0914|search-api|computer-use",
                       re.I)
_TIMEOUT = httpx.Timeout(20.0, connect=8.0)


class ProviderError(ValueError):
    """Something about a connection the person must change."""


def normalise_base_url(kind: str, url: Optional[str]) -> str:
    """The base URL as stored. Plain http only for a private address: the key travels in every request."""
    url = (url or "").strip().strip("\"'").rstrip("/")
    if kind == VERTEX:
        return _vertex_url(url)
    if not url:
        url = BY_ID[kind]["base_url"]
    if not url:
        raise ProviderError("Enter the base URL.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ProviderError("The base URL must start with https:// and name a host.")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ProviderError("The base URL must not contain a query, a fragment or credentials.")
    if parts.scheme == "http" and not _private(parts.hostname):
        raise ProviderError("Use https://. Plain http is accepted only for a private address.")
    for ending in ("/chat/completions", "/v1/messages", "/models"):
        url = url.removesuffix(ending)
    return url.removesuffix("/v1") if kind == "anthropic" else url


def _vertex_url(where: str) -> str:
    """``where``: an address stored before, or ``project/location`` as the form sends it.
    No project: the VM's own. No location: ``global``."""
    if VERTEX_URL.fullmatch(where):
        return where
    project, _, location = where.rpartition("/")
    location = location.strip().lower() or "global"
    try:
        project = project.strip() or google_metadata("project/project-id")
    except Unsupported as e:
        raise ProviderError(f"Enter the project: {e}.") from e
    host = "aiplatform" if location == "global" else f"{location}-aiplatform"
    url = f"https://{host}.googleapis.com/v1/projects/{project}/locations/{location}/endpoints/openapi"
    if not VERTEX_URL.fullmatch(url):
        raise ProviderError("Enter the project ID (such as my-project-123) and a location (such as global "
                            "or us-central1).")
    return url


def google_identity() -> dict:
    """The service account this machine signs in to Google Cloud with, for the form."""
    try:
        email = google_metadata("instance/service-accounts/default/email")
        scopes = google_metadata("instance/service-accounts/default/scopes").split()
        project = google_metadata("project/project-id")
    except Unsupported as e:
        return {"available": False, "email": None, "project": None, "message": f"{str(e)[0].upper()}{str(e)[1:]}."}
    allowed = "https://www.googleapis.com/auth/cloud-platform" in scopes
    return {"available": True, "email": email, "project": project,
            "message": "" if allowed else google_hint("scope_insufficient")}


def _private(host: str) -> bool:
    if "." not in host or host.endswith((".local", ".internal", ".localhost")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (address.is_private or address.is_loopback) and not address.is_link_local


def _number(*values: Any) -> Optional[int]:
    return next((int(v) for v in values if isinstance(v, (int, float)) and v > 0), None)


def _guess(name: str) -> dict[str, bool]:
    """What a model most likely does, from its name, when its provider's list does not say."""
    low = name.lower().rsplit("/", 1)[-1]
    reasoning = bool(re.search(r"^(o\d|gpt-[5-9])|deepseek-r|reason|think|qwq|gpt-oss|magistral", low)) \
        and "chat-latest" not in low
    vision = bool(re.search(r"gpt-4o|gpt-4\.1|gpt-4-turbo|gpt-[5-9]|^o[134](?!-mini)|^o4|claude|gemini|vision|-vl|"
                            r"llava|pixtral|llama-4|gemma-3", low)) and "gpt-oss" not in low
    return {"completion_chat": True, "function_calling": True, "vision": vision, "reasoning": reasoning,
            "audio": "audio" in low}


def model_card(raw: dict) -> dict:
    """One model as it is stored and sent: whatever the admin or a list gave, in one shape."""
    name = str(raw.get("id") or "").strip()
    if not name or len(name) > 200 or re.search(r"[\s,\"\\]", name):
        raise ProviderError(f"'{name[:60]}' is not a model name.")
    caps = raw.get("capabilities") or {}
    return {
        "id": name,
        "name": str(raw.get("name") or "").strip()[:120] or None,
        "description": str(raw.get("description") or "").strip()[:400] or None,
        "max_context_length": _number(raw.get("max_context_length")),
        "max_output": _number(raw.get("max_output")),
        "capabilities": {c: bool(caps.get(c)) for c in CAPABILITIES} | {"completion_chat": True},
        #: provider: from its model list. assumed: guessed from the name. manual: entered by hand.
        "source": raw.get("source") if raw.get("source") in ("provider", "assumed", "manual") else "manual",
    }


def _from_anthropic(m: dict) -> dict:
    caps = m.get("capabilities") or {}

    def on(name: str) -> bool:
        return bool((caps.get(name) or {}).get("supported"))

    known = bool(caps)
    return {"id": m["id"], "name": m.get("display_name"), "max_context_length": m.get("max_input_tokens"),
            "max_output": m.get("max_tokens"), "source": "provider" if known else "assumed",
            "capabilities": {"function_calling": True, "vision": on("image_input") if known else True,
                             "reasoning": on("thinking")}}


def _from_google(m: dict) -> Optional[dict]:
    if "generateContent" not in (m.get("supportedGenerationMethods") or []):
        return None
    name = str(m.get("name") or "").removeprefix("models/")
    return {"id": name, "name": m.get("displayName"), "description": m.get("description"),
            "max_context_length": m.get("inputTokenLimit"), "max_output": m.get("outputTokenLimit"),
            "source": "provider", "capabilities": {**_guess(name), "reasoning": bool(m.get("thinking"))}}


def _from_vertex(m: dict) -> Optional[dict]:
    """Google's list has names only, and models of every sort: the Gemini chat models are kept."""
    name = str(m.get("name") or "").rsplit("/", 1)[-1]
    version = re.match(r"gemini-(\d+(?:\.\d+)?)-", name)
    if not version or re.search(r"live|native-audio", name):
        return None
    return {"id": f"google/{name}", "source": "assumed",
            "capabilities": {**_guess(name), "reasoning": float(version.group(1)) >= 2.5}}


def _from_openai(m: dict) -> dict:
    """OpenAI's own list has names only; OpenRouter, Groq, Together and vLLM add details."""
    name = m["id"]
    caps = _guess(name)
    top = m.get("top_provider") or {}
    context = _number(m.get("context_length"), m.get("context_window"), m.get("max_model_len"),
                      top.get("context_length"))
    inputs = (m.get("architecture") or {}).get("input_modalities")
    params = m.get("supported_parameters")
    if isinstance(inputs, list):
        caps.update(vision="image" in inputs, audio="audio" in inputs)
    if isinstance(params, list):
        caps.update(function_calling="tools" in params, reasoning="reasoning" in params)
    return {"id": name, "name": m.get("name") or m.get("display_name"), "description": m.get("description"),
            "max_context_length": context,
            "max_output": _number(top.get("max_completion_tokens"), m.get("max_completion_tokens")),
            "source": "provider" if isinstance(inputs, list) or isinstance(params, list) else "assumed",
            "capabilities": caps}


async def list_models(kind: str, base_url: str, key: str) -> list[dict]:
    """The chat models ``key`` can call, with what the provider says about each."""
    raw: list[dict] = []
    async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False) as http:
        if kind == "google":
            url = base_url.removesuffix("/openai") + "/models"
            params: dict[str, Any] = {"pageSize": 1000}
            data = await _get(http, url, {"x-goog-api-key": key}, params)
            raw = [c for c in (_from_google(m) for m in data.get("models") or []) if c]
        elif kind == VERTEX:
            raw = [c for c in (_from_vertex(m) for m in await _vertex_models(http, base_url)) if c]
        elif kind == "anthropic":
            params = {"limit": 1000}
            while True:
                data = await _get(http, f"{base_url}/v1/models", auth_headers(kind, key), params)
                raw += [_from_anthropic(m) for m in data.get("data") or [] if m.get("id")]
                if not data.get("has_more") or not data.get("last_id"):
                    break
                params = {"limit": 1000, "after_id": data["last_id"]}
        else:
            data = await _get(http, f"{base_url}/models", auth_headers(kind, key), {})
            raw = [_from_openai(m) for m in data.get("data") or [] if isinstance(m, dict) and m.get("id")]
    out: dict[str, dict] = {}
    for m in raw:
        if _NOT_CHAT.search(m["id"].rsplit("/", 1)[-1]):
            continue
        try:
            card = model_card(m)
        except ProviderError:
            continue
        out.setdefault(card["id"], card)
    return sorted(out.values(), key=lambda c: c["id"])


async def _vertex_models(http: httpx.AsyncClient, base_url: str) -> list[dict]:
    """Every model Google publishes on Vertex AI. The list is the same for every project."""
    where = VERTEX_URL.fullmatch(base_url)
    if where is None:
        raise ProviderError("That is not a Vertex AI address.")
    try:
        headers = await asyncio.to_thread(auth_headers, VERTEX, "")
    except Unsupported as e:
        raise ProviderError(f"{str(e)[0].upper()}{str(e)[1:]}.") from e
    found: list[dict] = []
    params: dict[str, Any] = {"pageSize": 200}
    for _ in range(20):
        try:
            response = await http.get("https://aiplatform.googleapis.com/v1beta1/publishers/google/models",
                                      headers=headers, params=params)
        except httpx.HTTPError as e:
            raise ProviderError(f"Vertex AI could not be reached ({type(e).__name__}).") from e
        if response.status_code == 403 and "quota project" in response.text and "x-goog-user-project" not in headers:
            headers["x-goog-user-project"] = where.group(1)
            continue
        if response.status_code != 200:
            why = google_hint(response.text) or f"Vertex AI answered {response.status_code}."
            raise ProviderError(f"{why} You can also add models by name, such as google/gemini-2.5-flash.")
        try:
            data = response.json()
        except ValueError as e:
            raise ProviderError("Vertex AI did not answer with a model list.") from e
        found += [m for m in data.get("publisherModels") or [] if isinstance(m, dict)]
        if not data.get("nextPageToken"):
            break
        params = {"pageSize": 200, "pageToken": data["nextPageToken"]}
    return found


async def _get(http: httpx.AsyncClient, url: str, headers: dict, params: dict) -> dict:
    host = urlsplit(url).hostname
    try:
        response = await http.get(url, headers=headers, params=params)
    except httpx.HTTPError as e:
        raise ProviderError(f"{host} could not be reached ({type(e).__name__}). Check the base URL.") from e
    if response.status_code in (401, 403):
        raise ProviderError(f"{host} refused this key.")
    if response.status_code == 404:
        raise ProviderError(f"{host} has no model list at this address. Check the base URL, or add models by name.")
    if response.status_code != 200:
        raise ProviderError(f"{host} answered {response.status_code}. Try again shortly.")
    try:
        data = response.json()
    except ValueError as e:
        raise ProviderError(f"{host} did not answer with a model list. Check the base URL.") from e
    return {"data": data} if isinstance(data, list) else data if isinstance(data, dict) else {}
