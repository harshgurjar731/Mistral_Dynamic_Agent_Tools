"""
Execution service — one normalised view over the two places a workflow can run.

A workflow either runs on Mistral (Temporal-backed, reachable through
``client.workflows.executions.*``) or in the local DAG engine when the server is
unreachable or the workflow was never published. The UI should not have to care
which, so every function here tries Mistral first and degrades to the local
in-memory store, tagging the result with ``source``.

The shapes returned mirror the Mistral Workflow Executions API
(https://docs.mistral.ai/api/endpoint/workflows/executions) so the frontend can
be written against one contract:

  execution_id, workflow_name, status, start_time, end_time, result,
  root_execution_id, parent_execution_id, run_id, total_duration_ms

Step-level progress on Mistral comes from the workflow events API
(``ACTIVITY_TASK_STARTED / _RETRYING / _COMPLETED / _FAILED``), which is
written while the run goes; the trace ``EVENT_PROGRESS`` events only land once
their spans end — usually when the run finishes — so they add detail but
cannot drive a live view. The local engine's ``StepResult`` list is normalised
onto the same shape.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from app.config import settings
from app.dependencies import current_mistral_api_key
from app.dependencies import get_mistral_client
from app.services import http_pool
from app.services.workflow_engine import engine, execution_logs
from app.services.workflow_engine.models import WorkflowRun

logger = logging.getLogger(__name__)


# ── Status vocabulary ─────────────────────────────────────────────────────────
#
# The full set the Mistral API can report. RETRYING_AFTER_ERROR is a live state
# (the activity failed and Temporal is backing off before another attempt), so
# it is deliberately *not* terminal — the UI keeps streaming through it.

TERMINAL_STATUSES: frozenset[str] = frozenset({
    "COMPLETED", "FAILED", "CANCELLED", "CANCELED",
    "TERMINATED", "TIMED_OUT", "CONTINUED_AS_NEW",
})

ACTIVE_STATUSES: frozenset[str] = frozenset({
    "PENDING", "RUNNING", "RETRYING_AFTER_ERROR",
})


def normalise_status(raw: Any) -> str:
    """Coerce any SDK status representation to a plain uppercase string.

    The SDK has returned plain strings, enum members and ``UnrecognizedStr``
    wrappers across versions, and ``str(enum)`` yields ``"ClassName.MEMBER"``.
    Getting this wrong silently breaks terminal-state detection and leaves the
    stream polling until it times out, so it is centralised here.
    """
    if raw is None:
        return "RUNNING"
    if hasattr(raw, "value"):
        raw = raw.value
    text = str(raw).upper().strip()
    if "." in text:
        text = text.rsplit(".", 1)[-1]
    # The API spells it CANCELED; the local engine model spells it CANCELLED.
    return "CANCELLED" if text == "CANCELED" else text


def is_terminal(status: Any) -> bool:
    return normalise_status(status) in TERMINAL_STATUSES


# ── Serialisation ─────────────────────────────────────────────────────────────

def safe_serialize(obj: Any) -> Any:
    """Recursively convert a value into plain JSON-serialisable Python.

    The SDK hands back Pydantic models, datetimes and — for activity results
    that crossed the Temporal boundary — strings that are really ``repr()``ed
    dicts. All three break ``json.dumps``, so they are normalised here rather
    than at every call site.
    """
    if obj is None:
        return None

    if hasattr(obj, "model_dump"):
        try:
            return safe_serialize(obj.model_dump())
        except Exception:
            pass
    if hasattr(obj, "dict") and callable(obj.dict) and not isinstance(obj, dict):
        try:
            return safe_serialize(obj.dict())
        except Exception:
            pass

    if hasattr(obj, "isoformat"):
        return obj.isoformat()

    if isinstance(obj, dict):
        return {str(k): safe_serialize(v) for k, v in obj.items()}

    if isinstance(obj, (list, tuple)):
        return [safe_serialize(item) for item in obj]

    if isinstance(obj, (str, int, float, bool)):
        if isinstance(obj, str) and obj.strip().startswith("{"):
            try:
                return safe_serialize(json.loads(obj))
            except (json.JSONDecodeError, ValueError):
                try:
                    parsed = ast.literal_eval(obj)
                    if isinstance(parsed, (dict, list)):
                        return safe_serialize(parsed)
                except (ValueError, SyntaxError):
                    pass
        return obj

    try:
        return str(obj)
    except Exception:
        return repr(obj)


def unwrap_result(value: Any, depth: int = 3) -> Any:
    """Peel ``{"result": X}`` envelopes the runtime wraps return values in."""
    for _ in range(depth):
        if isinstance(value, dict) and list(value.keys()) == ["result"]:
            value = value["result"]
        else:
            break
    return value


def _extract_result(execution: Any) -> Any:
    """Pull the return value off an SDK execution object.

    Which attribute holds it has moved between SDK versions, so all the known
    names are tried in order of preference.
    """
    for attr in ("result", "output", "return_value", "data"):
        value = getattr(execution, attr, None)
        if value is not None and value != "" and value != {}:
            return unwrap_result(safe_serialize(value))
    return None


def _iso(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


# ── Normalised shapes ─────────────────────────────────────────────────────────

class ExecutionStep(BaseModel):
    """One unit of per-step progress, from either runtime.

    ``id`` is the trace event id server-side and the step id locally; it is what
    the UI keys the timeline on, so it must be stable across polls.
    """
    id: str
    name: str
    status: str = "RUNNING"          # RUNNING | COMPLETED | FAILED
    start_time_ms: Optional[int] = None
    end_time_ms: Optional[int] = None
    duration_ms: Optional[float] = None
    error: Optional[str] = None
    internal: bool = False
    attributes: dict = Field(default_factory=dict)
    input_preview: Optional[str] = None
    output_preview: Optional[str] = None
    parallel_group: Optional[str] = None


class ExecutionDetail(BaseModel):
    """The Mistral execution object, plus what the UI needs on top of it."""
    execution_id: str
    workflow_name: str = ""
    status: str = "RUNNING"
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    result: Any = None
    error: Optional[str] = None
    root_execution_id: Optional[str] = None
    parent_execution_id: Optional[str] = None
    run_id: Optional[str] = None
    user_id: Optional[str] = None
    deployment_name: Optional[str] = None
    total_duration_ms: Optional[float] = None
    source: str = "mistral"          # "mistral" | "local"
    steps: list[ExecutionStep] = Field(default_factory=list)
    #: The failed run this one carries on from, and the run that carries on from this one.
    resumed_from: Optional[str] = None
    resumed_as: Optional[str] = None


# ── Attribute helpers ─────────────────────────────────────────────────────────

_INPUT_KEYS = ("input", "query", "arguments", "request", "prompt", "args")
_OUTPUT_KEYS = ("output", "result", "response", "return_value", "content")

_PREVIEW_LIMIT = 4000


def _flatten_attributes(raw: Any) -> dict:
    """Trace attribute values arrive wrapped in a typed union — unwrap them.

    Each value is a ``{string_value|int_value|bool_value|…: v}`` container. The
    UI only ever wants the scalar, so single-key wrappers are collapsed.
    """
    attrs = safe_serialize(raw)
    if not isinstance(attrs, dict):
        return {}

    flat: dict = {}
    for key, value in attrs.items():
        if isinstance(value, dict) and len(value) == 1:
            inner_key, inner = next(iter(value.items()))
            if inner_key.endswith("_value") or inner_key == "value":
                value = inner
        flat[key] = value
    return flat


def _preview(attrs: dict, keys: tuple[str, ...]) -> Optional[str]:
    """First attribute matching one of ``keys``, rendered as bounded text."""
    for key in keys:
        for attr_key, value in attrs.items():
            if attr_key == key or attr_key.endswith(f".{key}"):
                if value in (None, "", {}, []):
                    continue
                text = value if isinstance(value, str) else json.dumps(value, indent=2, default=str)
                return text[:_PREVIEW_LIMIT] + ("…" if len(text) > _PREVIEW_LIMIT else "")
    return None


def _step_from_progress_event(event: Any) -> ExecutionStep:
    """Map an ``EVENT_PROGRESS`` trace event onto the normalised step shape."""
    attrs = _flatten_attributes(getattr(event, "attributes", None))
    start_ms = getattr(event, "start_time_unix_ms", None)
    end_ms = getattr(event, "end_time_unix_ms", None)

    duration_ms: Optional[float] = None
    if start_ms and end_ms:
        duration_ms = float(end_ms - start_ms)

    return ExecutionStep(
        id=str(getattr(event, "id", "") or getattr(event, "name", "")),
        name=str(getattr(event, "name", "") or "step"),
        status=normalise_status(getattr(event, "status", "RUNNING")),
        start_time_ms=start_ms,
        end_time_ms=end_ms,
        duration_ms=duration_ms,
        error=getattr(event, "error", None),
        internal=bool(getattr(event, "internal", False) or False),
        attributes=attrs,
        input_preview=_preview(attrs, _INPUT_KEYS),
        output_preview=_preview(attrs, _OUTPUT_KEYS),
        parallel_group=attrs.get("parallel_group") or attrs.get("group"),
    )


_LOCAL_STEP_STATUS = {"failed": "FAILED", "running": "RUNNING"}


def _steps_from_local_run(run: WorkflowRun) -> list[ExecutionStep]:
    """Normalise the local engine's ``StepResult`` list onto ``ExecutionStep``.

    The engine publishes a ``running`` row when a step starts and overwrites it
    on completion, so this maps the same three-state lifecycle the server-side
    progress events use.
    """
    steps: list[ExecutionStep] = []
    for index, result in enumerate(run.step_results):
        start_ms = int(result.started_at_ms) if result.started_at_ms else None
        end_ms = (
            int(result.started_at_ms + result.duration_ms)
            if result.started_at_ms and result.duration_ms
            else None
        )
        steps.append(ExecutionStep(
            id=f"{result.step_id}:{index}",
            name=result.step_id,
            status=_LOCAL_STEP_STATUS.get(result.status, "COMPLETED"),
            start_time_ms=start_ms,
            end_time_ms=end_ms,
            duration_ms=result.duration_ms,
            error=result.error,
            input_preview=result.input_preview,
            output_preview=result.output_preview,
            attributes={"reused": True} if result.reused else {},
        ))
    return steps


def _reused_steps(reused: list[dict]) -> list[ExecutionStep]:
    """The steps a resumed run on Mistral did not run: they are in the first run's
    history, not in its own."""
    return [ExecutionStep(id=f"reused:{r['step_id']}", name=r["step_id"], status="COMPLETED",
                          output_preview=r.get("output_preview"),
                          attributes={"app.step.id": r["step_id"], "reused": True}) for r in reused]


def _detail_from_local_run(run: WorkflowRun) -> ExecutionDetail:
    status = normalise_status(run.status)
    total_ms: Optional[float] = None
    if run.start_time:
        end = run.end_time or datetime.now(timezone.utc)
        total_ms = (end - run.start_time).total_seconds() * 1000

    error: Optional[str] = None
    if isinstance(run.result, dict) and run.result.get("error"):
        error = str(run.result["error"])

    return ExecutionDetail(
        execution_id=run.execution_id,
        workflow_name=run.workflow_name,
        status=status,
        start_time=_iso(run.start_time),
        end_time=_iso(run.end_time),
        result=safe_serialize(run.result) if status in TERMINAL_STATUSES else None,
        error=error,
        root_execution_id=run.execution_id,
        total_duration_ms=total_ms,
        source="local",
        steps=_steps_from_local_run(run),
    )


# ── Raw HTTP fallback ─────────────────────────────────────────────────────────
#
# A few documented endpoints (trace/info, logs, logs/stream) have no SDK method
# in the pinned client, so they are proxied directly. Everything else goes
# through the SDK, which handles auth, retries and response parsing.

def _headers() -> dict:
    return {"Authorization": f"Bearer {current_mistral_api_key()}"}


async def _raw_get(path: str, params: dict | None = None, timeout: float = 20.0) -> Any:
    # The pooled per-loop client (app.services.http_pool): status polls run
    # several times a second while a run is watched, so keep-alive matters.
    resp = await http_pool.mistral_async().get(path, headers=_headers(), params=params,
                                               timeout=timeout)
    resp.raise_for_status()
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        return {"raw": resp.text}


# ── Reads ─────────────────────────────────────────────────────────────────────

async def _mistral_execution(execution_id: str) -> Optional[ExecutionDetail]:
    """Fetch the execution object from Mistral, or None when it is not there."""
    client = get_mistral_client()
    execution = await client.workflows.executions.get_workflow_execution_async(
        execution_id=execution_id
    )

    status = normalise_status(getattr(execution, "status", None))
    return ExecutionDetail(
        execution_id=getattr(execution, "execution_id", None) or execution_id,
        workflow_name=(
            getattr(execution, "workflow_name", None)
            or getattr(execution, "workflow_identifier", None)
            or ""
        ),
        status=status,
        start_time=_iso(getattr(execution, "start_time", None)),
        end_time=_iso(getattr(execution, "end_time", None)),
        result=_extract_result(execution),
        root_execution_id=getattr(execution, "root_execution_id", None) or execution_id,
        parent_execution_id=getattr(execution, "parent_execution_id", None),
        run_id=getattr(execution, "run_id", None),
        user_id=getattr(execution, "user_id", None),
        deployment_name=getattr(execution, "deployment_name", None),
        total_duration_ms=getattr(execution, "total_duration_ms", None),
        source="mistral",
    )


async def fetch_progress_steps(
    execution_id: str,
    include_internal: bool = False,
) -> list[ExecutionStep]:
    """Per-step progress from the execution's trace events.

    Only ``EVENT_PROGRESS`` events carry a step lifecycle; plain ``EVENT``
    entries are point-in-time markers and would render as zero-length steps.
    Failures are swallowed — tracing is observability, and losing it must not
    take the status stream down with it.
    """
    try:
        client = get_mistral_client()
        response = await client.workflows.executions.get_workflow_execution_trace_events_async(
            execution_id=execution_id,
            merge_same_id_events=True,
            include_internal_events=include_internal,
        )
    except Exception as e:
        logger.debug("Trace events unavailable for %s: %s", execution_id, e)
        return []

    steps: list[ExecutionStep] = []
    for event in getattr(response, "events", None) or []:
        if normalise_status(getattr(event, "type", "")) != "EVENT_PROGRESS":
            continue
        try:
            steps.append(_step_from_progress_event(event))
        except Exception as e:
            logger.debug("Skipping malformed progress event: %s", e)

    steps.sort(key=lambda s: (s.start_time_ms or 0, s.name))
    return steps


# ── Live step progress from the workflow's events ─────────────────────────────
#
# Trace progress events are built from OpenTelemetry spans, and a span reaches
# Mistral only when it ends — in practice the whole trace lands when the run
# finishes, so a timeline built from it stays empty while the run is going.
# The workflow events API (GET /v1/workflows/events/list) is written as the run
# happens: ACTIVITY_TASK_STARTED / _RETRYING / _COMPLETED / _FAILED for every
# activity, with its input, result and failure message. Those drive the live
# timeline; the trace, once it arrives, only adds detail.

_EVENT_PAGES = 20
_EVENT_PAGE_SIZE = 100

_ACTIVITY_STATUS = {
    "ACTIVITY_TASK_STARTED": "RUNNING",
    "ACTIVITY_TASK_RETRYING": "RETRYING_AFTER_ERROR",
    "ACTIVITY_TASK_COMPLETED": "COMPLETED",
    "ACTIVITY_TASK_FAILED": "FAILED",
}


def _event_ms(raw: Any) -> Optional[int]:
    """Event timestamps are documented as Unix nanoseconds; accept ms and s too."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value > 1e17:
        return int(value / 1e6)
    if value > 1e14:
        return int(value / 1e3)
    if value > 1e11:
        return int(value)
    if value > 1e8:
        return int(value * 1000)
    return None


