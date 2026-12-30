"""
Mistral-shaped chat calls, answered by another provider.

Everything in this project calls models one way: the Mistral SDK's
``chat.complete`` / ``chat.stream``. This module sits below the SDK, at the HTTP
transport. A request whose model belongs to another provider is rewritten for
that provider, sent there, and its answer is rewritten into Mistral's shape. So
every feature that calls a model works with every provider, and none of them
knows which one answered.

Two wire formats cover the providers offered:

* ``anthropic``: the Messages API.
* every other kind: the Chat Completions format (OpenAI, Azure OpenAI, Google
  Gemini's compatible endpoint, OpenRouter, Groq, vLLM, Ollama…).

One kind has no key: ``vertex`` (Google Cloud) signs in as the service account
of the VM this runs on, with a short-lived token read from the VM's metadata
address when a call needs it (:func:`google_token`).

Models differ in the parameters they accept. A 400 that names one is answered by
sending the request again without it (:meth:`Exchange.adjust`), and the model is
remembered, so the detour is taken once.

This file is used by two services and must stay the same in both:
``backend/app/model_providers/adapter.py`` and
``tool-service/app/llm/provider_adapter.py`` (a test compares them).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Iterator, Optional

import httpx

logger = logging.getLogger(__name__)

CHAT_PATH = "/v1/chat/completions"
ANTHROPIC = "anthropic"
ANTHROPIC_VERSION = "2023-06-01"
VERTEX = "vertex"
#: The only addresses a service account's token is sent to.
VERTEX_URL = re.compile(r"https://(?:[a-z0-9-]+-)?aiplatform\.googleapis\.com/v1/projects/([a-z0-9.:-]+)"
                        r"/locations/([a-z0-9-]+)/endpoints/openapi")
#: Anthropic needs an output limit on every call; used when the caller sets none.
DEFAULT_MAX_TOKENS = 16_000
MAX_ADJUSTMENTS = 5

_MODEL = re.compile(rb'"model"\s*:\s*"((?:[^"\\]|\\.)*)"')


@dataclass(frozen=True)
class Target:
    """Where one model of another provider is called, and with what."""

    slug: str                 # the prefix in "slug:model"
    kind: str                 # anthropic | openai | azure | google | vertex | openai_compatible
    base_url: str
    key: str
    model: str                # the provider's own name for it
    label: str = ""           # the provider's name, for messages
    max_output: Optional[int] = None

    @property
    def name(self) -> str:
        return f"{self.slug}:{self.model}"


def requested_model(content: bytes) -> str:
    """The first ``"model"`` in a request body, without parsing the whole of it."""
    match = _MODEL.search(content or b"")
    return json.loads(b'"' + match.group(1) + b'"') if match else ""


class Unsupported(ValueError):
    """The request asks for something this provider cannot do."""


# ── Google Cloud: the VM's service account ──────────────────────────────────

_NO_IDENTITY = ("this machine has no Google service account. It works on a Google Cloud VM "
                "that has a service account attached")
_token: dict[str, Any] = {"value": "", "until": 0.0}
_token_lock = threading.Lock()


def google_metadata(path: str) -> str:
    """One value from the VM's metadata address, which answers only inside a Google VM."""
    host = os.environ.get("GCE_METADATA_HOST") or "169.254.169.254"
    try:
        response = httpx.get(f"http://{host}/computeMetadata/v1/{path}", headers={"Metadata-Flavor": "Google"},
                             timeout=3.0, trust_env=False)
    except httpx.HTTPError as e:
        raise Unsupported(_NO_IDENTITY) from e
    # Other clouds answer on the same address; only Google sends this header back.
    if response.status_code != 200 or response.headers.get("metadata-flavor") != "Google":
        raise Unsupported(_NO_IDENTITY)
    return response.text.strip()


def google_token() -> str:
    """An access token of the VM's service account, read again shortly before it expires."""
    with _token_lock:
        if time.monotonic() < _token["until"]:
            return _token["value"]
        try:
            data = json.loads(google_metadata("instance/service-accounts/default/token"))
            value, seconds = str(data["access_token"]), float(data["expires_in"])
        except (ValueError, KeyError, TypeError) as e:
            raise e if isinstance(e, Unsupported) else Unsupported(_NO_IDENTITY) from e
        _token.update(value=value, until=time.monotonic() + seconds - 60)
        return value


