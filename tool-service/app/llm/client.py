"""
The one place this service talks to Mistral.

Handles everything that is about the transport rather than the task: timeouts,
rate limits, jittered backoff, the fallback model, and the shape reasoning
models answer in.

Reasoning responses
-------------------
With ``reasoning_effort`` set, ``message.content`` is not a string but a list
of chunks — a ``ThinkChunk`` followed by one or more ``TextChunk``. Only the
text chunks are the answer; treating the list as a string (as the previous
client did with ``.strip()``) raises, and joining the thinking in would put the
model's working notes into the generated module.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from typing import Any, Optional

import concurrent.futures
import contextvars

from app import metrics
from app.config import settings
from app.llm import speed
from app.llm.routes import ModelRoute, other_model, route_for

logger = logging.getLogger(__name__)

#: Threads for hedged model calls (a call left behind runs on to its own timeout).
_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix="llm")


class LLMUnavailable(Exception):
    """No model on the route answered within its attempt budget."""


def _is_timeout(exc: Exception) -> bool:
    text = str(exc).lower()
    return "timed out" in text or "timeout" in text


def _is_retryable(exc: Exception) -> bool:
    """Rate limits and gateway errors are worth another go on the same model; a 400 is not.

    Nor is a timeout: a model that took its whole budget once takes it again —
    three 5-minute waits used up a build's time before the fallback was tried.
    The next model is asked instead.
    """
    if _is_timeout(exc):
        return False
    text = str(exc).lower()
    return any(marker in text for marker in ("429", "rate limit", "502", "503", "504",
                                             "connection", "temporarily"))


def _is_rate_limited(exc: Exception) -> bool:
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "rate_limited" in text


def _retry_after(exc: Exception) -> Optional[float]:
    """The server's ``Retry-After`` in seconds, when the error carries one."""
    for name in ("raw_response", "response"):
        headers = getattr(getattr(exc, name, None), "headers", None)
        if headers is None:
            continue
        try:
            value = headers.get("retry-after") or headers.get("Retry-After")
            return max(0.0, float(value)) if value not in (None, "") else None
        except (TypeError, ValueError):
            return None
    return None


#: Per model: until when (time.monotonic) every caller waits before asking it
#: again. A rate limit is the workspace's, not one call's: the synthesis
#: workers, hedges and checks that share the model pause together instead of
#: retrying in step and keeping the limit exceeded.
_COOLDOWN: dict[str, float] = {}
_COOLDOWN_LOCK = threading.Lock()


def _cool_down(model: str, seconds: float) -> None:
    with _COOLDOWN_LOCK:
        _COOLDOWN[model] = max(_COOLDOWN.get(model, 0.0), time.monotonic() + seconds)


def _cooldown_left(model: str) -> float:
    with _COOLDOWN_LOCK:
        return max(0.0, _COOLDOWN.get(model, 0.0) - time.monotonic())


#: Models a server said it does not have ("Invalid model"), by server: tried last
#: for an hour, so every call does not open with a refused request.
_UNKNOWN: dict[tuple[str, str], float] = {}
UNKNOWN_MODEL_SECONDS = 3600.0


def _server() -> str:
    from app.workspace_key import current_base_url

    return current_base_url()


