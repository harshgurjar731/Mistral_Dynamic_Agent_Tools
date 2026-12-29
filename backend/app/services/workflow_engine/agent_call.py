"""
Calling an agent so that one slow model cannot fail a run.

Measured on the deployment's own prompt (the drafting agent of the electricity
dispute workflow, 4 000 characters in, 77 out):

    mistral-large-latest   148.0 s        mistral-medium-2604   1.5 s
    mistral-large-4        139.8 s        mistral-small-2603    2.5 s

The agent ran on the large model, the HTTP client gives up after 120 s, and the
call was made once: every run of the workflow failed at that step.

An agent call now:

* has its own time limit (``AGENT_CALL_TIMEOUT_SECONDS``), not the client's;
* is retried on a rate limit (backoff) and once on any other transient failure;
* is **hedged**: when the agent's model has not answered after
  ``AGENT_HEDGE_SECONDS``, the same agent — its instructions, its function
  tools, its guardrails, its sampling settings — is also run on
  ``AGENT_FALLBACK_MODEL``, and the first answer is used. A model that loses is
  skipped for a while (``app.core.model_speed``), so the next step does not
  wait at all.

The fallback is the agent's own definition on another model, sent through the
chat-completion endpoint with the agent's guardrails attached. It is not used
for an agent with built-in connectors (web search, document library, code
interpreter…): only Mistral's agent runtime executes those, so such an agent is
retried on its own model instead.

A document library is not always a reason to be such an agent. The library of a
run's document input only repeats what the step's prompt already carries in full,
so that step runs the agent's definition without it (``without_libraries``) and
gets all of the above.

Which model answered is written to ``trace`` and logged — never silent.
"""

from __future__ import annotations

import asyncio

from app.services import mistral_async
import logging
import random
import threading
import time
from typing import Any, Optional

from app.services.workflow_engine.failures import is_transient

logger = logging.getLogger(__name__)

_PROFILE_TTL = 60.0
_profiles: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()

#: Rate-limit retries per model, and the first wait between them (seconds).
RATE_LIMIT_ATTEMPTS = 5
RATE_LIMIT_BASE = 2.0
#: The pause before the one more try after any other transient failure (seconds).
TRANSIENT_WAIT = 2.0