def _payload_preview(payload: Any) -> Optional[str]:
    """``{"value": X}`` payloads (input / result), as preview text."""
    if isinstance(payload, dict) and "value" in payload:
        payload = payload["value"]
    payload = safe_serialize(payload)
    if payload in (None, "", {}, []):
        return None
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=2, default=str)
    return text[:_PREVIEW_LIMIT] + ("…" if len(text) > _PREVIEW_LIMIT else "")


_MOJIBAKE = re.compile("[ÂÃâ][\u0080-¿Œ-™]")


def repair_text(text: Optional[str]) -> Optional[str]:
    """Undo UTF-8 text that was decoded as Latin-1/cp1252 on the way through.

    A failure message crosses the worker, Temporal and Mistral before it comes
    back, and a non-ASCII character such as an em dash can arrive as
    ``Ã¢Â€Â”`` — encoded once or twice too often. Each round re-reads the
    characters as the bytes they came from; it stops as soon as that is not
    valid UTF-8, so text that was never garbled is left as it is.
    """
    if not text:
        return text
    for _ in range(3):
        if not _MOJIBAKE.search(text):
            break
        raw = bytearray()
        for ch in text:
            if ord(ch) < 256:
                raw.append(ord(ch))
            else:
                try:
                    raw += ch.encode("cp1252")
                except UnicodeEncodeError:
                    return text
        try:
            fixed = raw.decode("utf-8")
        except UnicodeDecodeError:
            break
        if fixed == text:
            break
        text = fixed
    return text