def _is_unknown_model(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "invalid_model" in text or "invalid model" in text or "model not found" in text


def _note_unknown(model: str, exc: BaseException) -> None:
    if not _is_unknown_model(exc):
        return
    key = (_server(), model)
    with _COOLDOWN_LOCK:
        first = _UNKNOWN.get(key, 0.0) <= time.monotonic()
        _UNKNOWN[key] = time.monotonic() + UNKNOWN_MODEL_SECONDS
    if first:
        logger.warning("%s is not available on %s: the route's other model is tried first for the "
                       "next hour. Set a model this server has under Settings → Tool Service model "
                       "routes.", model, key[0])


def _known_first(order: list[str]) -> list[str]:
    """``order`` with the models this server refused lately moved to the end."""
    server, now = _server(), time.monotonic()
    with _COOLDOWN_LOCK:
        unknown = {m for m in order if _UNKNOWN.get((server, m), 0.0) > now}
    return [m for m in order if m not in unknown] + [m for m in order if m in unknown]


class _Retries:
    """How long to wait before the next attempt on one model, or None to give up.

    A rate limit gets its own, longer budget (TOOL_MODEL_RATE_LIMIT_ATTEMPTS,
    waits doubling from 4 s up to TOOL_MODEL_RATE_LIMIT_MAX_DELAY, or the
    server's Retry-After), and pauses every caller of the model. Any other
    transport error keeps the short budget (TOOL_MODEL_MAX_ATTEMPTS)."""

    def __init__(self, model: str):
        self.model, self.transport, self.limited = model, 0, 0

    def delay(self, exc: Exception) -> Optional[float]:
        if _is_rate_limited(exc):
            self.limited += 1
            if self.limited >= max(1, int(getattr(settings, "TOOL_MODEL_RATE_LIMIT_ATTEMPTS", 6))):
                return None
            cap = max(1.0, float(getattr(settings, "TOOL_MODEL_RATE_LIMIT_MAX_DELAY", 60)))
            base = min(cap, _retry_after(exc) or 4.0 * 2 ** (self.limited - 1))
            wait = base + random.uniform(0, max(1.0, base * 0.25))
            _cool_down(self.model, wait)
            metrics.incr("llm.rate_limited")
            return wait
        self.transport += 1
        if self.transport >= max(1, int(settings.TOOL_MODEL_MAX_ATTEMPTS)):
            return None
        return (2 ** (self.transport - 1)) + random.uniform(0, 1)


def _rejects_effort(exc: Exception) -> bool:
    """The model refused the ``reasoning_effort`` value (or reasoning altogether).

    Seen verbatim: "reasoning_effort none is not supported for this model" and
    "reasoning_effort is not enabled for this model".
    """
    text = str(exc).lower()
    return "reasoning_effort" in text and any(
        marker in text for marker in ("not supported", "not enabled", "invalid", "unsupported"))


def _rejects_schema(exc: Exception) -> bool:
    """The model (or the API for it) refused a ``json_schema`` response format.

    Answered with plain JSON mode instead: the caller validates what it reads
    either way, so a schema is a better first try, not a requirement.
    """
    text = str(exc).lower()
    return ("json_schema" in text or "response_format" in text or "schema" in text) and any(
        marker in text for marker in ("not supported", "unsupported", "invalid", "not enabled",
                                      "400", "422"))


def response_format(json_mode: Any) -> Optional[dict]:
    """The ``response_format`` for a call.

    ``json_mode`` is False (none), True (``json_object``) or a schema dict
    ``{"name", "schema", "description"?}`` (``json_schema``, not strict: the
    tool schemas it carries use keywords strict mode refuses).
    """
    if not json_mode:
        return None
    if isinstance(json_mode, dict) and isinstance(json_mode.get("schema"), dict):
        spec = {"name": str(json_mode.get("name") or "answer")[:64], "schema": json_mode["schema"],
                "strict": False}
        if json_mode.get("description"):
            spec["description"] = str(json_mode["description"])
        return {"type": "json_schema", "json_schema": spec}
    return {"type": "json_object"}


def extract_text(content: Any) -> str:
    """The answer text from a message's content, whatever its shape."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for chunk in content:
            # TextChunk has .text; ThinkChunk has .thinking and must be skipped.
            chunk_type = getattr(chunk, "type", None) or (
                chunk.get("type") if isinstance(chunk, dict) else None
            )
            if chunk_type == "thinking":
                continue
            text = getattr(chunk, "text", None)
            if text is None and isinstance(chunk, dict):
                text = chunk.get("text")
            if isinstance(text, str):
                parts.append(text)
        return "".join(parts)
    return str(content)


_FENCE = re.compile(r"^```[a-zA-Z0-9_+-]*\s*\n(.*?)\n?```\s*$", re.DOTALL)
_EMBEDDED_FENCE = re.compile(r"```[a-zA-Z0-9_+-]*[ \t]*\n(.*?)```", re.DOTALL)


def strip_fences(text: str) -> str:
    """The code in a model answer, without markdown fences or surrounding prose.

    Models sometimes explain before the code despite instructions (seen in a
    real repair: "The solution involves using the decimal module…" followed by
    a fenced module). The largest fenced block is taken as the answer then;
    passing the prose on made the attempt a SyntaxError on line 1.
    """
    text = (text or "").strip()
    match = _FENCE.match(text)
    if match:
        return match.group(1).strip()
    blocks = _EMBEDDED_FENCE.findall(text)
    if blocks:
        return max(blocks, key=len).strip()
    if text.startswith("```"):
        lines = [ln for ln in text.split("\n") if not ln.strip().startswith("```")]
        return "\n".join(lines).strip()
    return text


#: (key fingerprint, base URL, timeout_ms) → SDK client. A client owns an HTTP connection
#: pool; building one per call meant a new TCP and TLS handshake for every model
#: call of every synthesis. Bounded: a key change or a new timeout adds one.
_CLIENTS: dict[tuple[str, str, int], Any] = {}
_CLIENTS_LOCK = threading.Lock()
_MAX_CLIENTS = 32


def _client(timeout_ms: int):
    # Imported lazily so the pure-logic modules (and their tests) do not need
    # the SDK importable just to load.
    import mistralai.client

    from app.workspace_key import current_api_key, current_base_url, current_providers, fingerprint

    # The caller's workspace key and its Mistral environment when the backend
    # sent them (app/workspace_key.py).
    key = current_api_key()
    base = current_base_url()
    others = bool(current_providers())  # which ones is read at each call
    cache_key = (fingerprint(key), base, int(timeout_ms), others)
    with _CLIENTS_LOCK:
        hit = _CLIENTS.get(cache_key)
        # Compared by class too, so a client built before the SDK was swapped
        # (tests patch mistralai.client.Mistral) is not handed out.
        if hit is not None and type(hit) is mistralai.client.Mistral:
            return hit
        extra = {}
        if others:
            from app.llm import provider_transport

            extra = provider_transport.clients()
        client = mistralai.client.Mistral(api_key=key, server_url=base, timeout_ms=timeout_ms, **extra)
        if len(_CLIENTS) >= _MAX_CLIENTS:
            _CLIENTS.clear()
        _CLIENTS[cache_key] = client
        return client


def _kwargs(route: ModelRoute, model: str, messages: list[dict], *,
            json_mode: Any, use_effort: bool) -> dict:
    kwargs: dict = {"model": model, "messages": messages}
    if use_effort and route.reasoning_effort:
        kwargs["reasoning_effort"] = route.reasoning_effort
    if route.temperature is not None:
        kwargs["temperature"] = route.temperature
    if route.max_tokens:
        kwargs["max_tokens"] = route.max_tokens
    fmt = response_format(json_mode)
    if fmt:
        kwargs["response_format"] = fmt
    return kwargs


def _call(route: ModelRoute, model: str, messages: list[dict], *,
          json_mode: Any, use_effort: bool) -> tuple[str, Any]:
    kwargs = _kwargs(route, model, messages, json_mode=json_mode, use_effort=use_effort)
    response = _client(route.timeout_ms).chat.complete(**kwargs)
    return extract_text(response.choices[0].message.content), getattr(response, "usage", None)


def _attempt_model(route: ModelRoute, model: str, messages: list[dict],
                   json_mode: Any) -> tuple[str, Any]:
    """Call one model with transport retries. Raises the last error."""
    retries = _Retries(model)
    # The fallback reasons too when it can; a model that rejects the effort is
    # asked again without it (below).
    use_effort = True
    while True:
        left = _cooldown_left(model)
        if left > 0:
            time.sleep(left)
        try:
            try:
                return _call(route, model, messages, json_mode=json_mode, use_effort=use_effort)
            except Exception as e:  # noqa: BLE001
                if isinstance(json_mode, dict) and _rejects_schema(e) and not _rejects_effort(e):
                    # Not a failed attempt either: plain JSON mode from here on.
                    logger.warning("%s refused the JSON schema for %s — asking in JSON mode (%s)",
                                   model, route.role, str(e)[:200])
                    metrics.incr(f"llm.{route.role}.schema_refused")
                    json_mode = True
                    return _call(route, model, messages, json_mode=True, use_effort=use_effort)
                if not (use_effort and _rejects_effort(e)):
                    raise
                # Not a failed attempt: the model answers, just not with this parameter.
                logger.warning("%s rejected reasoning_effort=%s — retrying without it",
                               model, route.reasoning_effort)
                use_effort = False
                return _call(route, model, messages, json_mode=json_mode, use_effort=False)
        except Exception as e:  # noqa: BLE001 — classified below
            if not _is_retryable(e):
                raise
            # Jittered: several jobs run at once, and synchronised retries
            # rate-limit each other.
            delay = retries.delay(e)
            if delay is None:
                raise
            logger.warning("%s/%s %s — retrying in %.1fs", route.role, model,
                           "rate-limited" if _is_rate_limited(e) else f"unavailable ({type(e).__name__})",
                           delay)
            time.sleep(delay)


def complete(role: str, messages: list[dict], *, json_mode: Any = False) -> tuple[str, str]:
    """Ask the model on ``role``'s route. Returns ``(text, model_used)``.

    ``json_mode``: False, True (JSON mode) or a schema dict (see :func:`response_format`).

    Tries the route's model, then its fallback. Raises :class:`LLMUnavailable`
    when neither answers — never a raw transport error, so a caller can turn it
    into a result instead of a 500.
    """
    route = route_for(role)
    primary = route.model
    fallback = other_model(primary, route.fallback_model)
    errors: list[str] = []

    def ask(model: str) -> tuple[str, Any, float]:
        started = time.monotonic()
        text, usage = _attempt_model(route, model, messages, json_mode)
        elapsed = time.monotonic() - started
        speed.record(model, elapsed)
        return text, usage, elapsed

    def done(model: str, text: str, usage: Any, elapsed: float) -> tuple[str, str]:
        metrics.incr(f"llm.{role}.{model}.ok")
        metrics.observe(f"llm.{role}.seconds", elapsed)
        tokens = getattr(usage, "total_tokens", None)
        if isinstance(tokens, (int, float)):
            metrics.observe(f"llm.{role}.tokens", float(tokens))
        logger.info("%s: %s answered %d chars in %.1fs", role, model, len(text), elapsed)
        return text, model

    def failed(model: str, e: BaseException) -> None:
        errors.append(f"{model}: {type(e).__name__}: {e}")
        metrics.incr(f"llm.{role}.{model}.error")
        logger.warning("%s: %s failed: %s", role, model, e)
        _note_unknown(model, e)

    order = [primary] + ([fallback] if fallback else [])
    if fallback and speed.skipped(primary):
        order = [fallback, primary]  # the primary has been too slow lately
    order = _known_first(order)

    hedge = float(getattr(settings, "TOOL_MODEL_HEDGE_SECONDS", 0) or 0)
    first, second = order[0], (order[1] if len(order) > 1 else None)
    if second and hedge > 0 and speed.expected(second) < speed.expected(first):
        # Race: the first model gets a head start; if it has not answered by then,
        # the second is asked too and the first good answer is used.
        started = time.monotonic()
        # Each pool thread gets its own copy of the caller's context, so the
        # hedged call uses the caller's workspace key too.
        future = _POOL.submit(contextvars.copy_context().run, ask, first)
        try:
            return done(first, *future.result(timeout=hedge))
        except concurrent.futures.TimeoutError:
            logger.warning("%s: %s has not answered after %.0fs — also asking %s",
                           role, first, hedge, second)
            other = _POOL.submit(contextvars.copy_context().run, ask, second)
            pending = {future: first, other: second}
            while pending:
                finished, _ = concurrent.futures.wait(pending, return_when=concurrent.futures.FIRST_COMPLETED)
                for f in finished:
                    model = pending.pop(f)
                    if f.exception() is None:
                        if model == second:
                            speed.strike(first, time.monotonic() - started, "the fallback answered first")
                        return done(model, *f.result())
                    failed(model, f.exception())
            raise LLMUnavailable(f"No model answered for '{role}': " + " | ".join(errors))
        except Exception as e:  # noqa: BLE001 — the first model failed outright
            if _is_timeout(e):
                speed.strike(first, time.monotonic() - started, "it timed out")
            failed(first, e)
            order = [second]

    for model in order:
        started = time.monotonic()
        try:
            return done(model, *ask(model))
        except Exception as e:  # noqa: BLE001
            if _is_timeout(e):
                speed.strike(model, time.monotonic() - started, "it timed out")
            failed(model, e)
    raise LLMUnavailable(f"No model answered for '{role}': " + " | ".join(errors))


def complete_with_tools(role: str, messages: list[dict], tools: list[dict]) -> tuple[Any, str]:
    """One function-calling turn on ``role``'s route: ``(message, model_used)``.

    The route's model, then its fallback, each with the same retries, rate-limit
    waits and effort handling as :func:`complete`. Not raced: a conversation with
    tool calls stays with the model that answers it.
    """
    route = route_for(role)
    fallback = other_model(route.model, route.fallback_model)
    order = [route.model] + ([fallback] if fallback else [])
    if fallback and speed.skipped(route.model):
        order.reverse()
    errors: list[str] = []
    for model in _known_first(order):
        retries, use_effort = _Retries(model), True
        while True:
            left = _cooldown_left(model)
            if left > 0:
                time.sleep(left)
            started = time.monotonic()
            try:
                kwargs = _kwargs(route, model, messages, json_mode=False, use_effort=use_effort)
                response = _client(route.timeout_ms).chat.complete(**kwargs, tools=tools, tool_choice="auto")
                message = response.choices[0].message
                speed.record(model, time.monotonic() - started)
                metrics.incr(f"llm.{role}.{model}.ok")
                return message, model
            except Exception as e:  # noqa: BLE001 — classified
                if use_effort and route.reasoning_effort and _rejects_effort(e):
                    use_effort = False
                    continue
                delay = retries.delay(e) if _is_retryable(e) else None
                if delay is not None:
                    time.sleep(delay)
                    continue
                if _is_timeout(e):
                    speed.strike(model, time.monotonic() - started, "it timed out")
                errors.append(f"{model}: {type(e).__name__}: {e}")
                metrics.incr(f"llm.{role}.{model}.error")
                _note_unknown(model, e)
                break
    raise LLMUnavailable(f"No model answered for '{role}': " + " | ".join(errors))


def _json_mode(schema: Optional[dict], schema_name: str) -> Any:
    if schema is not None and getattr(settings, "STRUCTURED_OUTPUTS", True):
        return {"name": schema_name, "schema": schema}
    return True


def _parse_json(text: str) -> Any:
    text = strip_fences(text)
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


def complete_json(role: str, messages: list[dict], *, schema: Optional[dict] = None,
                  schema_name: str = "answer") -> tuple[Any, str]:
    """:func:`complete` in JSON mode, parsed. Raises ``ValueError`` on bad JSON.

    With ``schema`` (a JSON schema) and ``STRUCTURED_OUTPUTS`` on, the answer
    is asked for in that schema; the caller still validates what it reads.
    """
    text, model = complete(role, messages, json_mode=_json_mode(schema, schema_name))
    return _parse_json(text), model


# ── async (5.2) ─────────────────────────────────────────────────────────────
# The same route, retries, fallback, speed record and hedge as complete(), on
# the SDK's async client: a caller on an event loop awaits the model instead of
# holding a thread for the whole call. The client (and its connection pool) is
# the one _client() caches; the workspace key comes from the caller's context,
# which asyncio tasks copy.


async def _call_async(route: ModelRoute, model: str, messages: list[dict], *,
                      json_mode: Any, use_effort: bool) -> tuple[str, Any]:
    kwargs = _kwargs(route, model, messages, json_mode=json_mode, use_effort=use_effort)
    response = await _client(route.timeout_ms).chat.complete_async(**kwargs)
    return extract_text(response.choices[0].message.content), getattr(response, "usage", None)


async def _attempt_model_async(route: ModelRoute, model: str, messages: list[dict],
                               json_mode: Any) -> tuple[str, Any]:
    """:func:`_attempt_model` on the event loop. Raises the last error."""
    import asyncio

    retries = _Retries(model)
    use_effort = True
    while True:
        left = _cooldown_left(model)
        if left > 0:
            await asyncio.sleep(left)
        try:
            try:
                return await _call_async(route, model, messages, json_mode=json_mode,
                                         use_effort=use_effort)
            except Exception as e:  # noqa: BLE001
                if isinstance(json_mode, dict) and _rejects_schema(e) and not _rejects_effort(e):
                    logger.warning("%s refused the JSON schema for %s — asking in JSON mode (%s)",
                                   model, route.role, str(e)[:200])
                    metrics.incr(f"llm.{route.role}.schema_refused")
                    json_mode = True
                    return await _call_async(route, model, messages, json_mode=True,
                                             use_effort=use_effort)
                if not (use_effort and _rejects_effort(e)):
                    raise
                logger.warning("%s rejected reasoning_effort=%s — retrying without it",
                               model, route.reasoning_effort)
                use_effort = False
                return await _call_async(route, model, messages, json_mode=json_mode,
                                         use_effort=False)
        except Exception as e:  # noqa: BLE001 — classified below
            if not _is_retryable(e):
                raise
            delay = retries.delay(e)
            if delay is None:
                raise
            logger.warning("%s/%s %s — retrying in %.1fs", route.role, model,
                           "rate-limited" if _is_rate_limited(e) else f"unavailable ({type(e).__name__})",
                           delay)
            await asyncio.sleep(delay)


async def acomplete(role: str, messages: list[dict], *, json_mode: Any = False) -> tuple[str, str]:
    """:func:`complete`, awaited. Returns ``(text, model_used)``; raises
    :class:`LLMUnavailable` when neither the route's model nor its fallback answers."""
    import asyncio

    route = route_for(role)
    primary = route.model
    fallback = other_model(primary, route.fallback_model)
    errors: list[str] = []

    async def ask(model: str) -> tuple[str, Any, float]:
        started = time.monotonic()
        text, usage = await _attempt_model_async(route, model, messages, json_mode)
        elapsed = time.monotonic() - started
        speed.record(model, elapsed)
        return text, usage, elapsed

    def done(model: str, text: str, usage: Any, elapsed: float) -> tuple[str, str]:
        metrics.incr(f"llm.{role}.{model}.ok")
        metrics.observe(f"llm.{role}.seconds", elapsed)
        tokens = getattr(usage, "total_tokens", None)
        if isinstance(tokens, (int, float)):
            metrics.observe(f"llm.{role}.tokens", float(tokens))
        logger.info("%s: %s answered %d chars in %.1fs", role, model, len(text), elapsed)
        return text, model

    def failed(model: str, e: BaseException) -> None:
        errors.append(f"{model}: {type(e).__name__}: {e}")
        metrics.incr(f"llm.{role}.{model}.error")
        logger.warning("%s: %s failed: %s", role, model, e)
        _note_unknown(model, e)

    order = [primary] + ([fallback] if fallback else [])
    if fallback and speed.skipped(primary):
        order = [fallback, primary]
    order = _known_first(order)

    hedge = float(getattr(settings, "TOOL_MODEL_HEDGE_SECONDS", 0) or 0)
    first, second = order[0], (order[1] if len(order) > 1 else None)
    if second and hedge > 0 and speed.expected(second) < speed.expected(first):
        started = time.monotonic()
        first_task = asyncio.ensure_future(ask(first))
        finished, _ = await asyncio.wait({first_task}, timeout=hedge)
        if not finished:
            logger.warning("%s: %s has not answered after %.0fs — also asking %s",
                           role, first, hedge, second)
            second_task = asyncio.ensure_future(ask(second))
            pending = {first_task: first, second_task: second}
            while pending:
                finished, _ = await asyncio.wait(set(pending), return_when=asyncio.FIRST_COMPLETED)
                for task in finished:
                    model = pending.pop(task)
                    if task.exception() is None:
                        if model == second:
                            speed.strike(first, time.monotonic() - started,
                                         "the fallback answered first")
                        for other in pending:
                            other.cancel()
                        return done(model, *task.result())
                    failed(model, task.exception())
            raise LLMUnavailable(f"No model answered for '{role}': " + " | ".join(errors))
        error = first_task.exception()
        if error is None:
            return done(first, *first_task.result())
        if _is_timeout(error):
            speed.strike(first, time.monotonic() - started, "it timed out")
        failed(first, error)
        order = [second]

    for model in order:
        started = time.monotonic()
        try:
            return done(model, *(await ask(model)))
        except Exception as e:  # noqa: BLE001
            if _is_timeout(e):
                speed.strike(model, time.monotonic() - started, "it timed out")
            failed(model, e)
    raise LLMUnavailable(f"No model answered for '{role}': " + " | ".join(errors))


async def acomplete_json(role: str, messages: list[dict], *, schema: Optional[dict] = None,
                         schema_name: str = "answer") -> tuple[Any, str]:
    """:func:`complete_json`, awaited."""
    text, model = await acomplete(role, messages, json_mode=_json_mode(schema, schema_name))
    return _parse_json(text), model