def _is_rate_limit(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "429" in text or "rate limit" in text or "too many requests" in text


def _settings():
    from app.config import settings

    return settings


def fallback_model(model: str) -> Optional[str]:
    """The model an agent on ``model`` falls back to; None when there is none (or it is off)."""
    s = _settings()
    wanted = str(getattr(s, "AGENT_FALLBACK_MODEL", "") or "").strip()
    if wanted.lower() in ("", "none", "off"):
        return None
    from app.agents_runtime import providers

    if wanted != model:
        return wanted if providers.usable(wanted) else None
    # The agent already runs on the fallback: the next tier down is the second model.
    small = str(getattr(s, "AGENT_MODEL_SMALL", "") or "").strip()
    return small if small and small != model else None


def _fetch_profile(agent_id: str, version: Optional[int] = None) -> dict:
    """The agent's definition as Mistral holds it (raw JSON); ``version`` for an older one."""
    from app.services import agent_service

    params = {"agent_version": version} if version is not None else None
    resp = agent_service._http_client.get(f"/v1/agents/{agent_id}", params=params)
    resp.raise_for_status()
    raw = resp.json()
    tools = [t for t in raw.get("tools") or [] if isinstance(t, dict)]
    return {
        "version": raw.get("version"),
        "model": raw.get("model") or "",
        "instructions": raw.get("instructions") or "",
        "tools": tools,
        "guardrails": raw.get("guardrails") or [],
        "completion_args": raw.get("completion_args") or {},
        # Only function tools run outside Mistral's agent runtime.
        "handoffs": bool(raw.get("handoffs")),
        "portable": all(t.get("type") == "function" for t in tools) and not raw.get("handoffs"),
    }


class LocalAgentNeedsConversations(RuntimeError):
    """An unserved agent with Mistral built-in tools: only the Conversations API
    (with ``model=``) runs those, so the step takes its conversation path.
    The message carries the marker ``step_runners.needs_conversations`` looks for."""


def profile(agent_id: str, version: Optional[int] = None) -> Optional[dict]:
    """The agent's definition, cached briefly; None when it cannot be read.

    ``version``: that numbered version instead of the live one. A numbered
    version never changes, but it is cached for the same short time anyway.
    An agent that is not served on Mistral (``agents_runtime.serving``) is
    read from its stored definition; a served one by its Mistral id.
    """
    from app.agents_runtime import serving

    target = serving.target(agent_id)
    if target is None:
        local = serving.profile(agent_id)
        if local is None:
            logger.warning("Agent %s is not served and has no stored definition", agent_id)
        return local
    if target != agent_id:
        return profile(target, version)
    now = time.monotonic()
    key = agent_id if version is None else f"{agent_id}@{version}"
    with _lock:
        hit = _profiles.get(key)
        if hit and now - hit[0] < _PROFILE_TTL:
            return hit[1]
    try:
        value = _fetch_profile(agent_id, version)
    except Exception as e:  # noqa: BLE001 — no profile means no fallback, not a failed step
        logger.warning("Agent %s: its definition could not be read (%s) — no fallback model", key, e)
        return None
    with _lock:
        _profiles[key] = (now, value)
    return value


def forget(agent_id: Optional[str] = None) -> None:
    with _lock:
        if agent_id is None:
            _profiles.clear()
            return
        for key in [k for k in _profiles if k == agent_id or k.startswith(f"{agent_id}@")]:
            _profiles.pop(key, None)


#: Built-in tools that only read or compute: an agent with these and function tools
#: can be asked the same question again. Any other tool may act on another system.
_REPEATABLE_TOOLS = {"function", "document_library", "web_search", "web_search_premium",
                     "code_interpreter", "image_generation"}


def call_timeout_ms() -> int:
    """The time limit of one agent call (``AGENT_CALL_TIMEOUT_SECONDS``, at least 20 s)."""
    return int(max(20, float(getattr(_settings(), "AGENT_CALL_TIMEOUT_SECONDS", 180) or 180)) * 1000)


def library_ids(prof: Optional[dict]) -> set[str]:
    """The document libraries the agent searches."""
    return {str(i) for t in (prof or {}).get("tools") or [] if t.get("type") == "document_library"
            for i in t.get("library_ids") or []}


def without_libraries(prof: Optional[dict], unneeded: set[str]) -> Optional[dict]:
    """The agent's definition without the libraries this call does not need.

    None when that would not make it an agent of function tools alone: it needs
    another library or built-in tool, hands off, or runs on another provider.
    """
    if not prof or prof.get("handoffs") or (prof.get("provider") or "mistral") != "mistral":
        return None
    if not library_ids(prof) or not library_ids(prof) <= set(unneeded):
        return None
    tools = [t for t in prof["tools"] if t.get("type") != "document_library"]
    if not all(t.get("type") == "function" for t in tools):
        return None
    return {**prof, "tools": tools, "portable": True}


def repeatable(prof: Optional[dict]) -> bool:
    """Whether asking the agent again cannot repeat an action on another system."""
    return prof is not None and all(t.get("type") in _REPEATABLE_TOOLS for t in prof.get("tools") or [])


_SAMPLING = ("temperature", "top_p", "max_tokens", "random_seed", "frequency_penalty",
             "presence_penalty", "stop", "response_format", "tool_choice")


def fallback_kwargs(prof: dict, model: str, messages: list, timeout_ms: int) -> dict:
    """``chat.complete`` arguments that run the agent's own definition on ``model``."""
    from app.services import agent_service

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": ([{"role": "system", "content": prof["instructions"]}] if prof.get("instructions") else [])
                    + list(messages),
        "timeout_ms": timeout_ms,
    }
    if prof.get("tools"):
        kwargs["tools"] = prof["tools"]
    if prof.get("guardrails"):
        kwargs["guardrails"] = agent_service.build_guardrails(prof["guardrails"])
    for key in _SAMPLING:
        value = (prof.get("completion_args") or {}).get(key)
        if value is not None:
            kwargs[key] = value
    return kwargs


async def _with_rate_limit_backoff(call, step_id: str, label: str):
    delay = RATE_LIMIT_BASE
    for attempt in range(RATE_LIMIT_ATTEMPTS):
        try:
            return await call()
        except Exception as e:
            if not _is_rate_limit(e) or attempt == RATE_LIMIT_ATTEMPTS - 1:
                raise
            wait = delay + random.uniform(0, delay / 2)
            logger.warning("Step '%s' rate limited on %s (attempt %d/%d) — retrying in %.1fs",
                           step_id, label, attempt + 1, RATE_LIMIT_ATTEMPTS, wait)
            await asyncio.sleep(wait)
            delay *= 2


