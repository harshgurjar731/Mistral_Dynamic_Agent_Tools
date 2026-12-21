"""
Decision — One focused LLM call, shared by every orchestration layer.

Both orchestrators now ask many small questions instead of one large one, so
the mechanics of asking — thread offload, timeout budget, fence-tolerant JSON
parsing, and a fallback that keeps the pipeline moving — belong in one place
rather than being re-implemented per layer.

The offload-and-timeout handling here comes from the old workflow planner,
which was the only caller that already got both right.
"""

from __future__ import annotations

import asyncio

from app.services import mistral_async
import contextlib
import contextvars
import json
import logging
import random
import time
from typing import Any, Iterator, Optional

from app.core.context import PipelineContext
from app.core.layer import Layer, NextFn

logger = logging.getLogger(__name__)

# Decision calls are small and narrowly scoped — a layer asking only "which
# tools does this agent need" produces a short answer. The generous budget is
# for the tail, not the median: the DAG and instruction layers can still emit
# a few thousand tokens.
#
# Decisions run on a reasoning model (ORCHESTRATOR_REASONING_EFFORT), which
# thinks before it answers, so the budgets allow for that. They are a ceiling,
# not what a decision waits: a slow model is hedged with the fallback long
# before this (``app.core.model_speed``).
DEFAULT_TIMEOUT_MS = 120_000

# The DAG and instruction-authoring layers write substantially more than a
# facet layer does, and are given room accordingly.
LONG_TIMEOUT_MS = 240_000


class DecisionTimeout(Exception):
    """A decision call exceeded its budget. Carries a message worth showing."""


class DecisionRateLimited(Exception):
    """A decision call was rate limited and never got through."""


class DecisionAccessDenied(Exception):
    """The model API refused the account itself: a spending limit or a key it does not
    accept. Every later call would be refused too, so planning stops and says why."""


#: Metadata key set when planning stopped on ``DecisionAccessDenied``.
ACCESS_DENIED_KEY = "model_access_denied"


def access_refused(exc: Exception) -> Optional[str]:
    """Mistral's reason when ``exc`` refuses the account (401, 402), else None.

    A guardrail's 403 is about one request, not the account, and is not this.
    Seen as: a workspace's spending limit reached mid-benchmark; every layer
    after it fell back to a default and the next seven goals each "failed goal
    decomposition" in two seconds, with no word of the limit.
    """
    status = getattr(exc, "status_code", None) or getattr(exc, "raw_status_code", None)
    text = str(exc)
    low = text.lower()
    if not (status in (401, 402) or "status 401" in low or "status 402" in low
            or "billing_spend_limit" in low):
        return None
    start = text.find("{")
    try:
        message = json.loads(text[start:]).get("message") if start >= 0 else None
    except ValueError:
        message = None
    kind = "the API key was not accepted" if (status == 401 or "status 401" in low) else "billing"
    return f"Mistral refused the request ({kind}): {message or text[:300]}"


# One gate for every decision call in the process.
#
# Splitting the orchestrators into single-decision layers multiplied the number
# of completions, and the agent pipeline's facet group issues five of them
# simultaneously. Against a modest quota that is a 429 storm rather than a
# speed-up: four of five facets fail, their fallbacks fire, and the agent is
# assembled from defaults that were never actually decided.
#
def _concurrency_gate() -> asyncio.Semaphore:
    """A fair (FIFO) queue of planning calls per Mistral key.

    The limit protects a key's rate quota, so it applies per key: every
    workspace has its own key and its own quota, and one busy workspace's
    calls queue behind each other — never in front of another workspace's.
    """
    from app.config import settings
    from app.core.runtime import key_gate

    return key_gate("decision", settings.DECISION_CONCURRENCY)