def _innermost_message(failure: Any) -> Optional[str]:
    """The most specific message of a Temporal failure.

    A workflow that failed because an activity did reports "Activity task
    failed" and nests the activity's own error under ``cause`` — that is the
    one worth showing.
    """
    message: Optional[str] = None
    for _ in range(10):
        if not isinstance(failure, dict):
            break
        message = str(failure.get("message") or "") or message
        failure = failure.get("cause")
    return repair_text(message)


def _failure_message(attrs: dict) -> Optional[str]:
    failure = attrs.get("failure")
    if isinstance(failure, dict):
        return _innermost_message(failure)
    return repair_text(str(failure)) if failure else None


# What Temporal says when the real error is somewhere further down.
_GENERIC_FAILURES = ("activity task failed", "child workflow execution failed",
                     "workflow execution failed")


def is_generic_failure(message: Optional[str]) -> bool:
    return (message or "").strip().rstrip(".").lower() in _GENERIC_FAILURES


def step_id_for_activity(activity_name: str, workflow_name: str) -> Optional[str]:
    """The workflow step an activity runs — inverse of the compiler's ``_fn_name``."""
    prefix = re.sub(r"\W", "_", f"run_{workflow_name}_")
    if workflow_name and activity_name.startswith(prefix):
        return activity_name[len(prefix):] or None
    return None