async def with_transient_retry(call, step_id: str, label: str, again=None):
    """``call()``, waiting out rate limits, and once more after any other transient failure.

    For calls that have no other model to fall back on: a temporary agent's
    conversation. ``call`` must be safe to send again. A refusal — a guardrail
    that found something, a bad request — is raised at once. ``again``: the call
    to make the second time, when it differs (another model).
    """
    try:
        return await _with_rate_limit_backoff(call, step_id, label)
    except Exception as e:
        if not is_transient(e) or _is_rate_limit(e):
            raise
        logger.warning("'%s' — %s failed in transit (%s); trying once more", step_id, label, str(e)[:300])
        await asyncio.sleep(TRANSIENT_WAIT)
        return await _with_rate_limit_backoff(again or call, step_id, label)


def _quiet(task: "asyncio.Future") -> None:
    """A call whose answer is no longer needed: let it finish on its own, swallow its outcome."""
    task.add_done_callback(lambda t: t.cancelled() or t.exception())


async def _pinned_profile(agent_id: str, agent_version: Optional[int], step_id: str,
                          extra: dict, trace: dict) -> Optional[dict]:
    """The pinned definition to run instead of the live agent, or None to run the live agent.

    ``agents.complete`` always runs the live agent, so a pinned version runs as
    its own definition through ``chat.complete`` — possible only for an agent
    whose tools are all function tools (the same rule as the fallback model).
    """
    if agent_version is None or extra.get("conversation_id"):
        return None
    live = await asyncio.to_thread(profile, agent_id)
    if live is not None and live.get("version") == agent_version:
        return None
    pinned = await asyncio.to_thread(profile, agent_id, agent_version)
    if pinned is None:
        logger.warning("Step '%s' — agent %s version %s could not be read; running the live agent",
                       step_id, agent_id, agent_version)
        return None
    if not pinned.get("portable"):
        logger.warning("Step '%s' — agent %s is pinned to version %s, but that version uses tools "
                       "only Mistral's agent runtime runs; running the live agent",
                       step_id, agent_id, agent_version)
        return None
    trace["agent_version"] = agent_version
    return pinned