def google_hint(text: str) -> str:
    """What to change in Google Cloud after a refusal; "" when the answer does not say."""
    low = text.lower()
    if "insufficient authentication scopes" in low or "scope_insufficient" in low:
        return ("The VM's access scopes do not include Vertex AI: stop the VM, set its access scope to "
                "'Allow full access to all Cloud APIs', and start it again.")
    if "service_disabled" in low or "has not been used in project" in low:
        return "Turn on the Vertex AI API (aiplatform.googleapis.com) in the project."
    if "permission_denied" in low or "permission" in low and "denied" in low:
        return "Give the VM's service account the role 'Vertex AI User' in the project."
    return ""


def auth_headers(kind: str, key: str) -> dict[str, str]:
    if kind == VERTEX:
        return {"Authorization": f"Bearer {google_token()}"}
    if kind == ANTHROPIC:
        return {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    if not key:
        return {}
    headers = {"Authorization": f"Bearer {key}"}
    if kind == "azure":
        headers["api-key"] = key
    return headers


# ── Tool call ids ───────────────────────────────────────────────────────────
# Mistral takes only nine-character ids, and a conversation can move from another
# provider to a Mistral fallback, so every id is shortened to that form. Google
# also wants what it attached to a call sent back with it.

_extras: "OrderedDict[str, Any]" = OrderedDict()
_extras_lock = threading.Lock()


def _short_id(raw: Any) -> str:
    raw = str(raw or uuid.uuid4().hex)
    if re.fullmatch(r"[A-Za-z0-9]{9}", raw):
        return raw
    return hashlib.sha256(raw.encode()).hexdigest()[:9]


def _keep_extra(call_id: str, extra: Any) -> None:
    if extra:
        with _extras_lock:
            _extras[call_id] = extra
            while len(_extras) > 4000:
                _extras.popitem(last=False)


def _tool_call(raw: dict) -> dict:
    fn = raw.get("function") or {}
    arguments = fn.get("arguments")
    call_id = _short_id(raw.get("id"))
    _keep_extra(call_id, raw.get("extra_content"))
    return {"id": call_id, "type": "function", "function": {
        "name": fn.get("name") or "",
        "arguments": arguments if isinstance(arguments, str) and arguments else json.dumps(arguments or {})}}


# ── What a model refused before ─────────────────────────────────────────────

#: (base URL, model) → body fields to leave out, or to rename.
_learned: dict[tuple[str, str], dict[str, Optional[str]]] = {}


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(c.get("text") or "" for c in content or [] if isinstance(c, dict) and c.get("type") == "text")


def _url(value: Any) -> str:
    return str(value.get("url") if isinstance(value, dict) else value or "")


def _data_url(url: str) -> Optional[tuple[str, str]]:
    """(media type, base64) of a ``data:`` URL."""
    match = re.match(r"data:([^;,]+)[^,]*;base64,(.*)", url, re.S)
    return (match.group(1), re.sub(r"\s", "", match.group(2))) if match else None


def _functions(tools: Any) -> list[dict]:
    out = []
    for tool in tools or []:
        if tool.get("type", "function") != "function":
            raise Unsupported(f"the built-in tool '{tool.get('type')}' runs only on Mistral models")
        out.append(tool.get("function") or {})
    return out


def _strip_fences(text: str) -> str:
    match = re.fullmatch(r"\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*", text, re.S)
    return match.group(1) if match else text


def _closed(schema: Any) -> Optional[dict]:
    """``schema`` with every object closed, as Anthropic's structured output needs it.
    None when it has an open object, which that cannot express."""
    ok = True

    def walk(node: Any) -> Any:
        nonlocal ok
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        out = {k: (node[k] if k in ("enum", "const", "default", "examples", "required") else walk(v))
               for k, v in node.items()}
        kind = node.get("type")
        if kind == "object" or (isinstance(kind, list) and "object" in kind):
            if not node.get("properties") or node.get("additionalProperties") not in (None, False):
                ok = False
            out["additionalProperties"] = False
        return out

    closed = walk(schema) if isinstance(schema, dict) else None
    return closed if ok else None


class Exchange:
    """One chat request to one provider: what to send, and how to read the answer."""

    def __init__(self, target: Target, body: dict) -> None:
        self.target = target
        self.source = body
        self.stream = bool(body.get("stream"))
        self.json = (body.get("response_format") or {}).get("type") in ("json_object", "json_schema")
        if target.kind == VERTEX:
            if not VERTEX_URL.fullmatch(target.base_url):
                raise Unsupported("the address is not a Vertex AI address")
            google_token()  # none here: refused before anything is sent
        if body.get("guardrails"):
            # Never dropped in silence: they are there to stop something.
            raise Unsupported("Mistral guardrails run only on Mistral models. Remove them from the "
                              "agent, or choose a Mistral model")
        self.body = self._anthropic() if target.kind == ANTHROPIC else self._openai()
        for name, new in _learned.get((target.base_url, target.model), {}).items():
            self._replace(name, new)

    # ── the request ─────────────────────────────────────────────────────

    @property
    def url(self) -> str:
        path = "/v1/messages" if self.target.kind == ANTHROPIC else "/chat/completions"
        return self.target.base_url.rstrip("/") + path

    def request(self, original: httpx.Request) -> httpx.Request:
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity",
                   "Accept": "text/event-stream" if self.stream else "application/json",
                   **auth_headers(self.target.kind, self.target.key)}
        return httpx.Request("POST", self.url, headers=headers, extensions=original.extensions,
                             content=json.dumps(self.body, ensure_ascii=False).encode("utf-8"))

    def _common(self, names: dict[str, str]) -> dict:
        return {new: self.source[old] for old, new in names.items() if self.source.get(old) is not None}

    def _openai(self) -> dict:
        src, kind = self.source, self.target.kind
        limit = "max_completion_tokens" if kind in ("openai", "azure") else "max_tokens"
        body: dict[str, Any] = {
            "model": self.target.model, "messages": [self._openai_message(m) for m in src.get("messages") or []],
            **self._common({"temperature": "temperature", "top_p": "top_p", "max_tokens": limit, "stop": "stop",
                            "random_seed": "seed", "presence_penalty": "presence_penalty",
                            "frequency_penalty": "frequency_penalty", "reasoning_effort": "reasoning_effort",
                            "response_format": "response_format", "n": "n"})}
        functions = _functions(src.get("tools"))
        if functions:
            body["tools"] = [{"type": "function", "function": {k: v for k, v in fn.items() if v is not None}}
                             for fn in functions]
            choice = src.get("tool_choice")
            if choice is not None:
                body["tool_choice"] = "required" if choice == "any" else choice
            if src.get("parallel_tool_calls") is not None:
                body["parallel_tool_calls"] = src["parallel_tool_calls"]
        if self.json and "json" not in json.dumps(body["messages"], ensure_ascii=False).lower():
            body["messages"].insert(0, {"role": "system", "content": "Answer in JSON."})
        if self.stream:
            body.update(stream=True, stream_options={"include_usage": True})
        return body

    def _openai_message(self, message: dict) -> dict:
        role, content = message.get("role"), message.get("content")
        if role == "tool":
            return {"role": "tool", "tool_call_id": message.get("tool_call_id") or "",
                    "content": _text_of(content)}
        out: dict[str, Any] = {"role": role}
        if role == "assistant":
            out["content"] = _text_of(content) or None
            calls = []
            for call in message.get("tool_calls") or []:
                entry = _tool_call(call)
                if entry["id"] in _extras:
                    entry["extra_content"] = _extras[entry["id"]]
                calls.append(entry)
            if calls:
                out["tool_calls"] = calls
            elif out["content"] is None:
                out["content"] = ""
            return out
        if isinstance(content, str) or content is None:
            return {**out, "content": content or ""}
        parts = []
        for chunk in content:
            kind = chunk.get("type")
            if kind == "text":
                parts.append({"type": "text", "text": chunk.get("text") or ""})
            elif kind == "image_url":
                parts.append({"type": "image_url", "image_url": {"url": _url(chunk.get("image_url"))}})
            elif kind == "input_audio":
                parts.append({"type": "input_audio", "input_audio": _audio(chunk.get("input_audio"))})
            elif kind not in ("thinking", "reference"):
                # Worded as attachments.refused_kinds reads it: sent again as text.
                raise Unsupported("document input is not supported by this provider")
        return {**out, "content": parts}

    def _anthropic(self) -> dict:
        src = self.source
        system = [_text_of(m.get("content")) for m in src.get("messages") or [] if m.get("role") == "system"]
        messages: list[dict] = []

        def add(role: str, blocks: list[dict]) -> None:
            if not blocks:
                return
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"] += blocks  # the results of parallel calls share one message
            else:
                messages.append({"role": role, "content": blocks})

        for m in src.get("messages") or []:
            role, content = m.get("role"), m.get("content")
            if role == "tool":
                add("user", [{"type": "tool_result", "tool_use_id": m.get("tool_call_id") or "",
                              "content": _text_of(content)}])
            elif role == "assistant":
                text = _text_of(content)
                blocks: list[dict] = [{"type": "text", "text": text}] if text.strip() else []
                for call in m.get("tool_calls") or []:
                    call = _tool_call(call)
                    try:
                        arguments = json.loads(call["function"]["arguments"])
                    except ValueError:
                        arguments = {}
                    blocks.append({"type": "tool_use", "id": call["id"], "name": call["function"]["name"],
                                   "input": arguments if isinstance(arguments, dict) else {}})
                add("assistant", blocks)
            elif role == "user":
                add("user", self._anthropic_blocks(content))
        if not messages or messages[0]["role"] != "user":
            messages.insert(0, {"role": "user", "content": [{"type": "text", "text": "Begin."}]})
        if messages[-1]["role"] == "assistant":  # a prefilled answer is refused by current models
            messages.append({"role": "user", "content": [{"type": "text", "text": "Continue."}]})

        limit = src.get("max_tokens") or min(DEFAULT_MAX_TOKENS, self.target.max_output or DEFAULT_MAX_TOKENS)
        # Sampling settings are left out: current Claude models refuse them.
        body: dict[str, Any] = {"model": self.target.model, "max_tokens": limit, "messages": messages}
        output: dict[str, Any] = {}
        effort = src.get("reasoning_effort")
        if effort and effort != "none":
            output["effort"] = effort
        fmt = src.get("response_format") or {}
        if self.json:
            schema = (fmt.get("json_schema") or {}).get("schema") or (fmt.get("json_schema") or {}).get(
                "schema_definition")
            system.append("Reply with one JSON value only: no text around it and no code fence."
                          + (f"\nIt must match this JSON schema:\n{json.dumps(schema, ensure_ascii=False)}"
                             if schema else ""))
            closed = _closed(schema)
            if closed:
                output["format"] = {"type": "json_schema", "schema": closed}
        if output:
            body["output_config"] = output
        if any(system):
            body["system"] = "\n\n".join(s for s in system if s)
        if src.get("stop"):
            stop = src["stop"] if isinstance(src["stop"], list) else [src["stop"]]
            body["stop_sequences"] = [s for s in stop if s.strip()]
        functions = _functions(src.get("tools"))
        if functions:
            body["tools"] = [{"name": fn.get("name") or "", "description": fn.get("description") or "",
                              "input_schema": {"type": "object", "properties": {}, **(fn.get("parameters") or {})}}
                             for fn in functions]
            choice = src.get("tool_choice")
            picked: Optional[dict] = None
            if isinstance(choice, dict):
                picked = {"type": "tool", "name": (choice.get("function") or {}).get("name") or ""}
            elif choice in ("any", "required"):
                picked = {"type": "any"}
            elif choice in ("auto", "none"):
                picked = {"type": choice}
            if src.get("parallel_tool_calls") is False and (picked or {}).get("type") != "none":
                picked = {**(picked or {"type": "auto"}), "disable_parallel_tool_use": True}
            if picked:
                body["tool_choice"] = picked
        if self.stream:
            body["stream"] = True
        return body

    @staticmethod
    def _anthropic_blocks(content: Any) -> list[dict]:
        if isinstance(content, str) or content is None:
            return [{"type": "text", "text": content}] if (content or "").strip() else []
        blocks: list[dict] = []
        for chunk in content:
            kind = chunk.get("type")
            if kind == "text":
                if (chunk.get("text") or "").strip():
                    blocks.append({"type": "text", "text": chunk["text"]})
            elif kind in ("image_url", "document_url"):
                url = _url(chunk.get(kind))
                data = _data_url(url)
                source = ({"type": "base64", "media_type": data[0], "data": data[1]} if data
                          else {"type": "url", "url": url})
                if kind == "document_url" and data and data[0] != "application/pdf":
                    raise Unsupported("document input is not supported by this provider")
                blocks.append({"type": "image" if kind == "image_url" else "document", "source": source})
            elif kind == "input_audio":
                raise Unsupported("audio input is not supported by this provider")
            elif kind not in ("thinking", "reference"):
                raise Unsupported("document input is not supported by this provider")
        return blocks

    # ── sending it again without what the model refused ─────────────────

    def _replace(self, name: str, new: Optional[str]) -> None:
        if name == "effort":
            output = self.body.get("output_config") or {}
            output.pop("effort", None)
            if not output:
                self.body.pop("output_config", None)
        elif name == "tool_choice" and name in self.body:
            forced = self.body[name]
            if forced in ("auto", "none") or (isinstance(forced, dict) and forced.get("type") in ("auto", "none")):
                return
            self.body[name] = "auto" if self.target.kind != ANTHROPIC else {"type": "auto"}
        elif name in self.body:
            value = self.body.pop(name)
            if new:
                self.body[new] = value

    def adjust(self, status: int, text: str) -> bool:
        """After a refusal: change the request so it may be accepted. False: it is final."""
        if status not in (400, 422):
            return False
        low, body = text.lower(), self.body
        learn: Optional[tuple[str, Optional[str]]] = None
        limit = re.search(r"max_(?:completion_)?tokens[^.]*?(?:>|at most|less than or equal to|maximum(?: value)? (?:is|of))\s*(\d+)",
                          low)
        current = next((k for k in ("max_completion_tokens", "max_tokens") if k in body), None)
        if self.target.kind == ANTHROPIC:
            output = body.get("output_config") or {}
            if "effort" in low and "effort" in output:
                learn = ("effort", None)
            elif "format" in output and ("output_config" in low or "schema" in low or "output_format" in low):
                output.pop("format")
                if not output:
                    body.pop("output_config")
                return True  # about this schema, not about the model
            elif "tool_choice" in low and (body.get("tool_choice") or {}).get("type") in ("any", "tool"):
                learn = ("tool_choice", None)
        elif "max_completion_tokens" in low and "max_tokens" in body:
            learn = ("max_tokens", "max_completion_tokens")
        elif "max_completion_tokens" in body and not limit and "max_completion_tokens" in low:
            learn = ("max_completion_tokens", "max_tokens")
        else:
            fmt = body.get("response_format")
            if fmt and ("response_format" in low or "json_schema" in low or "json mode" in low or "schema" in low):
                if fmt.get("type") == "json_schema":
                    schema = (fmt.get("json_schema") or {}).get("schema")
                    body["response_format"] = {"type": "json_object"}
                    body["messages"].append({"role": "user", "content":
                                             f"Answer in JSON that matches this schema: {json.dumps(schema)}"})
                    return True
                learn = ("response_format", None)
            for name in ("reasoning_effort", "temperature", "top_p", "parallel_tool_calls", "seed",
                         "presence_penalty", "frequency_penalty", "stop", "stream_options", "tool_choice"):
                if learn is None and name in body and re.search(rf"\b{name}\b", low):
                    learn = (name, None)
        if learn is None and limit and current and int(limit.group(1)) < int(body[current]):
            body[current] = int(limit.group(1))
            return True
        if learn is None:
            return False
        before = json.dumps(body, sort_keys=True)
        self._replace(*learn)
        if json.dumps(body, sort_keys=True) == before:
            return False
        logger.info("%s does not take %s: sent again without it", self.target.name, learn[0])
        _learned.setdefault((self.target.base_url, self.target.model), {})[learn[0]] = learn[1]
        return True

    # ── the answer ──────────────────────────────────────────────────────

    def error(self, status: int, text: str) -> tuple[int, dict]:
        """A provider's error in Mistral's shape, naming the provider and never its key."""
        message = text
        try:
            data = json.loads(text)
            data = data[0] if isinstance(data, list) and data else data
            inner = data.get("error", data) if isinstance(data, dict) else data
            message = (inner.get("message") or inner.get("detail") or text) if isinstance(inner, dict) else str(inner)
        except ValueError:
            pass
        message = str(message)
        if self.target.key:
            message = message.replace(self.target.key, "[key]")
        message = re.sub(r"\b(sk|key)-[\w*-]{6,}|\bya29\.[\w.-]+", "[key]", message)[:600]
        hint = google_hint(text) if self.target.kind == VERTEX and status == 403 else ""
        if hint:
            message = f"{hint} Google said: {message}"
        if status == 529:  # Anthropic's "overloaded"
            status = 503
        return status, {"object": "error", "type": "provider_error", "code": status,
                        "message": f"{self.target.label or self.target.slug}: {message or f'HTTP {status}'}"}

    def answer(self, status: int, text: str) -> tuple[int, dict]:
        """A provider's whole answer as Mistral's ``chat.completion``."""
        if status >= 300:
            return self.error(status, text)
        try:
            data = json.loads(text)
        except ValueError:
            return self.error(502, "the answer was not JSON. Check the base URL")
        if not isinstance(data, dict):
            return self.error(502, "the answer was not a chat completion. Check the base URL")
        if data.get("error"):  # some gateways answer 200 with an error inside
            code = data["error"].get("code") if isinstance(data["error"], dict) else None
            return self.error(code if isinstance(code, int) and code >= 400 else 502, text)
        if self.target.kind == ANTHROPIC:
            content = data.get("content") or []
            stop = data.get("stop_reason")
            refused = self._refused(stop, data.get("stop_details"))
            if refused:
                return self.error(*refused)
            usage = data.get("usage") or {}
            message = self._message(
                "".join(b.get("text") or "" for b in content if b.get("type") == "text"),
                [_tool_call({"id": b.get("id"), "function": {"name": b.get("name"), "arguments": b.get("input")}})
                 for b in content if b.get("type") == "tool_use"])
            choices = [{"index": 0, "message": message, "finish_reason": _finish(stop)}]
            return 200, self._completion(data, choices, _anthropic_usage(usage))
        choices = []
        for i, choice in enumerate(data.get("choices") or []):
            m = choice.get("message") or {}
            text_, calls = _text_of(m.get("content")), [_tool_call(c) for c in m.get("tool_calls") or []]
            if not text_ and not calls and (m.get("refusal") or choice.get("finish_reason") == "content_filter"):
                return self.error(400, f"the model declined this request. {m.get('refusal') or ''}".strip())
            choices.append({"index": choice.get("index", i), "message": self._message(text_, calls),
                            "finish_reason": "tool_calls" if calls else _finish(choice.get("finish_reason"))})
        if not choices:
            return self.error(502, "the answer had no choices. Check the base URL")
        return 200, self._completion(data, choices, _usage(data.get("usage")))

    @staticmethod
    def _refused(stop: Any, details: Any) -> Optional[tuple[int, str]]:
        if stop == "refusal":
            why = (details or {}).get("explanation") or (details or {}).get("category") or ""
            return 400, f"the model declined this request. {why}".strip()
        if stop == "schema_enforcement_failed":
            return 503, "the answer did not match the requested schema (temporary: try again)"
        return None

    def _message(self, text: str, calls: list[dict]) -> dict:
        message: dict[str, Any] = {"role": "assistant", "content": _strip_fences(text) if self.json else text}
        if calls:
            message["tool_calls"] = calls
        return message

    def _completion(self, data: dict, choices: list[dict], usage: dict) -> dict:
        return {"id": str(data.get("id") or uuid.uuid4().hex), "object": "chat.completion",
                "created": int(data.get("created") or time.time()), "model": self.target.name,
                "choices": choices, "usage": usage}