async def fetch_workflow_events(execution_id: str) -> list[dict]:
    """Every event of the execution so far, oldest first. Best effort: [] on failure."""
    events: list[dict] = []
    cursor: Optional[str] = None
    try:
        for _ in range(_EVENT_PAGES):
            params: dict = {"workflow_exec_id": execution_id, "limit": _EVENT_PAGE_SIZE}
            if cursor:
                params["cursor"] = cursor
            page = await _raw_get("/v1/workflows/events/list", params, timeout=10.0) or {}
            events.extend(e for e in (page.get("events") or []) if isinstance(e, dict))
            cursor = page.get("next_cursor")
            if not cursor:
                break
    except Exception as e:
        logger.debug("Workflow events unavailable for %s: %s", execution_id, e)
    events.sort(key=lambda e: _event_ms(e.get("event_timestamp")) or 0)
    return events


#: The run was cancelled. Workflows SDK v4 emits WORKFLOW_EXECUTION_CANCELED;
#: Temporal histories spell it the same way.
_CANCEL_EVENTS = ("WORKFLOW_EXECUTION_CANCELED", "WORKFLOW_EXECUTION_CANCELLED")


def _cancel_running(steps, at: Optional[float]) -> None:
    """Steps still running when the run was cancelled end with it, as CANCELLED."""
    for step in steps:
        if step.status in ("RUNNING", "RETRYING_AFTER_ERROR"):
            step.status = "CANCELLED"
            step.end_time_ms = at or step.end_time_ms
            step.error = step.error or "Cancelled with the run."
            if step.start_time_ms and step.end_time_ms:
                step.duration_ms = float(max(0, step.end_time_ms - step.start_time_ms))


def steps_from_workflow_events(events: list[dict], workflow_name: str = "") -> tuple[list[ExecutionStep], Optional[str]]:
    """Fold activity events into one step per activity task.

    Returns the steps, in start order, and the workflow's own failure message
    when a ``WORKFLOW_EXECUTION_FAILED`` event carries one.
    """
    steps: dict[str, ExecutionStep] = {}
    workflow_failure: Optional[str] = None

    for event in events:
        kind = str(event.get("event_type") or "").upper().removeprefix("EVENT_TYPE_")
        attrs = event.get("attributes") if isinstance(event.get("attributes"), dict) else {}
        at = _event_ms(event.get("event_timestamp"))

        if kind == "WORKFLOW_EXECUTION_FAILED":
            workflow_failure = _failure_message(attrs) or workflow_failure
            continue
        if kind in _CANCEL_EVENTS:
            _cancel_running(steps.values(), at)
            continue
        status = _ACTIVITY_STATUS.get(kind)
        if status is None:
            continue

        activity = str(attrs.get("activity_name") or "activity")
        key = str(attrs.get("task_id") or event.get("event_id") or activity)
        step = steps.get(key)
        if step is None:
            step_id = step_id_for_activity(activity, workflow_name or str(event.get("workflow_name") or ""))
            step = ExecutionStep(
                id=key,
                name=activity,
                status="RUNNING",
                start_time_ms=at,
                attributes={"activity_name": activity, "task_id": key, "source": "workflow_events",
                            **({"app.step.id": step_id} if step_id else {})},
            )
            steps[key] = step

        if kind == "ACTIVITY_TASK_STARTED":
            # A retry starts again: it is running, the last attempt's error stays visible.
            step.status = "RUNNING"
            step.start_time_ms = step.start_time_ms or at
            step.input_preview = _payload_preview(attrs.get("input")) or step.input_preview
        elif kind == "ACTIVITY_TASK_RETRYING":
            step.status = status
            step.error = _failure_message(attrs) or step.error
            step.attributes["attempt"] = attrs.get("attempt")
        elif kind == "ACTIVITY_TASK_COMPLETED":
            step.status = status
            step.error = None
            step.end_time_ms = at
            step.output_preview = _payload_preview(attrs.get("result")) or step.output_preview
        else:  # ACTIVITY_TASK_FAILED — final, after all retries
            step.status = status
            step.end_time_ms = at
            step.error = _failure_message(attrs) or step.error or "The activity failed."
            step.attributes["attempt"] = attrs.get("attempt")

        if step.start_time_ms and step.end_time_ms:
            step.duration_ms = float(max(0, step.end_time_ms - step.start_time_ms))

    ordered = sorted(steps.values(), key=lambda s: (s.start_time_ms or 0, s.name))
    return ordered, workflow_failure


# ── Step progress from the run's history ──────────────────────────────────────
#
# The events API and the trace can both come back without a single activity for
# a run (seen on a run that failed at its fourth step: the events held only the
# workflow's own failure, the trace nothing). Temporal's history always has
# every activity — scheduled, started (with the attempt and the previous
# attempt's failure), completed or failed — so it is the last source of steps.