def _rate_limit_retry_after(exc: Exception) -> Optional[float]:
    """Seconds to wait if ``exc`` is a rate limit, else None.

    The SDK raises a generic ``SDKError`` whose text carries the status and
    body, so the status is matched from the message rather than an attribute
    that is not part of its public surface.
    """
    status = getattr(exc, "status_code", None) or getattr(exc, "raw_status_code", None)
    text = str(exc)
    if status != 429 and "status 429" not in text.lower() and "rate limit" not in text.lower():
        return None

    # Honour a server-supplied delay when there is one.
    headers = getattr(getattr(exc, "raw_response", None), "headers", None)
    if headers:
        for key in ("retry-after", "Retry-After", "x-ratelimit-reset"):
            value = headers.get(key) if hasattr(headers, "get") else None
            if value:
                try:
                    return max(0.0, float(value))
                except (TypeError, ValueError):
                    pass
    return 0.0  # caller falls back to its own backoff schedule


#: A tally of decision calls, set by whoever wants one (the planner benchmark).
#: Tasks and threads started under it share the same dict, so a whole pipeline
#: run — its concurrent layers and builds included — is counted together.
_call_stats: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("decision_call_stats",
                                                                           default=None)


@contextlib.contextmanager
def track_calls() -> Iterator[dict]:
    """Count the decision calls made inside the block.

    Yields ``{"calls", "chars_in", "seconds", "by_phase": {phase: {"calls",
    "chars_in", "seconds"}}}``, filled in as calls complete. ``chars_in`` is the
    user prompt's length: what grows when context is pasted into prompts.
    """
    stats: dict = {"calls": 0, "chars_in": 0, "seconds": 0.0, "by_phase": {}}
    token = _call_stats.set(stats)
    try:
        yield stats
    finally:
        _call_stats.reset(token)


def _tally(phase: str, chars_in: int, seconds: float) -> None:
    stats = _call_stats.get()
    if stats is None:
        return
    row = stats["by_phase"].setdefault(phase, {"calls": 0, "chars_in": 0, "seconds": 0.0})
    for target in (stats, row):
        target["calls"] += 1
        target["chars_in"] += chars_in
        target["seconds"] = round(target["seconds"] + seconds, 1)


def fit_json(value: Any, limit: int, *, indent: int = 2) -> str:
    """``value`` as JSON of at most about ``limit`` characters — always valid JSON.

    Cutting a JSON string at a character count (``json.dumps(x)[:6000]``) hands
    the model a broken document and silently drops whatever was past the cut.
    This drops whole entries instead — the last items of the largest list or
    mapping first — and says how many were left out, so what remains still
    parses and the model knows the view is partial.
    """
    text = json.dumps(value, indent=indent, default=str)
    if len(text) <= limit:
        return text
    import copy

    work = copy.deepcopy(value)
    omitted = 0

    def _largest(node: Any) -> Optional[Any]:
        """The list or dict with the most entries, searched depth-first."""
        best, size = None, 1
        stack = [node]
        while stack:
            current = stack.pop()
            if isinstance(current, (list, dict)):
                n = len(current)
                if n > size:
                    best, size = current, n
                stack.extend(current.values() if isinstance(current, dict) else current)
        return best

    while len(text) > limit:
        target = _largest(work)
        if target is None:
            break
        if isinstance(target, list):
            target.pop()
        else:
            target.pop(next(reversed(target)))
        omitted += 1
        text = json.dumps(work, indent=indent, default=str)
    if omitted:
        note = f"{omitted} entr{'y' if omitted == 1 else 'ies'} omitted to fit"
        if isinstance(work, dict):
            work["_omitted"] = note
        elif isinstance(work, list):
            work.append({"_omitted": note})
        text = json.dumps(work, indent=indent, default=str)
    return text