def _audio(value: Any) -> dict:
    if isinstance(value, dict) and value.get("data"):
        return {"data": value["data"], "format": value.get("format") or "wav"}
    text = _url(value)
    data = _data_url(text)
    if data:
        return {"data": data[1], "format": "mp3" if "mpeg" in data[0] or "mp3" in data[0] else "wav"}
    if text.startswith("http"):
        raise Unsupported("audio input is not supported by this provider as a link")
    return {"data": text, "format": "wav" if text.startswith("UklG") else "mp3"}


_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "pause_turn": "stop", "content_filter": "stop",
           "max_tokens": "length", "tool_use": "tool_calls", "function_call": "tool_calls"}


def _finish(reason: Any) -> str:
    reason = _FINISH.get(reason, reason)
    return reason if reason in ("stop", "length", "tool_calls", "error") else "stop"


def _usage(raw: Any) -> dict:
    raw = raw or {}
    sent, made = int(raw.get("prompt_tokens") or 0), int(raw.get("completion_tokens") or 0)
    return {"prompt_tokens": sent, "completion_tokens": made,
            "total_tokens": int(raw.get("total_tokens") or sent + made)}


def _anthropic_usage(raw: dict) -> dict:
    sent = sum(int(raw.get(k) or 0) for k in
               ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    return _usage({"prompt_tokens": sent, "completion_tokens": raw.get("output_tokens")})


# ── Streaming ───────────────────────────────────────────────────────────────


class StreamReader:
    """A provider's event stream, rewritten into Mistral's as it arrives.

    Tool calls are handed over whole at the end, as Mistral sends them; other
    providers send their arguments in fragments.
    """

    def __init__(self, exchange: Exchange) -> None:
        self.x = exchange
        self.buffer = b""
        self.id = uuid.uuid4().hex
        self.created = int(time.time())
        self.calls: "OrderedDict[int, dict]" = OrderedDict()
        self.slots: dict[int, int] = {}
        self.usage: dict = {}
        self.finish: Optional[str] = None
        self.done = False

    def _event(self, delta: dict, finish: Optional[str] = None, usage: Optional[dict] = None) -> bytes:
        chunk: dict[str, Any] = {"id": self.id, "object": "chat.completion.chunk", "created": self.created,
                                 "model": self.x.target.name,
                                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        if usage:
            chunk["usage"] = usage
        return b"data: " + json.dumps(chunk, ensure_ascii=False).encode("utf-8") + b"\n\n"

    def feed(self, data: bytes) -> bytes:
        self.buffer += data
        *lines, self.buffer = self.buffer.split(b"\n")
        out = b""
        for line in lines:
            line = line.strip()
            if not line.startswith(b"data:") or self.done:
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                out += self.close()
                continue
            try:
                event = json.loads(payload)
            except ValueError:
                continue
            if event.get("error"):
                raise httpx.ReadError(self.x.error(502, payload.decode("utf-8", "replace"))[1]["message"])
            out += self._anthropic(event) if self.x.target.kind == ANTHROPIC else self._openai(event)
        return out

    def _openai(self, event: dict) -> bytes:
        if event.get("usage"):
            self.usage = _usage(event["usage"])
        out = b""
        for choice in (event.get("choices") or [])[:1]:
            delta = choice.get("delta") or {}
            thinking = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(thinking, str) and thinking:
                out += self._event({"content": _thinking(thinking)})
            if delta.get("content"):
                out += self._event({"content": _text_of(delta["content"])})
            for part in delta.get("tool_calls") or []:
                fn = part.get("function") or {}
                call = self._call(part.get("index") or 0, part.get("id"), fn.get("name"))
                call["id"] = part.get("id") or call.get("id")
                call["extra_content"] = part.get("extra_content") or call.get("extra_content")
                call["function"]["name"] += fn.get("name") or ""
                call["function"]["arguments"] += fn.get("arguments") or ""
            if choice.get("finish_reason"):
                self.finish = _finish(choice["finish_reason"])
        return out

    def _call(self, index: int, call_id: Any, name: Any) -> dict:
        """The call a fragment belongs to. Gemini gives parallel calls no index: a
        fragment that names a function under a new id starts another call."""
        slot = self.slots.setdefault(index, index)
        old = self.calls.get(slot)
        if old and name and old["function"]["name"] and call_id != old.get("id"):
            slot = self.slots[index] = max(self.calls) + 1
        return self.calls.setdefault(slot, {"function": {"name": "", "arguments": ""}})

    def _anthropic(self, event: dict) -> bytes:
        kind = event.get("type")
        if kind == "message_start":
            self.usage = dict((event.get("message") or {}).get("usage") or {})
        elif kind == "content_block_start":
            block = event.get("content_block") or {}
            if block.get("type") == "tool_use":
                self.calls[event.get("index") or 0] = {
                    "id": block.get("id"), "function": {"name": block.get("name") or "", "arguments": ""}}
        elif kind == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and delta.get("text"):
                return self._event({"content": delta["text"]})
            if delta.get("type") == "thinking_delta" and delta.get("thinking"):
                return self._event({"content": _thinking(delta["thinking"])})
            if delta.get("type") == "input_json_delta" and (event.get("index") or 0) in self.calls:
                self.calls[event.get("index") or 0]["function"]["arguments"] += delta.get("partial_json") or ""
        elif kind == "message_delta":
            delta = event.get("delta") or {}
            refused = self.x._refused(delta.get("stop_reason"), delta.get("stop_details"))
            if refused:
                raise httpx.ReadError(self.x.error(*refused)[1]["message"])
            self.finish = _finish(delta.get("stop_reason")) if delta.get("stop_reason") else self.finish
            self.usage.update(event.get("usage") or {})
        elif kind == "message_stop":
            return self.close()
        return b""

    def close(self) -> bytes:
        """The last event: tool calls, why it ended, and the tokens used."""
        if self.done:
            return b""
        self.done = True
        calls = [_tool_call(c) for c in self.calls.values() if c["function"]["name"]]
        usage = _anthropic_usage(self.usage) if self.x.target.kind == ANTHROPIC else self.usage
        delta: dict[str, Any] = {"content": ""}
        if calls:
            delta["tool_calls"] = calls
        return self._event(delta, "tool_calls" if calls else self.finish or "stop", usage) + b"data: [DONE]\n\n"


def _thinking(text: str) -> list[dict]:
    return [{"type": "thinking", "thinking": [{"type": "text", "text": text}]}]


class _SyncStream(httpx.SyncByteStream):
    def __init__(self, response: httpx.Response, reader: StreamReader) -> None:
        self._response, self._reader = response, reader

    def __iter__(self) -> Iterator[bytes]:
        for data in self._response.stream:  # type: ignore[union-attr]
            out = self._reader.feed(data)
            if out:
                yield out
        yield self._reader.close()

    def close(self) -> None:
        self._response.close()


class _AsyncStream(httpx.AsyncByteStream):
    def __init__(self, response: httpx.Response, reader: StreamReader) -> None:
        self._response, self._reader = response, reader

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for data in self._response.stream:  # type: ignore[union-attr]
            out = self._reader.feed(data)
            if out:
                yield out
        yield self._reader.close()

    async def aclose(self) -> None:
        await self._response.aclose()


# ── The transports' entry points ────────────────────────────────────────────


def _reply(request: httpx.Request, status: int, data: dict, headers: Optional[httpx.Headers] = None) -> httpx.Response:
    keep = {k: headers[k] for k in ("retry-after",) if headers is not None and k in headers}
    return httpx.Response(status, json=data, headers=keep, request=request)


def refusal(request: httpx.Request, message: str, status: int = 400) -> httpx.Response:
    """An answer made here: the call was not sent anywhere."""
    return _reply(request, status, {"object": "error", "type": "provider_error", "code": status,
                                    "message": message})


def _prepare(request: httpx.Request, target: Target) -> tuple[Optional[Exchange], Optional[httpx.Response]]:
    try:
        return Exchange(target, json.loads(request.content)), None
    except Unsupported as e:
        return None, refusal(request, f"{target.label or target.slug}: {e}")


def _streaming(request: httpx.Request, stream: Any) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream, request=request)


def send(request: httpx.Request, target: Target,
         forward: Callable[[httpx.Request], httpx.Response]) -> httpx.Response:
    """Answer a Mistral chat request with ``target``. ``forward`` sends one HTTP request."""
    exchange, early = _prepare(request, target)
    if exchange is None:
        return early  # type: ignore[return-value]
    for attempt in range(MAX_ADJUSTMENTS + 1):
        response = forward(exchange.request(request))
        if exchange.stream and response.status_code < 300:
            return _streaming(request, _SyncStream(response, StreamReader(exchange)))
        text = response.read().decode("utf-8", "replace")
        response.close()
        if attempt == MAX_ADJUSTMENTS or not exchange.adjust(response.status_code, text):
            break
    return _reply(request, *exchange.answer(response.status_code, text), response.headers)


async def asend(request: httpx.Request, target: Target,
                forward: Callable[[httpx.Request], Awaitable[httpx.Response]]) -> httpx.Response:
    """:func:`send`, awaited."""
    # Off the event loop where preparing may read a token.
    exchange, early = (await asyncio.to_thread(_prepare, request, target) if target.kind == VERTEX
                       else _prepare(request, target))
    if exchange is None:
        return early  # type: ignore[return-value]
    for attempt in range(MAX_ADJUSTMENTS + 1):
        response = await forward(exchange.request(request))
        if exchange.stream and response.status_code < 300:
            return _streaming(request, _AsyncStream(response, StreamReader(exchange)))
        text = (await response.aread()).decode("utf-8", "replace")
        await response.aclose()
        if attempt == MAX_ADJUSTMENTS or not exchange.adjust(response.status_code, text):
            break
    return _reply(request, *exchange.answer(response.status_code, text), response.headers)