def _history_ms(raw: Any) -> Optional[int]:
    """``2026-11-25T10:39:05.052196082Z`` (nanosecond ISO) or a number, as epoch ms."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.strip().isdigit()):
        return _event_ms(raw)
    text = str(raw).strip().replace("Z", "+00:00")
    m = re.match(r"^(.*T\d\d:\d\d:\d\d)(\.\d+)?(.*)$", text)
    if m:  # Python takes at most six fractional digits
        text = m.group(1) + (m.group(2) or "")[:7] + m.group(3)
    try:
        return int(datetime.fromisoformat(text).timestamp() * 1000)
    except ValueError:
        return None


def _history_attributes(event: dict) -> dict:
    for key, value in event.items():
        if key.lower().endswith("attributes") and isinstance(value, dict):
            return value
    return {}


def _payloads_value(raw: Any) -> Any:
    """``{"payloads": [X]}`` (decoded history payloads) as ``X``."""
    if isinstance(raw, dict) and isinstance(raw.get("payloads"), list):
        items = raw["payloads"]
        return items[0] if len(items) == 1 else items
    return raw


def steps_from_history(history: Any, workflow_name: str = "") -> tuple[list[ExecutionStep], Optional[str]]:
    """One step per scheduled activity in a Temporal history, and the workflow's failure."""
    events = history.get("events") if isinstance(history, dict) else history
    steps: dict[str, ExecutionStep] = {}
    workflow_failure: Optional[str] = None

    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict):
            continue
        kind = str(event.get("eventType") or event.get("event_type") or "").upper()
        kind = kind.removeprefix("EVENT_TYPE_")
        attrs = _history_attributes(event)
        at = _history_ms(event.get("eventTime") or event.get("event_time"))
        event_id = str(event.get("eventId") or event.get("event_id") or "")

        if kind == "WORKFLOW_EXECUTION_FAILED":
            workflow_failure = _failure_message(attrs) or workflow_failure
            continue
        if kind == "WORKFLOW_EXECUTION_TIMED_OUT":
            workflow_failure = workflow_failure or "The run timed out."
            continue
        if kind in _CANCEL_EVENTS:
            _cancel_running(steps.values(), at)
            continue
        if kind == "ACTIVITY_TASK_SCHEDULED":
            activity = str((attrs.get("activityType") or attrs.get("activity_type") or {}).get("name")
                           or "activity")
            step_id = step_id_for_activity(activity, workflow_name)
            steps[event_id] = ExecutionStep(
                id=f"history:{event_id}",
                name=activity,
                status="RUNNING",
                start_time_ms=at,
                input_preview=_payload_preview(_payloads_value(attrs.get("input"))),
                attributes={"activity_name": activity, "source": "history",
                            **({"app.step.id": step_id} if step_id else {})},
            )
            continue

        step = steps.get(str(attrs.get("scheduledEventId") or attrs.get("scheduled_event_id") or ""))
        if step is None:
            continue
        if kind == "ACTIVITY_TASK_STARTED":
            step.start_time_ms = at or step.start_time_ms
            attempt = attrs.get("attempt")
            if attempt:
                step.attributes["attempt"] = attempt
            last = attrs.get("lastFailure") or attrs.get("last_failure")
            if last:  # a retry: the previous attempt's error stays visible
                step.error = _innermost_message(last)
        elif kind == "ACTIVITY_TASK_COMPLETED":
            step.status = "COMPLETED"
            step.error = None
            step.end_time_ms = at
            step.output_preview = _payload_preview(_payloads_value(attrs.get("result")))
        elif kind in ("ACTIVITY_TASK_FAILED", "ACTIVITY_TASK_TIMED_OUT", "ACTIVITY_TASK_CANCELED"):
            step.status = "FAILED"
            step.end_time_ms = at
            fallback = {"ACTIVITY_TASK_TIMED_OUT": "The activity timed out.",
                        "ACTIVITY_TASK_CANCELED": "The activity was cancelled."}.get(kind)
            step.error = _failure_message(attrs) or step.error or fallback or "The activity failed."
        else:
            continue
        if step.start_time_ms and step.end_time_ms:
            step.duration_ms = float(max(0, step.end_time_ms - step.start_time_ms))

    ordered = sorted(steps.values(), key=lambda s: (s.start_time_ms or 0, s.name))
    return ordered, workflow_failure


async def _history_steps(execution_id: str, workflow_name: str) -> tuple[list[ExecutionStep], Optional[str]]:
    """Steps from the history. Best effort: nothing on failure."""
    try:
        return steps_from_history(await fetch_history(execution_id), workflow_name)
    except Exception as e:
        logger.debug("History unavailable for %s: %s", execution_id, e)
        return [], None


def _merge_trace_detail(live: list[ExecutionStep], trace: list[ExecutionStep]) -> list[ExecutionStep]:
    """Live steps, with what the trace knows filled in where it matches.

    The events are authoritative for state; the trace (once it lands) can add
    previews, errors and attributes. Trace steps that match no activity are
    left out, so one step never shows twice.
    """
    if not live:
        return trace
    unused = list(trace)
    for step in live:
        step_id = step.attributes.get("app.step.id")
        match = next((t for t in unused if t.name == step.name
                      or (step_id and t.attributes.get("app.step.id") == step_id)), None)
        if match is None:
            continue
        unused.remove(match)
        step.input_preview = step.input_preview or match.input_preview
        step.output_preview = step.output_preview or match.output_preview
        step.error = step.error or match.error
        step.attributes = {**match.attributes, **step.attributes}
        step.parallel_group = step.parallel_group or match.parallel_group
    return live


async def fetch_execution(
    execution_id: str,
    with_steps: bool = True,
) -> Optional[ExecutionDetail]:
    """Full execution detail from whichever runtime owns it.

    Mistral is tried first because server-side executions are the common case
    and the local store only ever holds DAG-engine runs.
    """
    from app.services.workflow_engine import resume

    detail: Optional[ExecutionDetail] = None
    try:
        detail = await _mistral_execution(execution_id)
    except Exception as e:
        logger.debug("Execution %s not on Mistral (%s) — trying local store.", execution_id, e)

    if detail is None:
        run = engine.get_execution(execution_id)
        if run is None:
            return None
        detail = _detail_from_local_run(run)
        detail.resumed_from = run.resumed_from
        if detail.status in resume.RESUMABLE_STATUSES:
            detail.resumed_as = (await asyncio.to_thread(resume.links, execution_id)).get("resumed_as")
        return detail

    linked = await asyncio.to_thread(resume.links, execution_id)
    detail.resumed_from, detail.resumed_as = linked.get("resumed_from"), linked.get("resumed_as")
    if with_steps:
        events, trace = await asyncio.gather(
            fetch_workflow_events(execution_id), fetch_progress_steps(execution_id))
        live, workflow_failure = steps_from_workflow_events(events, detail.workflow_name)
        detail.steps = _merge_trace_detail(live, trace)
        if not detail.steps:
            # Neither source knows a single step: read them off the history.
            detail.steps, history_failure = await _history_steps(execution_id, detail.workflow_name)
            if history_failure and (not workflow_failure or is_generic_failure(workflow_failure)):
                workflow_failure = history_failure
        detail.steps = _reused_steps(linked.get("reused") or []) + detail.steps
        if detail.status in ("FAILED", "TIMED_OUT") and not detail.error and workflow_failure:
            detail.error = workflow_failure

    # A server-side execution that finished without a return value still needs
    # *something* to render. The workflow's own query handler is the last place
    # the value can be, so it is worth one extra call — but only once, at the
    # end, not on every poll.
    if detail.result in (None, "", {}) and detail.status == "COMPLETED":
        detail.result = await _query_last_result(execution_id)

    if detail.status in ("FAILED", "TIMED_OUT") and (not detail.error or is_generic_failure(detail.error)):
        # "Activity task failed" says nothing; the failed step's own error does.
        failed = [s for s in detail.steps if s.status == "FAILED" and s.error]
        if failed:
            detail.error = failed[-1].error
    if detail.error:
        detail.error = repair_text(detail.error)
    for step in detail.steps:
        if step.error:
            step.error = repair_text(step.error)

    return detail