def parse_json(raw: str, fallback: Any = None) -> Any:
    """Parse a JSON response, tolerating markdown fences.

    Models wrap JSON in ``` fences often enough that treating it as a parse
    error would make the pipeline flaky for a purely cosmetic reason.
    """
    text = (raw or "").strip()
    if text.startswith("```"):
        lines = [l for l in text.split("\n") if not l.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except Exception as e:
        logger.error("Decision JSON parse failed: %s — raw: %.300s", e, text)
        return fallback


async def decide(
    client: Any,
    *,
    model: Optional[str] = None,
    system: str,
    user: str,
    phase: str,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    temperature: float = 0.1,
    route: Optional[str] = None,
    tier: str = "deep",
) -> dict:
    """Run one decision completion off the event loop, with a real timeout.

    ``tier``: "deep" decisions reason before answering (the configured effort);
    "fast" ones — picking from a list, classifying — do not, and answer in a
    fraction of the time. A route carries its own effort and ignores it.

    The Mistral client is synchronous. Called inline from a coroutine it blocks
    the whole API for the duration of the request — during a long planning call
    the backend served nothing at all, which made a slow plan look like a dead
    server. Every decision goes through ``asyncio.to_thread`` for that reason.

    Calls are gated by a process-wide semaphore and retried on a rate limit. A
    429 here is not an error to report but a queue to join: the caller's only
    alternative is its fallback, which produces an agent assembled from defaults
    nobody decided.

    ``route`` names a model route (``app/llm_routes.py``) instead of a model:
    the route supplies the model, the reasoning effort, a timeout floor and a
    fallback model tried once if the primary errors for a reason other than a
    timeout or a rate limit.
    """
    from app.config import settings

    effort: Optional[str] = None
    fallback: Optional[str] = None
    if route:
        from app.llm_routes import route_for

        r = route_for(route)
        model = model or r.model
        effort = r.reasoning_effort
        timeout_ms = max(timeout_ms, r.timeout_ms)
        if r.temperature is not None:
            temperature = r.temperature
        fallback = r.fallback_model
    elif model and model == settings.MISTRAL_ORCHESTRATOR_MODEL:
        # A planning decision on the orchestrator model: reason before
        # answering (when the model can), and fall back to a second model
        # rather than to a default.
        effort = (_orchestrator_effort()
                  if tier != "fast" and reasoning_capable(model) is not False else None)
        fallback = _orchestrator_fallback(model)
    if not model:
        raise ValueError("decide() needs a model or a route")

    started = time.monotonic()
    attempts = max(1, int(settings.DECISION_MAX_RETRIES))
    base = max(0.1, float(settings.DECISION_RETRY_BASE_SECONDS))
    last_rate_limit: Optional[Exception] = None

    for attempt in range(attempts):
        # Reset per attempt: a stale server-supplied delay must not be reused
        # for a later, unrelated rate limit.
        retry_after: float = 0.0
        async with _concurrency_gate():
            if attempt == 0:
                logger.info("Decision '%s': requesting (%d chars in)", phase, len(user))
            else:
                logger.info("Decision '%s': retry %d/%d", phase, attempt, attempts - 1)

            try:
                result = await _complete(client, model, system, user, temperature,
                                         timeout_ms, effort, fallback)
            except Exception as e:
                elapsed = time.monotonic() - started
                refused = access_refused(e)
                if refused:
                    raise DecisionAccessDenied(refused) from e
                text = str(e).lower()
                if "timed out" in text or "timeout" in text:
                    raise DecisionTimeout(
                        f"The '{phase}' step timed out after {elapsed:.0f}s. The request may be "
                        f"too broad — try narrowing it."
                    ) from e

                retry_after = _rate_limit_retry_after(e)
                if retry_after is None:
                    raise
                last_rate_limit = e
                # Fall through to sleep *outside* the gate, so a backing-off
                # call does not hold a slot another decision could use.
            else:
                logger.info(
                    "Decision '%s': completed in %.1fs", phase, time.monotonic() - started
                )
                _tally(phase, len(user), time.monotonic() - started)
                from app.llm_routes import extract_text

                return extract_text(result.choices[0].message.content)

        if attempt < attempts - 1:
            # Exponential backoff with jitter. The jitter matters more than the
            # growth here: the facet layers are released together, so without it
            # they would retry in lockstep and rate-limit each other again.
            delay = retry_after or (base * (2 ** attempt))
            delay += random.uniform(0, base / 2)
            logger.warning(
                "Decision '%s': rate limited, retrying in %.1fs", phase, delay,
            )
            await asyncio.sleep(delay)

    raise DecisionRateLimited(
        f"The '{phase}' step was rate limited after {attempts} attempts."
    ) from last_rate_limit


_capability_cache: dict = {"stamp": None, "index": {}}


def reasoning_capable(model: str) -> Optional[bool]:
    """Whether Mistral's model list marks ``model`` as a reasoning model.

    None when the cached catalog does not know it — the effort is then sent
    and dropped on rejection. Read from the cached ``/v1/models`` answer
    (``app.app_settings.catalog``), reloaded only when the file changes.
    """
    try:
        from app.app_settings import catalog

        path = catalog._path()
        stamp = path.stat().st_mtime if path.exists() else None
        if stamp != _capability_cache["stamp"]:
            _capability_cache.update(stamp=stamp, index=catalog.index() if stamp else {})
        card = _capability_cache["index"].get(model)
    except Exception:  # noqa: BLE001 — unknown, not an error
        return None
    if not card:
        return None
    return bool((card.get("capabilities") or {}).get("reasoning"))


def _orchestrator_effort() -> Optional[str]:
    from app.config import settings

    value = str(getattr(settings, "ORCHESTRATOR_REASONING_EFFORT", "") or "").strip().lower()
    return None if value in ("", "omit") else value


def _orchestrator_fallback(model: Optional[str] = None) -> Optional[str]:
    """The second model for planning decisions; never the same as ``model``."""
    from app.config import settings
    from app.llm_routes import other_model

    value = str(getattr(settings, "ORCHESTRATOR_FALLBACK_MODEL", "") or "").strip()
    if value.lower() in ("", "none"):
        return None
    return other_model(model, value) if model else value


def rejects_effort(exc: Exception) -> bool:
    """The model refused the ``reasoning_effort`` value, or reasoning altogether.

    Seen verbatim: "reasoning_effort none is not supported for this model"
    (mistral-large-4) and "reasoning_effort is not enabled for this model"
    (mistral-large-2512).
    """
    text = str(exc).lower()
    return "reasoning_effort" in text and any(
        marker in text for marker in ("not supported", "not enabled", "invalid", "unsupported"))


def _is_timeout(exc: Exception) -> bool:
    text = str(exc).lower()
    return "timed out" in text or "timeout" in text


async def _complete(client: Any, model: str, system: str, user: str, temperature: float,
                    timeout_ms: int, effort: Optional[str], fallback: Optional[str]):
    """One completion, with the reasoning effort, the fallback model and the slow-model guard.

    * A model that rejects the effort value is retried without it.
    * A failure other than a rate limit is retried on the fallback model.
    * A primary that has not answered after ``DECISION_HEDGE_SECONDS`` — when the
      fallback is expected to be faster — is raced against the fallback, and the
      first good answer is used. A model that keeps losing is skipped for a while
      (``app.core.model_speed``): a plan used to wait out a 3–5 minute timeout on
      nearly every decision before the fallback answered in seconds.

    Rate limits are re-raised for ``decide`` to queue and retry.
    """
    from app.config import settings
    from app.core import model_speed

    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _kwargs(m: str, with_effort: bool) -> dict:
        kw = dict(model=m, messages=messages, response_format={"type": "json_object"},
                  timeout_ms=timeout_ms)
        if with_effort and effort:
            kw["reasoning_effort"] = effort
        else:
            kw["temperature"] = temperature
        return kw

    async def call(m: str):
        """One model, with the effort when it accepts it; records how long it took."""
        started = time.monotonic()
        try:
            result = await mistral_async.call(client.chat.complete, **_kwargs(m, True))
        except Exception as e:
            if not (effort and rejects_effort(e)):
                raise
            result = await mistral_async.call(client.chat.complete, **_kwargs(m, False))
        model_speed.record(m, time.monotonic() - started)
        return result

    has_fallback = bool(fallback) and fallback != model
    if has_fallback and model_speed.skipped(model):
        # The primary has been too slow lately: the fallback answers, and the
        # primary is the backup if the fallback fails.
        try:
            return await call(fallback)
        except Exception as e:
            if _rate_limit_retry_after(e) is not None:
                raise
            logger.warning("Decision model %s failed (%s) — trying %s", fallback, type(e).__name__, model)
            return await call(model)

    hedge = float(getattr(settings, "DECISION_HEDGE_SECONDS", 0) or 0)
    can_hedge = (has_fallback and hedge > 0
                 and model_speed.expected(fallback) < model_speed.expected(model))
    started = time.monotonic()
    primary = asyncio.ensure_future(call(model))
    if can_hedge:
        await asyncio.wait({primary}, timeout=hedge)
    else:
        await asyncio.wait({primary})

    if primary.done():
        error = primary.exception()
        if error is None:
            return primary.result()
        if _rate_limit_retry_after(error) is not None or not has_fallback:
            raise error
        timed_out = _is_timeout(error)
        if timed_out:
            model_speed.strike(model, time.monotonic() - started, "it timed out")
        logger.warning("Decision model %s %s — trying %s", model,
                       "timed out" if timed_out else f"failed ({type(error).__name__})", fallback)
        return await call(fallback)

    # Still thinking after the hedge delay: race it against the fallback.
    logger.warning("Decision model %s has not answered after %.0fs — also asking %s",
                   model, hedge, fallback)
    second = asyncio.ensure_future(call(fallback))
    pending = {primary, second}
    failure: Optional[BaseException] = None
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.exception() is None:
                if task is second:
                    model_speed.strike(model, time.monotonic() - started,
                                       "the fallback answered first", decisive=True)
                for other in pending:
                    # Its thread runs on to its own timeout; its outcome is not needed.
                    other.add_done_callback(lambda t: t.cancelled() or t.exception())
                return task.result()
            failure = task.exception() if task is primary or failure is None else failure
    raise failure  # both failed


class DecisionLayer(Layer):
    """Base for a layer whose whole job is one focused decision.

    Subclasses implement :meth:`build_prompt` and :meth:`apply`, and get the
    call, the parse, the error containment and the ``decision`` SSE event for
    free. A failed decision is never fatal on its own — :meth:`fallback` is
    applied and the pipeline continues, because losing one facet should
    degrade the agent rather than fail the request.
    """

    name = "decision"
    phase = "decision"
    timeout_ms = DEFAULT_TIMEOUT_MS
    temperature = 0.1

    #: Emitted before the call, so the UI can name the decision in flight.
    status_message: str = ""

    #: A model route (``app/llm_routes.py``) for this decision. None: the
    #: orchestrator model with its reasoning effort and fallback.
    route: Optional[str] = None

    #: "deep": reason before answering (design decisions whose mistakes spread).
    #: "fast": no reasoning — choosing from a list or classifying.
    tier: str = "deep"

    #: Which view of the run's process knowledge this decision reads (see
    #: ``app.process.context.render``). None: it reads none. When the
    #: feature is off for a run the block is empty and the prompt is unchanged.
    process_view: Optional[str] = None

    #: Which view of the run's build guidance this decision reads (see
    #: ``app.knowledge.retrieval.CATEGORY_VIEWS``). None: the same as
    #: ``process_view``. With no guidance in scope the block is empty.
    guidance_view: Optional[str] = None

    #: Which view of the run's industry knowledge this decision reads (see
    #: ``app.knowledge.industry.CATEGORY_VIEWS``). None: the same as
    #: ``process_view``. With no industry knowledge in scope the block is empty.
    industry_view: Optional[str] = None

    #: Which view of the run's requirements list this decision reads (see
    #: ``app.requirements.ledger.VIEWS``). None: it reads none. Without a
    #: requirements list for the run the block is empty and the prompt unchanged.
    requirements_view: Optional[str] = None

    #: Whether this decision is told the build prerequisites settled with the
    #: user (``app.build_prereqs.guidance``). Empty when there are none.
    uses_prerequisites: bool = False

    #: How many times a decision that fails its own checks (``postconditions``)
    #: is sent back to the model with the problems listed.
    max_repairs: int = 2

    #: A later layer may send the run back to this one (``app.core.stages``):
    #: only for decisions with no side effects outside the spec.
    rewindable: bool = False

    def postconditions(self, ctx: PipelineContext) -> list[str]:
        """Problems with the decision just applied; [] when it is sound.

        Checked deterministically after ``apply``. Each problem is shown to the
        model, which answers again; ``apply`` must therefore replace what it
        wrote rather than add to it.
        """
        return []

    async def apostconditions(self, ctx: PipelineContext) -> list[str]:
        """:meth:`postconditions` for checks that wait on I/O (a database, a
        service). Override this instead of ``postconditions`` to check without
        blocking the event loop; the default runs ``postconditions``."""
        return self.postconditions(ctx)

    def _checks(self) -> bool:
        return (type(self).postconditions is not DecisionLayer.postconditions
                or type(self).apostconditions is not DecisionLayer.apostconditions)

    def model_for(self, ctx: PipelineContext) -> str:
        from app.config import settings

        return settings.MISTRAL_ORCHESTRATOR_MODEL

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        """Return ``(system_prompt, user_prompt)`` for this decision."""
        raise NotImplementedError

    def process_block(self, ctx: PipelineContext) -> str:
        """Process knowledge appended to the user prompt; "" when there is none."""
        if not self.process_view:
            return ""
        from app.process import pipeline as process_knowledge

        return process_knowledge.block(ctx, self.process_view)

    def guidance_block(self, ctx: PipelineContext) -> str:
        """Build guidance appended to the user prompt; "" when there is none."""
        view = self.guidance_view or self.process_view
        if not view:
            return ""
        from app.knowledge import pipeline as guidance

        return guidance.block(ctx, view)

    def industry_block(self, ctx: PipelineContext) -> str:
        """Industry knowledge appended to the user prompt; "" when there is none."""
        view = self.industry_view or self.process_view
        if not view:
            return ""
        from app.knowledge import industry_pipeline

        return industry_pipeline.block(ctx, view)

    def requirements_block(self, ctx: PipelineContext) -> str:
        """The user's requirements appended to the user prompt; "" when there are none."""
        if not self.requirements_view:
            return ""
        from app.requirements import ledger

        return ledger.block(ctx, self.requirements_view)

    def apply(self, ctx: PipelineContext, data: dict) -> None:
        """Write the parsed decision onto the context."""
        raise NotImplementedError

    def fallback(self, ctx: PipelineContext) -> None:
        """Write a safe default when the decision could not be made."""
        return None

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        if self.status_message:
            ctx.emit("status", self.status_message)

        from app.core.stages import emit_sublayer, repair_block, repair_issues_for

        try:
            system, user = self.build_prompt(ctx)
            process_block = self.process_block(ctx)
            if process_block:
                user = user + process_block
            guidance_block = self.guidance_block(ctx)
            if guidance_block:
                user = user + guidance_block
            industry_block = self.industry_block(ctx)
            if industry_block:
                user = user + industry_block
            requirements_block = self.requirements_block(ctx)
            if requirements_block:
                user = user + requirements_block
            if self.uses_prerequisites:
                from app.build_prereqs import guidance as prerequisites

                user = user + prerequisites.block(ctx)
            # Sent back by a later check (a rewind): the problems to fix.
            handed_back = repair_issues_for(ctx, self.name)
            if handed_back:
                user = user + repair_block(handed_back)

            async def ask(prompt: str) -> str:
                return await decide(
                    ctx.client,
                    model=None if self.route else self.model_for(ctx),
                    route=self.route,
                    system=system,
                    user=prompt,
                    phase=self.phase,
                    timeout_ms=self.timeout_ms,
                    temperature=self.temperature,
                    tier=self.tier,
                )

            started = time.monotonic()
            emit_sublayer(ctx, self.name, "decide", "active",
                          label="Fix what the checks found" if handed_back else "Decide")
            raw = await ask(user)
            data = parse_json(raw, None)
            if not isinstance(data, dict):
                # An empty or unreadable reply (a reasoning model that spent its
                # budget thinking) is asked once more before the default is used.
                logger.warning("Decision '%s' returned no readable JSON object — asking again", self.phase)
                raw = await ask(user + "\n\nYour previous reply could not be read. Reply with exactly "
                                       "one JSON object, as specified, and nothing else.")
                data = parse_json(raw, None)
            if not isinstance(data, dict):
                raise ValueError(f"{self.phase} returned non-object JSON")
            self.apply(ctx, data)
            emit_sublayer(ctx, self.name, "decide", "completed",
                          summary=str(data.get("reasoning") or "")[:240],
                          ms=(time.monotonic() - started) * 1000)

            # Self-check: the decision's own postconditions, with the model
            # asked again — shown the problems — until they hold.
            if self._checks():
                for attempt in range(self.max_repairs + 1):
                    issues = await self.apostconditions(ctx)
                    check_id = "check" if attempt == 0 else f"check_{attempt + 1}"
                    if not issues:
                        emit_sublayer(ctx, self.name, check_id, "completed", label="Check the decision",
                                      summary="Every check passed.")
                        break
                    emit_sublayer(ctx, self.name, check_id, "failed", label="Check the decision",
                                  summary=f"{len(issues)} problem(s): " + "; ".join(issues[:3]))
                    if attempt == self.max_repairs:
                        ctx.metadata.setdefault("unresolved_postconditions", {})[self.name] = issues
                        logger.warning("Decision '%s' still fails %d check(s) after %d repair(s)",
                                       self.phase, len(issues), self.max_repairs)
                        break
                    repair_id = f"repair_{attempt + 1}"
                    started = time.monotonic()
                    emit_sublayer(ctx, self.name, repair_id, "active", label=f"Repair ({attempt + 1})")
                    fixed = parse_json(await ask(
                        user + "\n\n## YOUR PREVIOUS ANSWER\n" + raw[:12000] + repair_block(issues)), None)
                    if isinstance(fixed, dict):
                        raw = json.dumps(fixed)
                        data = fixed
                        self.apply(ctx, data)
                    emit_sublayer(ctx, self.name, repair_id, "completed",
                                  summary=str((fixed or {}).get("reasoning") or "")[:240]
                                  if isinstance(fixed, dict) else "The answer could not be read.",
                                  ms=(time.monotonic() - started) * 1000)
            if process_block:
                from app.process import pipeline as process_knowledge

                process_knowledge.record_refs(ctx, self.name, data)
            if guidance_block:
                from app.knowledge import pipeline as guidance

                guidance.record_refs(ctx, self.name, data)
            if industry_block:
                from app.knowledge import industry_pipeline

                industry_pipeline.record_refs(ctx, self.name, data)
            if requirements_block:
                from app.requirements import ledger

                ledger.record_refs(ctx, self.name, data)
            # Shown under this layer's row in the timeline. Every decision
            # prompt is required to justify itself, and this is where that
            # justification surfaces to the user.
            ctx.set_layer_summary(self.name, str(data.get("reasoning") or ""))
        except DecisionTimeout as e:
            logger.error("Decision '%s' timed out: %s", self.phase, e)
            ctx.emit("status", str(e))
            ctx.set_layer_summary(self.name, "Timed out — a default was used instead.")
            self.fallback(ctx)
        except DecisionAccessDenied as e:
            # Not a default's job: every later call would be refused the same way.
            logger.error("Decision '%s' refused: %s", self.phase, e)
            ctx.metadata[ACCESS_DENIED_KEY] = str(e)
            ctx.set_layer_summary(self.name, str(e))
            ctx.emit("fatal_error", json.dumps({"error": str(e), "reason": "model_access_denied"}))
            ctx.set_error(str(e))
            return ctx
        except DecisionRateLimited as e:
            logger.error("Decision '%s' rate limited: %s", self.phase, e)
            ctx.set_layer_summary(
                self.name,
                "Rate limited by the model API — a default was used instead.",
            )
            self.fallback(ctx)
        except Exception as e:
            logger.error("Decision '%s' failed: %s", self.phase, e, exc_info=True)
            ctx.set_layer_summary(self.name, "Could not be decided — a default was used instead.")
            self.fallback(ctx)

        return await next(ctx)


class AgentDecisionLayer(DecisionLayer):
    """A decision layer that only applies when an agent is being designed.

    Follow-ups (``conversation_id``) and user-picked agents (``agent_id``)
    already have a configured agent — there is nothing left to decide, and
    running these layers would burn a completion to answer a question whose
    answer is fixed.
    """

    def should_run(self, ctx: PipelineContext) -> bool:
        return self.enabled and not ctx.agent_id and not ctx.conversation_id