async def complete(client: Any, agent_id: str, messages: list, step_id: str, *,
                   extra: Optional[dict] = None, trace: Optional[dict] = None,
                   agent_version: Optional[int] = None, definition: Optional[dict] = None):
    """One agent completion that survives a slow or unavailable model.

    ``extra``: further arguments for ``agents.complete`` (e.g. a conversation id).
    ``trace``: filled with ``model`` (the one that answered), ``fallback`` (bool)
    and ``why`` when the agent's own model did not answer.
    ``agent_version``: hold the call to that version of the agent
    (``agent_versions``); None runs the live agent.
    ``definition``: run this definition of the agent (``without_libraries``), whether
    or not it is served.
    """
    from app.core import model_speed

    from app.agents_runtime import serving
    from app.agents_runtime.providers import is_external

    s = _settings()
    timeout_ms = call_timeout_ms()
    hedge = float(getattr(s, "AGENT_HEDGE_SECONDS", 0) or 0)
    trace = trace if trace is not None else {}
    extra = {k: v for k, v in (extra or {}).items() if k not in ("agent_id", "agent_version")}
    target = None if definition else await asyncio.to_thread(serving.target, agent_id)
    if definition:
        pinned = definition
        extra = {k: v for k, v in extra.items() if k != "conversation_id"}
    elif target is None:
        # Not served: run the stored definition on its model (chat.complete),
        # as a pinned version runs. Nothing is created on Mistral.
        pinned = await asyncio.to_thread(serving.profile, agent_id)
        if pinned is None:
            raise RuntimeError(f"Agent '{agent_id}' is not served and has no stored definition")
        if not pinned.get("portable"):
            if is_external(pinned.get("model")):
                raise RuntimeError(f"Agent '{agent_id}' has built-in tools that run only on Mistral models, "
                                   f"and its model is {pinned['model']}. Choose a Mistral model for it, or "
                                   "remove those tools")
            raise LocalAgentNeedsConversations(
                f"invalid_tools: agent '{agent_id}' is not served and its built-in connector is "
                f"not supported on the completion endpoint")
        trace["served"] = False
        extra = {k: v for k, v in extra.items() if k != "conversation_id"}
    else:
        agent_id = target
        pinned = await _pinned_profile(agent_id, agent_version, step_id, extra, trace)

    async def own() -> Any:
        if pinned is not None:
            kwargs = fallback_kwargs(pinned, pinned.get("model") or "", messages, timeout_ms)
            return await _with_rate_limit_backoff(
                lambda: mistral_async.call(client.chat.complete, **kwargs),
                step_id, f"the agent's version {agent_version}" if agent_version else "the agent's model")
        return await _with_rate_limit_backoff(
            lambda: mistral_async.call(client.agents.complete, agent_id=agent_id, messages=messages,
                                      timeout_ms=timeout_ms, **extra),
            step_id, "the agent's model")

    # The agent's definition (cached for a minute): its model, to know whether
    # that model is currently slow, and everything a fallback run needs.
    state: dict = {"prof": None, "alt": None, "model": None}
    wants_fallback = str(getattr(s, "AGENT_FALLBACK_MODEL", "") or "").strip().lower() not in ("", "none", "off")
    if wants_fallback:
        prof = pinned or await asyncio.to_thread(profile, agent_id)
        if prof:
            state["model"] = prof.get("model") or None
            if prof.get("portable") and not extra.get("conversation_id"):
                state["prof"], state["alt"] = prof, fallback_model(prof.get("model") or "")
                if prof.get("guardrails") and is_external(state["alt"]):
                    state["alt"] = None  # Mistral guardrails do not run on another provider's model

    async def prepare() -> bool:
        return bool(state["alt"])

    async def other() -> Any:
        kwargs = fallback_kwargs(state["prof"], state["alt"], messages, timeout_ms)
        started = time.monotonic()
        result = await _with_rate_limit_backoff(
            lambda: mistral_async.call(client.chat.complete, **kwargs), step_id, state["alt"])
        model_speed.record(state["alt"], time.monotonic() - started)
        return result

    def answered_by_fallback(why: str):
        trace.update(model=state["alt"], fallback=True, why=why)
        logger.warning("Step '%s' — agent %s answered by %s: %s", step_id, agent_id, state["alt"], why)

    started = time.monotonic()
    known = state["model"]
    if known and model_speed.skipped(known) and await prepare():
        # Its model has been too slow lately: the fallback answers, the agent's
        # own model is the backup.
        try:
            result = await other()
            answered_by_fallback(f"{known} has been answering too slowly")
            return result
        except Exception as e:
            if not is_transient(e):
                raise
            logger.warning("Step '%s' — fallback model failed (%s); using the agent's own model", step_id, e)
            return await own()

    primary = asyncio.ensure_future(own())
    if hedge > 0:
        await asyncio.wait({primary}, timeout=hedge)
    else:
        await asyncio.wait({primary})

    if primary.done():
        error = primary.exception()
        if error is None:
            if known:
                model_speed.record(known, time.monotonic() - started)
            trace.setdefault("fallback", False)
            return primary.result()
        if not is_transient(error):
            raise error
        # The service did not answer. Another model when there is one; else once more.
        if await prepare():
            model_speed.strike(state["prof"].get("model") or agent_id, time.monotonic() - started,
                               "an agent call failed in transit")
            result = await other()
            answered_by_fallback(f"its own model failed ({str(error)[:120]})")
            return result
        logger.warning("Step '%s' — agent call failed in transit (%s); trying once more", step_id, error)
        return await own()

    # Still no answer after the hedge delay.
    if not await prepare():
        # Nothing to race it with: wait it out, and once more if the service gave up.
        try:
            return await primary
        except Exception as e:
            if not is_transient(e):
                raise
            logger.warning("Step '%s' — agent call failed in transit (%s); trying once more", step_id, e)
            return await own()
    model = state["prof"].get("model") or ""
    logger.warning("Step '%s' — agent %s (%s) has not answered after %.0fs; also asking %s",
                   step_id, agent_id, model, hedge, state["alt"])
    second = asyncio.ensure_future(other())
    pending = {primary, second}
    failure: Optional[BaseException] = None
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.exception() is None:
                for rest in pending:
                    _quiet(rest)
                if task is second:
                    model_speed.strike(model, time.monotonic() - started,
                                       "the fallback answered an agent call first", decisive=True)
                    answered_by_fallback(f"{model} had not answered after {time.monotonic() - started:.0f}s")
                else:
                    model_speed.record(model, time.monotonic() - started)
                    trace.setdefault("fallback", False)
                return task.result()
            # A refusal (guardrail, bad request) is the answer — do not wait for the other.
            if not is_transient(task.exception()):
                for rest in pending:
                    _quiet(rest)
                raise task.exception()
            failure = task.exception() if task is primary or failure is None else failure
    raise failure  # both failed in transit