async def _query_last_result(execution_id: str) -> Any:
    """Ask the workflow for its last result via the query API. Best effort."""
    client = get_mistral_client()
    for query_name in ("get_last_result", "get_result"):
        try:
            response = await client.workflows.executions.query_workflow_execution_async(
                execution_id=execution_id, name=query_name,
            )
        except Exception:
            continue
        value = getattr(response, "result", None) or getattr(response, "data", None)
        if value not in (None, "", {}):
            return unwrap_result(safe_serialize(value))
    return None


async def fetch_history(execution_id: str, decode_payloads: bool = True) -> Any:
    """Raw Temporal event history — the ground truth for a reset target."""
    client = get_mistral_client()
    response = await client.workflows.executions.get_workflow_execution_history_async(
        execution_id=execution_id, decode_payloads=decode_payloads,
    )
    return safe_serialize(response)


async def fetch_trace_summary(execution_id: str) -> Any:
    """Hierarchical span tree — parent/child activity spans with durations."""
    client = get_mistral_client()
    response = await client.workflows.executions.get_workflow_execution_trace_summary_async(
        execution_id=execution_id
    )
    return safe_serialize(response)


async def fetch_trace_events(
    execution_id: str,
    merge_same_id_events: bool = True,
    include_internal_events: bool = False,
) -> Any:
    client = get_mistral_client()
    response = await client.workflows.executions.get_workflow_execution_trace_events_async(
        execution_id=execution_id,
        merge_same_id_events=merge_same_id_events,
        include_internal_events=include_internal_events,
    )
    return safe_serialize(response)


async def fetch_trace_otel(execution_id: str) -> Any:
    client = get_mistral_client()
    response = await client.workflows.executions.get_workflow_execution_trace_otel_async(
        execution_id=execution_id
    )
    return safe_serialize(response)


async def fetch_trace_info(execution_id: str) -> Any:
    """Whether trace data exists for this execution (no SDK method — proxied)."""
    return await _raw_get(f"/v1/workflows/executions/{execution_id}/trace/info")


async def fetch_logs(execution_id: str, limit: int = 500, since: int = 0) -> dict:
    """Execution logs, from the local capture buffer and the platform.

    Locally-run workflows have no platform logs at all — the engine's own
    narration is the only record of what happened, and it is what the console
    tails. The platform endpoint is still consulted for server-side runs, but
    its absence is normal rather than an error.
    """
    local = execution_logs.get(execution_id, since=since, limit=limit)

    remote: list = []
    try:
        payload = await _raw_get(
            f"/v1/workflows/executions/{execution_id}/logs", params={"limit": limit}
        )
        if isinstance(payload, dict):
            remote = payload.get("logs") or payload.get("data") or []
        elif isinstance(payload, list):
            remote = payload
    except Exception as e:
        logger.debug("Platform logs unavailable for %s: %s", execution_id, e)

    return {
        "execution_id": execution_id,
        "logs": local,
        "platform_logs": remote,
        "next_seq": execution_logs.next_seq(execution_id),
        "source": "local" if local else ("mistral" if remote else "none"),
    }


async def list_runs(
    workflow_identifier: Optional[str] = None,
    status: Optional[str] = None,
    search: Optional[str] = None,
    user_id: Optional[str] = None,
    page_size: int = 50,
    next_page_token: Optional[str] = None,
) -> dict:
    """List executions across workflows, merged with local DAG-engine runs.

    Local runs are appended (never interleaved by token) because they have no
    cursor to page through — they are an in-memory tail that only exists while
    the process lives.
    """
    items: list[dict] = []
    token: Optional[str] = None
    remote_ok = False

    try:
        client = get_mistral_client()
        kwargs: dict[str, Any] = {"page_size": page_size}
        if workflow_identifier:
            kwargs["workflow_identifier"] = workflow_identifier
        if status:
            kwargs["status"] = normalise_status(status)
        if search:
            kwargs["search"] = search
        if user_id:
            kwargs["user_id"] = user_id
        if next_page_token:
            kwargs["next_page_token"] = next_page_token

        response = await client.workflows.runs.list_runs_async(**kwargs)
        payload = safe_serialize(response) or {}
        # The SDK wraps paginated responses in a `{result, next}` envelope — the
        # execution list is one level down. Unwrapping it is what makes the
        # difference between a populated dashboard and an empty one.
        if isinstance(payload.get("result"), dict):
            payload = payload["result"]
        raw_items = (
            payload.get("runs")
            or payload.get("executions")
            or payload.get("data")
            or payload.get("items")
            or []
        )
        token = payload.get("next_page_token")
        remote_ok = True

        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            items.append({
                "execution_id": raw.get("execution_id") or raw.get("id") or raw.get("run_id"),
                "workflow_name": raw.get("workflow_name") or raw.get("workflow_identifier") or "",
                "status": normalise_status(raw.get("status")),
                "start_time": raw.get("start_time"),
                "end_time": raw.get("end_time"),
                "total_duration_ms": raw.get("total_duration_ms"),
                "run_id": raw.get("run_id"),
                "root_execution_id": raw.get("root_execution_id"),
                "parent_execution_id": raw.get("parent_execution_id"),
                "user_id": raw.get("user_id"),
                "source": "mistral",
            })
    except Exception as e:
        logger.info("Could not list runs from Mistral (%s) — local runs only.", e)

    # Only page 1 gets the local tail appended; on later pages it would repeat.
    if not next_page_token:
        seen = {item["execution_id"] for item in items}
        local_runs = (
            engine.list_executions_for_workflow(workflow_identifier)
            if workflow_identifier else engine.list_executions()
        )
        for run in local_runs:
            if run.execution_id in seen:
                continue
            detail = _detail_from_local_run(run)
            if status and detail.status != normalise_status(status):
                continue
            if search and search.lower() not in f"{run.workflow_name} {run.execution_id}".lower():
                continue
            items.append({
                "execution_id": detail.execution_id,
                "workflow_name": detail.workflow_name,
                "status": detail.status,
                "start_time": detail.start_time,
                "end_time": detail.end_time,
                "total_duration_ms": detail.total_duration_ms,
                "run_id": None,
                "root_execution_id": detail.root_execution_id,
                "parent_execution_id": None,
                "user_id": None,
                "source": "local",
            })

    items.sort(key=lambda i: i.get("start_time") or "", reverse=True)
    return {
        "executions": items,
        "next_page_token": token,
        "count": len(items),
        "remote_available": remote_ok,
    }


def _metric_value(raw: Any) -> Any:
    """Unwrap the ``{"value": …}`` container each metric is returned in."""
    if isinstance(raw, dict) and "value" in raw:
        return raw["value"]
    return raw


async def workflow_metrics(
    workflow_name: str,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
) -> dict:
    """Aggregate metrics for a workflow: counts, latency series, retry rate.

    The API wraps every metric in a typed container; they are unwrapped to bare
    scalars here so the UI can render a number without knowing the envelope.
    """
    client = get_mistral_client()
    kwargs: dict[str, Any] = {"workflow_name": workflow_name}
    if start_time:
        kwargs["start_time"] = start_time
    if end_time:
        kwargs["end_time"] = end_time

    response = safe_serialize(
        await client.workflows.metrics.get_workflow_metrics_async(**kwargs)
    ) or {}

    return {
        "execution_count": _metric_value(response.get("execution_count")),
        "success_count": _metric_value(response.get("success_count")),
        "error_count": _metric_value(response.get("error_count")),
        "average_latency_ms": _metric_value(response.get("average_latency_ms")),
        "latency_over_time": _metric_value(response.get("latency_over_time")),
        "retry_rate": _metric_value(response.get("retry_rate")),
        "available": True,
    }


# ── Control operations ────────────────────────────────────────────────────────

async def send_signal(execution_id: str, name: str, payload: dict | None = None) -> dict:
    """Deliver a signal to a running execution.

    The API takes ``name`` / ``input``. Sending ``signal_name`` / ``payload``
    instead — as this service used to — is accepted at the HTTP layer but the
    signal never reaches the workflow handler, which is why in-flight user
    messages silently vanished.
    """
    try:
        client = get_mistral_client()
        response = await client.workflows.executions.signal_workflow_execution_async(
            execution_id=execution_id, name=name, input=payload or {},
        )
        return {"delivered": True, "execution_id": execution_id, "signal": name,
                "response": safe_serialize(response)}
    except Exception as e:
        logger.warning("Signal '%s' to %s failed: %s", name, execution_id, e)
        return {"delivered": False, "execution_id": execution_id, "signal": name,
                "detail": str(e)}


async def send_query(execution_id: str, name: str, payload: dict | None = None) -> dict:
    """Read state out of a running execution via one of its query handlers."""
    client = get_mistral_client()
    response = await client.workflows.executions.query_workflow_execution_async(
        execution_id=execution_id, name=name, input=payload or {},
    )
    value = getattr(response, "result", None)
    if value is None:
        value = getattr(response, "data", None)
    return {"execution_id": execution_id, "query": name,
            "result": unwrap_result(safe_serialize(value))}


async def send_update(execution_id: str, name: str, payload: dict | None = None) -> dict:
    """Send an update — a signal that returns a value once handled."""
    client = get_mistral_client()
    response = await client.workflows.executions.update_workflow_execution_async(
        execution_id=execution_id, name=name, input=payload or {},
    )
    value = getattr(response, "result", None)
    if value is None:
        value = getattr(response, "data", None)
    return {"execution_id": execution_id, "update": name,
            "result": unwrap_result(safe_serialize(value))}


async def _stop(execution_id: str, terminate_it: bool) -> dict:
    action = "terminate" if terminate_it else "cancel"

    run = engine.get_execution(execution_id)
    if run:
        accepted = engine.request_stop(execution_id, terminate=terminate_it)
        return {
            "execution_id": execution_id, "action": action, "source": "local",
            "accepted": accepted,
            # A run that already settled cannot be stopped; saying so beats a
            # silent no-op that leaves the UI showing a pending action.
            "detail": None if accepted else f"Execution already {normalise_status(run.status).lower()}.",
        }

    client = get_mistral_client()
    if terminate_it:
        await client.workflows.executions.terminate_workflow_execution_async(execution_id=execution_id)
    else:
        await client.workflows.executions.cancel_workflow_execution_async(execution_id=execution_id)
    return {"execution_id": execution_id, "action": action, "source": "mistral", "accepted": True}


async def cancel(execution_id: str) -> dict:
    """Graceful cancel — the workflow gets to run its cleanup handlers."""
    return await _stop(execution_id, terminate_it=False)


async def terminate(execution_id: str) -> dict:
    """Hard stop — no cleanup, the execution is killed where it stands."""
    return await _stop(execution_id, terminate_it=True)


async def reset(
    execution_id: str,
    event_id: int,
    reason: Optional[str] = None,
    exclude_signals: bool = False,
    exclude_updates: bool = False,
) -> dict:
    """Rewind the execution to a prior history event and replay from there."""
    client = get_mistral_client()
    response = await client.workflows.executions.reset_workflow_async(
        execution_id=execution_id,
        event_id=event_id,
        reason=reason,
        exclude_signals=exclude_signals,
        exclude_updates=exclude_updates,
    )
    return {"execution_id": execution_id, "action": "reset", "event_id": event_id,
            "response": safe_serialize(response)}


async def batch_cancel(execution_ids: list[str]) -> dict:
    local = [i for i in execution_ids if engine.get_execution(i)]
    remote = [i for i in execution_ids if i not in local]

    for execution_id in local:
        engine.request_stop(execution_id, terminate=False)

    response: Any = None
    if remote:
        client = get_mistral_client()
        response = await client.workflows.executions.batch_cancel_workflow_executions_async(
            execution_ids=remote
        )
    return {"action": "cancel", "local": local, "remote": remote,
            "response": safe_serialize(response)}


async def batch_terminate(execution_ids: list[str]) -> dict:
    local = [i for i in execution_ids if engine.get_execution(i)]
    remote = [i for i in execution_ids if i not in local]

    for execution_id in local:
        engine.request_stop(execution_id, terminate=True)

    response: Any = None
    if remote:
        client = get_mistral_client()
        response = await client.workflows.executions.batch_terminate_workflow_executions_async(
            execution_ids=remote
        )
    return {"action": "terminate", "local": local, "remote": remote,
            "response": safe_serialize(response)}


# ── Live stream ───────────────────────────────────────────────────────────────
#
# Two independent sources feed the UI:
#
#   1. Status + step progress, polled. There is no push channel for these — the
#      execution object and its trace events are pull-only.
#   2. Custom workflow events, pushed. A workflow can publish to its own stream;
#      those arrive over the SDK's SSE channel and are forwarded verbatim.
#
# They run concurrently onto one queue so a chatty workflow stream cannot delay
# a status transition, and a stalled status poll cannot swallow stream events.

_POLL_FAST_SECONDS = 1.0
_POLL_SLOW_SECONDS = 3.0
_FAST_POLL_WINDOW = 30          # polls before backing off
_MAX_STREAM_SECONDS = 3600.0
# Logs are tailed faster than status: they are the only thing that moves during
# a long agent call, and reading them is a cheap in-memory slice.
_LOG_POLL_SECONDS = 0.5


async def _pump_workflow_stream(execution_id: str, queue: asyncio.Queue,
                                nudge: Optional[asyncio.Event] = None) -> None:
    """Forward the workflow's own published events onto the queue.

    Reconnects on drop using ``last_event_id`` so a transient disconnect does
    not lose events. Gives up quietly if the workflow publishes no stream at
    all — most do not, and that is not an error. Every event also sets
    ``nudge``: something happened, so the status pump reads the run now
    instead of at its next poll.
    """
    last_event_id: Optional[str] = None
    failures = 0

    while failures < 3:
        try:
            client = get_mistral_client()
            stream = await client.workflows.executions.stream_async(
                execution_id=execution_id,
                event_source="HYBRID",       # replay from DB, then follow live
                last_event_id=last_event_id,
            )
            async with stream as events:
                async for event in events:
                    if getattr(event, "id", None):
                        last_event_id = event.id
                    payload = safe_serialize(getattr(event, "data", None))
                    name = getattr(event, "event", None)
                    # The channel emits empty frames as keepalives. Forwarding
                    # them would put blank rows in the event log.
                    if payload is None and not name:
                        continue
                    if nudge is not None:
                        nudge.set()
                    await queue.put(("workflow_event", {
                        "id": getattr(event, "id", None),
                        "event": name,
                        "data": payload,
                    }))
            return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            failures += 1
            logger.debug("Workflow event stream for %s dropped (%d): %s",
                         execution_id, failures, e)
            await asyncio.sleep(1.5 * failures)


async def _pump_logs(execution_id: str, queue: asyncio.Queue) -> None:
    """Tail the execution's captured log lines onto the queue.

    Polls by sequence number rather than waiting on an event, because records
    are written from the worker threads the step runners offload to and asyncio
    primitives are not safe to signal from there.
    """
    cursor = 0
    while True:
        try:
            new_records = execution_logs.get(execution_id, since=cursor)
            if new_records:
                cursor = new_records[-1]["seq"] + 1
                await queue.put(("log", {
                    "execution_id": execution_id,
                    "lines": new_records,
                    "next_seq": cursor,
                }))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("Log pump for %s hiccuped: %s", execution_id, e)
        await asyncio.sleep(_LOG_POLL_SECONDS)


#: The least time between two status reads, however often the stream nudges.
_NUDGE_MIN_SECONDS = 0.25


async def _pump_status(execution_id: str, queue: asyncio.Queue,
                       nudge: Optional[asyncio.Event] = None) -> None:
    """Poll execution status + step progress until the execution is terminal.

    Waits ``_POLL_FAST_SECONDS``/``_POLL_SLOW_SECONDS`` between reads, or less
    when ``nudge`` is set by a stream event (never under ``_NUDGE_MIN_SECONDS``).
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _MAX_STREAM_SECONDS
    polls = 0
    misses = 0
    last_signature: Optional[str] = None

    while loop.time() < deadline:
        detail = await fetch_execution(execution_id)

        if detail is None:
            # A freshly started execution can 404 briefly while the server
            # registers it, so a few misses are tolerated before giving up.
            misses += 1
            if misses > 10:
                await queue.put(("error", {
                    "execution_id": execution_id,
                    "detail": "Execution not found on Mistral or in the local engine.",
                }))
                await queue.put(("done", {"execution_id": execution_id, "status": "FAILED"}))
                return
        else:
            misses = 0
            payload = detail.model_dump()
            # Only push when something actually changed — an idle workflow
            # would otherwise emit an identical frame every second and make
            # the client re-render for nothing. Elapsed time is excluded from
            # the comparison because it advances on every poll by definition;
            # the client ticks its own clock off `start_time`.
            signature = json.dumps(
                {k: v for k, v in payload.items() if k != "total_duration_ms"},
                sort_keys=True, default=str,
            )
            if signature != last_signature:
                last_signature = signature
                await queue.put(("execution_update", payload))

            if detail.status in TERMINAL_STATUSES:
                await queue.put(("done", {
                    "execution_id": execution_id,
                    "status": detail.status,
                    "total_duration_ms": detail.total_duration_ms,
                }))
                return

        polls += 1
        interval = _POLL_FAST_SECONDS if polls < _FAST_POLL_WINDOW else _POLL_SLOW_SECONDS
        if nudge is None:
            await asyncio.sleep(interval)
        else:
            await asyncio.sleep(_NUDGE_MIN_SECONDS)
            if not nudge.is_set():  # nothing yet: wait out the interval, or the next event
                try:
                    await asyncio.wait_for(nudge.wait(), timeout=max(0.0, interval - _NUDGE_MIN_SECONDS))
                except asyncio.TimeoutError:
                    pass
            nudge.clear()

    await queue.put(("done", {"execution_id": execution_id, "status": "TIMED_OUT"}))


async def stream_execution(execution_id: str):
    """Yield ``(event_name, payload)`` pairs for the life of an execution.

    Terminates when the status pump reports a terminal state; the workflow
    event pump is cancelled at that point whether or not it has finished.
    """
    queue: asyncio.Queue = asyncio.Queue()

    nudge = asyncio.Event()
    status_task = asyncio.create_task(_pump_status(execution_id, queue, nudge))
    stream_task = asyncio.create_task(_pump_workflow_stream(execution_id, queue, nudge))
    log_task = asyncio.create_task(_pump_logs(execution_id, queue))
    tasks = (status_task, stream_task, log_task)

    try:
        while True:
            try:
                event_name, payload = await asyncio.wait_for(queue.get(), timeout=20.0)
            except asyncio.TimeoutError:
                # Keep intermediaries from closing an idle connection.
                yield ("ping", {"execution_id": execution_id})
                if status_task.done():
                    return
                continue

            if event_name == "done":
                # Flush the log tail before closing. The lines written in the
                # same tick as the terminal status — "workflow completed", the
                # final step's output — would otherwise be cut off.
                await asyncio.sleep(_LOG_POLL_SECONDS)
                while not queue.empty():
                    tail_name, tail_payload = queue.get_nowait()
                    if tail_name == "log":
                        yield (tail_name, tail_payload)
                yield (event_name, payload)
                return

            yield (event_name, payload)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
