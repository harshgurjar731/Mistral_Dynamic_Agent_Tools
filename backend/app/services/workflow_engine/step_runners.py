"""
Step Runners — execute individual workflow steps.
Each step type has its own runner function.
"""

import asyncio

from app.services import mistral_async
import json
import time
import logging
import re
import base64

from typing import Any, Optional
from app.services.workflow_engine.models import WorkflowStep, StepResult, StepType
from app.services.workflow_engine.failures import text_of
from app.services.workflow_engine.review_output import goes_on_when_rejected, step_output as review_step_output

# NOTE: every other import in this module is deliberately deferred into the
# function that needs it.
#
# The compiled workflow modules do `from ...step_runners import run_step` at
# module level, and Temporal executes that import inside its determinism
# sandbox. Anything reached from here that touches the filesystem, the clock or
# the environment at import time fails the whole worker — `app.config` builds a
# pydantic-settings object that calls `Path.expanduser()` on the dotenv path,
# which is exactly the restriction that trips.
#
# The function bodies run in *activities*, which execute outside the sandbox, so
# a local import there is both safe and free after the first call.

logger = logging.getLogger(__name__)

# ── Agent name → ID cache (lives for the process lifetime) ────────────────
#: (key fingerprint, agent name) → agent id. Keyed by the Mistral key because
#: two workspaces can each have an agent with the same name.
_agent_name_to_id_cache: dict[tuple[str, str], str] = {}


def _name_cache_key(agent_name: str) -> tuple[str, str]:
    from app.services.agent_listing import _current_fingerprint

    return (_current_fingerprint(), agent_name)


def _domain_search_spec() -> dict:
    """The grounded-knowledge tool spec, imported lazily (see the note above)."""
    from app.services.tool_registry import ALL_TOOLS, DOMAIN_SEARCH_TOOL

    return ALL_TOOLS[DOMAIN_SEARCH_TOOL]


def _is_agent_uuid(agent_id: str) -> bool:
    """Check if the agent_id looks like a real Mistral agent UUID (not a human name)."""
    if not agent_id:
        return False
    # Mistral agent IDs are typically 'ag:', 'ag_', or plain UUIDs
    if agent_id.startswith("ag:") or agent_id.startswith("ag_"):
        return True
    # UUID-like pattern (hex with dashes)
    if re.match(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', agent_id, re.IGNORECASE):
        return True
    # Pure hex (some APIs return these)
    if re.match(r'^[0-9a-f]{24,}$', agent_id, re.IGNORECASE):
        return True
    return False


def _resolve_agent_id(client: Any, agent_id: str) -> str:
    """
    Resolve an agent identifier to a real Mistral agent UUID.

    If agent_id already looks like a UUID, return it as-is.
    Otherwise, treat it as a human-readable name:
      1. Check the in-memory cache.
      2. Query the Mistral API for existing agents with that name.
      3. If not found, auto-create a lightweight agent with that name.
    """
    from app.agents_runtime import definitions as agent_definitions

    if _is_agent_uuid(agent_id) or agent_definitions.is_local(agent_id):
        return agent_id

    # Check cache
    cache_key = _name_cache_key(agent_id)
    if cache_key in _agent_name_to_id_cache:
        cached_id = _agent_name_to_id_cache[cache_key]
        logger.info("Agent '%s' resolved from cache → %s", agent_id, cached_id)
        return cached_id

    # An agent designed here and not served yet is found by its name too.
    try:
        wanted = agent_id.strip().lower()
        for row in agent_definitions.list_definitions():
            if (row.get("name") or "").strip().lower() == wanted:
                _agent_name_to_id_cache[cache_key] = row["agent_id"]
                logger.info("Agent '%s' resolved to its stored definition → %s", agent_id, row["agent_id"])
                return row["agent_id"]
    except Exception as e:  # noqa: BLE001
        logger.debug("Stored agent definitions unavailable for name resolution: %s", e)

    # Match by name over the cursor listing (the page-numbered one is deprecated)
    from app.services import agent_listing

    try:
        aid = agent_listing.find_by_name(agent_id)
        if aid:
            _agent_name_to_id_cache[cache_key] = aid
            logger.info("Agent '%s' resolved by name → %s", agent_id, aid)
            return aid
    except Exception as e:
        logger.warning("Failed to query agents for name resolution: %s", e)

    # Auto-create a new agent with this name
    logger.info("Agent '%s' not found on server — auto-creating…", agent_id)
    try:
        instructions = (
            f"You are '{agent_id}', a specialist workflow agent. "
            "Analyze the input carefully and provide a thorough, structured response. "
            "If the task involves JSON output, return valid JSON. "
            "Always provide a complete response — never return empty."
        )

        # Always-on agent rules apply to stand-in agents too — the same
        # creation gate every other path uses (see app.rules.apply).
        from app.config import settings
        from app.rules import apply as rules_apply
        from app.services.agent_service import build_guardrails

        prepared = rules_apply.prepare_agent(
            model=settings.DEFAULT_AGENT_MODEL, instructions=instructions,
            tool_keys=[], connector_ids=[], guardrails=[], mode="pipeline",
        )
        create_kwargs: dict[str, Any] = {
            "model": prepared.model,
            "name": agent_id,
            "instructions": instructions,
            "description": f"Auto-created workflow agent: {agent_id}",
            # No retrieval tools. This agent was invented from a step name, so
            # nothing is known about what it should search — and knowledge-graph
            # access is a deliberate choice, not a default. Turn it on from the
            # agent's own page once its job is clear.
            "tools": [],
        }
        guardrails = build_guardrails(prepared.guardrails) if prepared.guardrails else []
        if guardrails:
            create_kwargs["guardrails"] = guardrails

        # Designed, not served (agents_runtime.serving): it runs from its stored
        # definition until someone serves it.
        from app.agents_runtime import serving

        agent_obj = serving.create_sync(client, create_kwargs, origin="planner")
        real_id = agent_obj.id
        _agent_name_to_id_cache[cache_key] = real_id
        rules_apply.finish_agent(real_id, prepared, [], default_source="ai")

        # Classify the stand-in too. It is created by name from a workflow step,
        # so the step's own name is the only signal available — thin, but it
        # beats leaving the agent invisible to scoping entirely.
        from app.catalog import tagging
        tagging.annotate_agent(
            real_id,
            name=agent_id,
            description=f"Auto-created workflow agent: {agent_id}",
            goal=agent_id.replace("_", " "),
        )

        logger.info("Auto-created agent '%s' → %s", agent_id, real_id)
        return real_id
    except Exception as e:
        logger.error("Failed to auto-create agent '%s': %s", agent_id, e)
        raise RuntimeError(f"Cannot resolve agent '{agent_id}': not found and auto-creation failed: {e}")


def _build_multimodal_messages(query: str, variables: dict) -> list[dict[str, Any]]:
    """
    Build the messages list for an agent call.
    If variables contain image data (image_url or image_base64), construct a
    multimodal content array with text + image. Otherwise, plain text message.
    """
    image_url = variables.get("image_url")
    image_base64 = variables.get("image_base64")

    if image_base64:
        # Base64-encoded image → use data URI
        mime = variables.get("image_mime", "image/jpeg")
        content = [
            {"type": "text", "text": query},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_base64}"}},
        ]
        return [{"role": "user", "content": content}]
    elif image_url:
        content = [
            {"type": "text", "text": query},
            {"type": "image_url", "image_url": {"url": image_url}},
        ]
        return [{"role": "user", "content": content}]
    else:
        return [{"role": "user", "content": query}]


#: Run-input images and recordings an agent step reads (documents.native_attachments).
NATIVE_ATTACHMENTS_KEY = "__native_attachments__"


async def _with_native_attachments(client: Any, messages: list, variables: dict, agent_id: str,
                                   force_text=()) -> list:
    """The step's message with the images and recordings it reads, as its agent's model takes them."""
    native = (variables or {}).get(NATIVE_ATTACHMENTS_KEY) or []
    if not native or not messages:
        return messages
    from app.services import attachments
    from app.services.workflow_engine import agent_call

    profile = await asyncio.to_thread(agent_call.profile, agent_id)
    model = (profile or {}).get("model")
    content = messages[0]["content"]
    chunks = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
    chunks += [{"type": "attachment", **a} for a in native]
    first = {**messages[0], "content": await attachments.resolve_content(
        client, chunks, model, "agents", force_text)}
    return [first, *messages[1:]]


def _first_choice_message(response: Any) -> Any:
    """Pull the assistant message out of a completion response, or None.

    The message is not guaranteed to be present: a choice can come back with a
    null message when the model produced nothing (content filter, an aborted
    generation, a length stop with no content). Reading ``.message.content``
    directly is what produced ``'NoneType' object has no attribute 'content'``.

    There is a third shape. An agent carrying a **server-executed** built-in
    tool — ``document_library`` above all — returns ``messages`` (plural): the
    transcript of what the server ran on its side, with ``message`` left null.
    Every RAG agent has that tool by definition, so this is the ordinary case
    for them rather than an edge one. The last entry is usually the assistant's
    reply — but not when the server stopped mid-round to hand our own tool
    calls back; ``_pending_tool_round`` handles that case.
    """
    choices = getattr(response, "choices", None)
    if not choices and isinstance(response, dict):
        choices = response.get("choices")
    if not choices:
        return None

    choice = choices[0]
    if isinstance(choice, dict):
        found = choice.get("message") or choice.get("delta")
        transcript = choice.get("messages")
    else:
        # `delta` is the streaming-shaped equivalent; accept either.
        found = getattr(choice, "message", None) or getattr(choice, "delta", None)
        transcript = getattr(choice, "messages", None)

    if found is not None:
        return found
    return transcript[-1] if transcript else None


def _pending_tool_round(response: Any, round_num: int) -> tuple[list[dict], list] | None:
    """Split a transcript that stopped mid tool-round into ``(replay, calls_to_run)``.

    With a server-executed tool on the agent, one model turn can request a
    server call (``library_search``) and one of ours together. The server runs
    its own, appends the result and stops, so the transcript ends on a tool
    message. Reading that as the answer is what turned an empty library result
    into a step output of ``{}`` — and our call was never run at all.

    ``replay`` is the transcript rebuilt as request messages, to append as-is:
    the assistant turn with every call, then the server's results. The calls
    the server left unanswered are ours to run. Returns None when the reply is
    final, or is not a transcript at all.
    """
    choices = getattr(response, "choices", None)
    if not choices and isinstance(response, dict):
        choices = response.get("choices")
    if not choices:
        return None
    choice = choices[0]
    transcript = choice.get("messages") if isinstance(choice, dict) else getattr(choice, "messages", None)
    if not transcript:
        return None

    def field(m: Any, key: str) -> Any:
        return m.get(key) if isinstance(m, dict) else getattr(m, key, None)

    last = transcript[-1]
    if field(last, "role") != "tool" and not _message_tool_calls(last):
        return None  # ends on the agent's reply: this turn is final

    answered = {field(m, "tool_call_id") for m in transcript if field(m, "role") == "tool"}
    names: dict[str, str] = {}
    replay: list[dict] = []
    pending: list = []
    for m in transcript:
        role = field(m, "role")
        if role == "assistant":
            calls = []
            for tc in _message_tool_calls(m):
                parsed = _parse_tool_call(tc, round_num)
                if parsed is None:
                    continue
                call_id, name, raw_args, _ = parsed
                names[call_id] = name
                calls.append({"id": call_id, "type": "function", "function": {
                    "name": name,
                    "arguments": raw_args if isinstance(raw_args, str) else json.dumps(raw_args),
                }})
                if call_id not in answered:
                    pending.append(tc)
            entry: dict[str, Any] = {"role": "assistant", "content": _message_text(m)}
            if calls:
                entry["tool_calls"] = calls
            replay.append(entry)
        elif role == "tool":
            call_id = field(m, "tool_call_id")
            content = field(m, "content")
            replay.append({
                "role": "tool",
                "name": names.get(call_id, ""),
                "tool_call_id": call_id,
                "content": content if isinstance(content, str) else json.dumps(content, default=str),
            })
    return replay, pending


def _finish_reason(response: Any) -> str:
    """Best-effort finish_reason for diagnostics when a message is missing."""
    choices = getattr(response, "choices", None)
    if not choices and isinstance(response, dict):
        choices = response.get("choices")
    if not choices:
        return "no choices"
    choice = choices[0]
    reason = (
        choice.get("finish_reason") if isinstance(choice, dict)
        else getattr(choice, "finish_reason", None)
    )
    return str(reason) if reason is not None else "unknown"


def _message_text(msg: Any) -> str:
    """Normalise assistant content to plain text.

    Content is a string for ordinary replies but a list of typed chunks for
    multimodal or reference-annotated ones. Everything downstream does
    ``.strip()`` and regex over this value, so a list has to be flattened here
    rather than blowing up further along.
    """
    if msg is None:
        return ""

    content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
    if content is None:
        return ""
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        parts: list[str] = []
        for chunk in content:
            if isinstance(chunk, str):
                parts.append(chunk)
                continue
            text = chunk.get("text") if isinstance(chunk, dict) else getattr(chunk, "text", None)
            if isinstance(text, str):
                parts.append(text)
        return "".join(parts)

    return str(content)


def _message_tool_calls(msg: Any) -> list:
    """Tool calls requested by the assistant, or an empty list."""
    if msg is None:
        return []
    calls = msg.get("tool_calls") if isinstance(msg, dict) else getattr(msg, "tool_calls", None)
    return list(calls) if calls else []


def _parse_tool_call(tc: Any, round_num: int) -> tuple[str, str, str, dict] | None:
    """Unpack one tool call into ``(id, name, raw_arguments, parsed_arguments)``.

    Returns None when the call carries no usable function name, so the caller
    can keep the assistant message and the tool results consistent instead of
    dropping one side of the pair.
    """
    if isinstance(tc, dict):
        fn = tc.get("function") or {}
        call_id = tc.get("id")
        name = fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", None)
        raw_args = fn.get("arguments") if isinstance(fn, dict) else getattr(fn, "arguments", None)
    else:
        fn = getattr(tc, "function", None)
        call_id = getattr(tc, "id", None)
        name = getattr(fn, "name", None) if fn is not None else None
        raw_args = getattr(fn, "arguments", None) if fn is not None else None

    if not name:
        return None

    if not call_id:
        call_id = f"tc_{round_num}_{name}"

    if raw_args is None:
        raw_args = "{}"

    if isinstance(raw_args, str):
        try:
            arguments = json.loads(raw_args) if raw_args.strip() else {}
        except (json.JSONDecodeError, ValueError):
            logger.warning("Tool call '%s' had unparseable arguments: %.200s", name, raw_args)
            arguments = {}
    elif isinstance(raw_args, dict):
        arguments = raw_args
        raw_args = json.dumps(raw_args)
    else:
        arguments = {}
        raw_args = "{}"

    if not isinstance(arguments, dict):
        arguments = {}

    return str(call_id), str(name), raw_args, arguments


class SafeDict(dict):
    """A dictionary that returns the key placeholder when a key is missing during string formatting."""
    def __missing__(self, key):
        return "{" + key + "}"

#: Returned by _lookup when a reference cannot be resolved. Distinct from None,
#: which is a value an earlier step genuinely produced.
_MISSING = object()

_WHOLE_TEMPLATE = re.compile(r"^\s*\{\{\s*([^{}]+?)\s*\}\}\s*$")
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.S)


def _as_data(value, lenient: bool = False):
    """Turn a JSON string back into data; leave everything else untouched.

    Strict by default: only a string that *is* JSON is parsed, so a claim text
    that happens to contain braces stays a string. ``lenient`` also looks for a
    JSON object inside prose or a ```json fence — the shape agent answers take —
    and is used only when a caller needs structure, such as walking a dot path
    into an agent's output.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text[:1] in ("{", "["):
        try:
            return json.loads(text)
        except ValueError:
            pass
    if not lenient:
        return value
    fenced = _FENCED_JSON.search(text)
    if fenced:
        try:
            return json.loads(fenced.group(1))
        except ValueError:
            pass
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        try:
            return json.loads(text[start:end + 1])
        except ValueError:
            pass
    return value


_SCHEMA_ECHO_KEYS = {"type", "description", "value"}
_JSON_SCHEMA_TYPES = {"string", "number", "integer", "boolean", "object", "array", "null"}


def _unwrap(value):
    """Strip the envelopes tools wrap their data in.

    ``{"status": "success", "data": ...}`` is the standard tool envelope.
    ``{"type": "string", "description": ..., "value": ...}`` is a synthesized
    tool echoing its output *schema* around the value — validate_input_safety
    returns its pass-through text that way — so the data is the ``value``.
    Only a JSON Schema type name makes it an echo: a record such as
    ``{"value": "MJ987654A", "type": "national_id"}`` is data and stays whole.
    """
    if isinstance(value, dict) and value.get("status") == "success" and "data" in value:
        return value["data"]
    if (
        isinstance(value, dict)
        and "value" in value
        and str(value.get("type") or "").lower() in _JSON_SCHEMA_TYPES
        and set(value) <= _SCHEMA_ECHO_KEYS
    ):
        return value["value"]
    return value


def _lookup(path: str, variables: dict):
    """Resolve ``step_x_output.field.sub`` against the run's variables.

    Walks into JSON strings, agent prose containing JSON, and tool envelopes at
    every hop. The previous walker only descended through dicts, but step
    outputs are stored as JSON strings by the local engine and agent outputs
    are text on both engines — so ``step_fraud_risk_scoring_output.
    fraud_evaluation_result`` always came back empty, and the fraud condition
    evaluated as if no fraud had been found.
    """
    parts = [p for p in (path or "").strip().split(".") if p]
    if not parts or parts[0] not in variables:
        return _MISSING
    value = variables[parts[0]]
    from app.services.workflow_engine.output_contracts import MISSING, find_field

    for part in parts[1:]:
        value = _unwrap(_as_data(value, lenient=True))
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, dict) and find_field(value, part) is not MISSING:
            # The same name spelled differently, or one wrapper deeper.
            value = find_field(value, part)
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return _MISSING
    return _unwrap(_as_data(value))


def _filter_value(value, spec: str):
    """One ``| filter`` of a reference. Unknown filters leave the value as it is."""
    m = re.match(r"^\s*([a-zA-Z_]+)\s*(?:\(\s*(.*?)\s*\))?\s*$", spec or "")
    if not m:
        return value
    name, arg = m.group(1).lower(), (m.group(2) or "").strip().strip("'\"")
    try:
        if name == "abs":
            return abs(value) if isinstance(value, (int, float)) else abs(float(value))
        if name == "round":
            digits = int(arg) if arg else 0
            out = round(float(value), digits)
            return int(out) if digits == 0 else out
        if name in ("int", "integer"):
            return int(float(value))
        if name in ("float", "number"):
            return float(value)
        if name == "upper":
            return str(value).upper()
        if name == "lower":
            return str(value).lower()
        if name in ("title", "capitalize"):
            return getattr(str(value), name)()
        if name == "trim":
            return str(value).strip()
        if name in ("length", "count"):
            return len(value)
        if name in ("json", "tojson"):
            return json.dumps(value, default=str)
        if name == "default":
            return value if value not in (None, "") else arg
    except (TypeError, ValueError):
        return value
    return value


def lookup_filtered(expr: str, variables: dict):
    """``_lookup`` for ``path | filter | filter(arg)`` — the form models write in templates.

    A data-flow decision wrote ``{{step_x_output.bill.difference_gbp | abs}}``;
    the whole expression was looked up as a path, nothing matched, and the
    agent was told the figure "was not produced by an earlier step".
    """
    path, *filters = str(expr or "").split("|")
    value = _lookup(path.strip(), variables)
    if value is _MISSING:
        default = next((f for f in filters if f.strip().lower().startswith("default")), None)
        return _filter_value(None, default) if default else _MISSING
    for spec in filters:
        value = _filter_value(value, spec)
    return value


#: A Mustache section or inverted section with its body: ``{{#x}}…{{/x}}``, ``{{^x}}…{{/x}}``.
_SECTION = re.compile(r"\{\{\s*([#^])\s*([^{}]+?)\s*\}\}(.*?)\{\{\s*/\s*\2\s*\}\}", re.S)
_COMMENT = re.compile(r"\{\{\s*!.*?\}\}", re.S)


def expand_sections(text: str, variables: dict) -> str:
    """Mustache sections and comments a model wrote into a prompt, resolved.

    A section's body is kept when its variable has a value (``{{^x}}``: when it
    has none); a comment is dropped. Without this a step's prompt carried
    ``[not available: '#x' …]`` and the run counted ``#x`` as missing.
    """
    if not isinstance(text, str) or "{{" not in text:
        return text

    def repl(match):
        value = lookup_filtered(match.group(2).strip(), variables or {})
        present = not (value is _MISSING or value is None or value is False
                       or value in ("", [], {}))
        return match.group(3) if present == (match.group(1) == "#") else ""

    previous = None
    while previous != text:  # sections inside sections
        previous, text = text, _SECTION.sub(repl, text)
    return _COMMENT.sub("", text)


def substitute_double_brackets(
    text: str,
    variables: dict,
    missing: list | None = None,
    mark_missing: bool = False,
) -> str:
    """Replace {{ref}} inside a larger string. Supports dot paths.

    An unresolved reference is left as-is by default. With ``mark_missing`` it
    becomes an explicit note instead — used for agent prompts, where a literal
    ``{{step_x_output}}`` was being echoed straight into a customer letter, or
    worse, treated by the model as a gap it was free to fill with invented
    figures.
    """
    text = expand_sections(text, variables)
    if not isinstance(text, str) or not variables:
        return text

    def repl(match):
        key = match.group(1).strip()
        val = lookup_filtered(key, variables)
        if val is _MISSING or val is None:
            if missing is not None:
                missing.append(key)
            if mark_missing:
                return f"[not available: '{key}' was not produced by an earlier step]"
            return match.group(0)
        if isinstance(val, (dict, list)):
            return json.dumps(val)
        return str(val)

    return re.sub(r'\{{2,}([^{}]+)\}{2,}', repl, text)


def _coerce(value, expected: str | None):
    """Shape a resolved value to the parameter type the tool declared."""
    if not expected:
        return value
    if expected in ("object", "array"):
        data = _unwrap(_as_data(value, lenient=True))
        # A step that returns its list as one named field —
        # {"validated_invoice_items": [...]} — and a data flow that passes the
        # whole output. Hand the list through: the tool asked for a list, and
        # the wrapper key carries no information it could use.
        if (
            expected == "array"
            and isinstance(data, dict)
            and len(data) == 1
            and isinstance(_unwrap(_as_data(next(iter(data.values())))), list)
        ):
            return _unwrap(_as_data(next(iter(data.values()))))
        return data
    if expected == "string":
        # A gate or pass-through step returns its text as one named field —
        # {"validated_claim_input": "..."} — and the next step references the
        # whole output. Hand the text through: a JSON dump of the wrapper left
        # the next tool looking for its fields under a key it had never heard of.
        if isinstance(value, dict) and len(value) == 1:
            inner = _unwrap(next(iter(value.values())))
            if isinstance(inner, str):
                return inner
        if isinstance(value, (dict, list)):
            return json.dumps(value)
        return value if isinstance(value, str) else str(value)
    if expected in ("number", "integer", "boolean"):
        v = _unwrap(_as_data(value, lenient=True))
        # A single-field object carrying the scalar — {"calculated_excess": 500}
        # — is the commonest shape a tool returns for "a number".
        if isinstance(v, dict) and len(v) == 1:
            v = next(iter(v.values()))
        if expected == "boolean":
            if isinstance(v, bool):
                return v
            if isinstance(v, str) and v.strip().lower() in ("true", "false"):
                return v.strip().lower() == "true"
            if isinstance(v, (int, float)):
                return bool(v)
            return v
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return int(v) if expected == "integer" and float(v).is_integer() else v
        if isinstance(v, str):
            cleaned = v.strip().replace(",", "").lstrip("£$€")
            try:
                number = float(cleaned)
            except ValueError:
                return v
            return int(number) if expected == "integer" and number.is_integer() else number
        return v
    return value


def _resolve_value(raw, variables: dict, missing: list):
    if isinstance(raw, str):
        whole = _WHOLE_TEMPLATE.match(raw)
        if whole:
            # Exactly one reference: pass the referenced data itself, not its
            # string form. This is the fix for every tool in a chain rejecting
            # its input with "must be a dictionary".
            value = lookup_filtered(whole.group(1), variables)
            if value is _MISSING:
                missing.append(whole.group(1).strip())
                return raw
            return value
        if "{{" in raw:
            return substitute_double_brackets(raw, variables, missing=missing)
        return raw
    if isinstance(raw, dict):
        return {k: _resolve_value(v, variables, missing) for k, v in raw.items()}
    if isinstance(raw, list):
        return [_resolve_value(v, variables, missing) for v in raw]
    return raw


def _produced_fields_hint(refs: list, variables: dict) -> str:
    """What each referenced step actually returned, for the error message."""
    parts = []
    for ref in sorted(set(refs)):
        head = ref.strip().split(".")[0]
        if head not in variables:
            parts.append(f"'{head}' has not run")
            continue
        value = _unwrap(_as_data(variables[head], lenient=True))
        if isinstance(value, dict):
            parts.append(f"'{head}' has: {', '.join(map(str, value)) or 'no fields'}")
        else:
            parts.append(f"'{head}' is {type(value).__name__}, not an object: {str(value)[:200]!r}")
    return (" " + "; ".join(parts) + ".") if parts else ""


def _resolve_arguments(template: dict, variables: dict, param_types: dict) -> tuple[dict, list]:
    """Resolve a tool step's arguments. Returns ``(arguments, unresolved_refs)``."""
    missing: list = []
    resolved = {}
    for key, raw in (template or {}).items():
        resolved[key] = _coerce(_resolve_value(raw, variables, missing), param_types.get(key))
    return resolved, missing


def _without_absent(config: dict, variables: dict) -> dict:
    """The step's arguments, less the optional ones this run has no value for.

    ``optional_arguments`` names the records made on a branch the run may not have
    taken: after a duplicate customer the final step has no review decision, and is
    called without one rather than failed for a missing reference.
    """
    arguments = config.get("arguments") or {}
    optional = set(config.get("optional_arguments") or [])
    out = {}
    for key, raw in arguments.items():
        if key in optional:
            gone: list = []
            value = _resolve_value(raw, variables, gone)
            if gone or value is None:
                continue
        out[key] = raw
    return out


def _wrapped_collection(value):
    """The inner list when ``value`` is one record wrapping one list of records.

    ``[{"invoice_number": ..., "line_items": [{...}, {...}]}]`` — a whole
    document handed to a parameter that wants the document's rows. Returns
    ``(field_name, rows)`` or ``None``. Only an unambiguous shape qualifies:
    exactly one field holding a non-empty list of objects, every other field a
    scalar.
    """
    record = value
    if isinstance(record, list):
        if len(record) != 1:
            return None
        record = record[0]
    if not isinstance(record, dict):
        return None
    lists = [
        (k, v) for k, v in record.items()
        if isinstance(v, list) and v and all(isinstance(i, dict) for i in v)
    ]
    if len(lists) != 1:
        return None
    others = [v for k, v in record.items() if k != lists[0][0]]
    if any(isinstance(v, (dict, list)) for v in others):
        return None
    return lists[0]


def _unwrapped_arguments(arguments: dict, param_types: dict):
    """Arguments with wrapped collections replaced by their rows, or None."""
    changed = {}
    for key, value in arguments.items():
        if param_types.get(key) != "array":
            continue
        found = _wrapped_collection(value)
        if found:
            changed[key] = found
    if not changed:
        return None, {}
    fixed = {**arguments, **{k: rows for k, (_, rows) in changed.items()}}
    return fixed, {k: field for k, (field, _) in changed.items()}


async def _tool_parameters(tool_name: str) -> dict:
    """The tool's full input schema, from the registry.

    Refreshes once on a miss: the worker runs in its own process and may not
    have loaded dynamic tool schemas yet.
    """
    from app.db_connections import queries as database_queries
    from app.services.tool_registry import ALL_TOOLS, refresh_dynamic_tools

    spec = ALL_TOOLS.get(tool_name)
    if spec is None and database_queries.is_query_tool(tool_name):
        spec = await asyncio.to_thread(database_queries.tool_spec, tool_name)
    if spec is None:
        try:
            await refresh_dynamic_tools()
        except Exception as e:
            logger.debug("Could not refresh tool schemas for '%s': %s", tool_name, e)
        spec = ALL_TOOLS.get(tool_name)
    try:
        parameters = spec["function"]["parameters"]
        return parameters if isinstance(parameters, dict) else {}
    except Exception:
        return {}


def _param_types(parameters: dict) -> dict:
    """Each top-level parameter's declared type."""
    props = (parameters or {}).get("properties") or {}
    return {k: v.get("type") for k, v in props.items() if isinstance(v, dict)}


async def _tool_param_types(tool_name: str) -> dict:
    """The tool's declared top-level parameter types."""
    return _param_types(await _tool_parameters(tool_name))


def _envelope_error(value) -> str:
    """The message from a ``{"status": "error", ...}`` reply, or ''."""
    if isinstance(value, dict) and str(value.get("status", "")).lower() in ("error", "failed"):
        message = value.get("message") or value.get("error") or "the tool reported an error"
        kind = value.get("error_type")
        text = f"{kind}: {message}" if kind else str(message)
        detail = value.get("detail")
        if detail:
            text += f" — {str(detail)[:400]}"
        return text
    return ""

class DotDict(dict):
    """Dictionary supporting dot notation for condition evaluation."""
    def __getattr__(self, item):
        val = self.get(item)
        if isinstance(val, dict):
            return DotDict(val)
        return val


def _execute_tool_via_service(tool_name: str, arguments: dict) -> Any:
    """
    Execute a tool by calling the tool-service Docker container.
    POST {TOOL_SERVICE_URL}/execute/{tool_name} with {"arguments": arguments}
    Returns the tool result (any JSON-serializable value) or an error string.
    """
    import httpx
    from app.config import settings
    from app.dependencies import tool_service_key_headers
    url = f"{settings.TOOL_SERVICE_URL}/execute/{tool_name}"
    try:
        resp = httpx.post(url, json={"arguments": arguments}, timeout=30.0,
                          headers=tool_service_key_headers())
        if resp.status_code == 200:
            data = resp.json()
            return data.get("result", data)
        else:
            error_detail = resp.text[:500]
            logger.error("Tool '%s' execution failed (HTTP %d): %s", tool_name, resp.status_code, error_detail)
            return f"Error executing tool '{tool_name}': HTTP {resp.status_code} — {error_detail}"
    except httpx.TimeoutException:
        logger.error("Tool '%s' execution timed out", tool_name)
        return f"Error: tool '{tool_name}' execution timed out after 30s"
    except Exception as e:
        logger.error("Tool '%s' execution error: %s", tool_name, e)
        return f"Error executing tool '{tool_name}': {str(e)}"


async def _run_on_sdk_runtime(step: WorkflowStep, config: dict, agent_id: str, query: str,
                              messages: list, agent_version: Optional[int], max_tool_rounds: int,
                              schema_text: str = ""):
    """Run this agent step on the Agents SDK runtime when the agent is set to it.

    Returns the :class:`~app.agents_runtime.base.RunOutcome`, or None when the
    step runs the usual way: the runtime asked for is ``beta_api`` (the
    default), the agent needs something the SDK runtime cannot do (the reasons
    are logged), or the SDK run failed before calling any tool. A failure after
    a tool ran is raised, not retried, so a tool with side effects never runs
    twice for one step.
    """
    from app.agents_runtime import registry
    from app.agents_runtime.base import SDK, RuntimeAgent

    requested, _source, _definition = await asyncio.to_thread(registry.requested, agent_id, config)
    if requested != SDK:
        return None
    from app.services.workflow_engine import agent_call

    prof = await asyncio.to_thread(agent_call.profile, agent_id, agent_version)
    if prof is None:
        logger.warning("Step '%s' — agent %s could not be read; running it Mistral-hosted", step.id, agent_id)
        return None
    agent = RuntimeAgent.from_profile(agent_id, prof, name=str(config.get("agent_name") or agent_id))
    attachments = any(not isinstance(m.get("content"), str) for m in messages if isinstance(m, dict))
    choice = await asyncio.to_thread(registry.choose, agent, config, attachments=attachments)
    if choice.runtime != SDK:
        logger.info("Step '%s' — agent %s runs Mistral-hosted: %s", step.id, agent_id, "; ".join(choice.reasons))
        return None
    agent.provider = choice.provider

    from app.services.tool_registry import execute_tool

    tools_run = 0

    async def run_tool(name: str, arguments: dict):
        nonlocal tools_run
        tools_run += 1
        logger.info("Step '%s' — executing tool '%s' with args: %.200s", step.id, name, str(arguments)[:200])
        return await execute_tool(name, arguments)

    # A typed step (data contract): the SDK asks the model for that structure
    # and validates it (task 4.9), so the prompt drops the schema text it
    # would otherwise carry.
    output_type = None
    output_schema = config.get("output_schema") if isinstance(config.get("output_schema"), dict) else None
    if output_schema and output_schema.get("properties"):
        from app.agents_runtime.sdk import input_model

        output_type = input_model(f"{step.id}_output", output_schema)
        if schema_text:
            query = query.replace(schema_text, "")

    try:
        outcome = await registry.get(SDK).run(agent, query, step_id=step.id, execute_tool=run_tool,
                                              max_tool_rounds=max_tool_rounds, output_type=output_type)
        if outcome.output is not None and hasattr(outcome.output, "model_dump"):
            outcome.text = json.dumps(outcome.output.model_dump(by_alias=True, exclude_none=True),
                                      default=str)
        return outcome
    except Exception as e:
        if tools_run:
            raise
        logger.warning("Step '%s' — the sdk runtime failed before any tool ran (%s); running it Mistral-hosted",
                       step.id, e)
        return None


async def _agent_complete_with_backoff(client, base_kwargs: dict, messages: list, step_id: str,
                                       trace: Optional[dict] = None):
    """Call the agent so that a rate limit, a dropped connection or a slow model does not fail the run.

    Rate limits are retried with backoff (Temporal's own activity retry spacing
    is shorter than a rate-limit window); a model that does not answer is raced
    against the fallback model running the same agent definition — see
    ``agent_call``. ``trace`` receives which model answered.
    """
    from app.services.workflow_engine import agent_call

    return await agent_call.complete(client, base_kwargs["agent_id"], messages, step_id,
                                     extra=base_kwargs, trace=trace,
                                     agent_version=base_kwargs.get("agent_version"),
                                     definition=base_kwargs.get("definition"))


def input_records_block(records: Any, variables: dict, missing: Optional[list] = None) -> str:
    """The records an agent step consumes, complete, as one JSON block for its prompt.

    The step's prose template is written by a model and names the fields it
    thought of; the agent's instructions were written against whole records.
    One drafting agent was told to cite the bill id and period, was handed a
    prompt without them, and answered "Insufficient data" on every run. The
    records the data contract says a step reads (``config.input_records``) are
    therefore always appended in full, whatever the template mentions.
    """
    if not isinstance(records, dict) or not records:
        return ""
    resolved: dict = {}
    for name, ref in records.items():
        expr = str(ref or "").strip()
        whole = _WHOLE_TEMPLATE.match(expr)
        value = lookup_filtered(whole.group(1), variables) if whole else _MISSING
        if value is _MISSING or value is None:
            if missing is not None:
                missing.append(f"{name} ({expr})")
            continue
        resolved[str(name)] = value
    if not resolved:
        return ""
    return ("\n\n## Input records (complete — as produced by the earlier steps; use these "
            "values exactly)\n```json\n" + json.dumps(resolved, indent=2, default=str)[:60_000] + "\n```")



REFLECTION_SYSTEM_PROMPT = """\
You check an agent's answer before anything downstream uses it. Compare the ANSWER with the
REQUEST it answers and the CRITERIA it must meet. Do not add new content; only correct what
is wrong, unsupported or missing against the criteria.

Return JSON: {"verdict": "pass" | "revise", "issues": ["<what is wrong>"],
              "revised": "<the corrected answer, in the same format as the original; empty when pass>"}
"""


async def reflect(client: Any, step_id: str, request: str, answer: str, criteria: list[str],
                  *, max_passes: int = 1) -> tuple[str, dict]:
    """A reflective agent's self-check: verify the answer, and correct it when it fails.

    Returns the (possibly revised) answer and what the check found. Never raises:
    a check that cannot run leaves the answer as it was, and says so.
    """
    from app.config import settings
    from app.core.decision import decide, parse_json

    passes, issues, revised = 0, [], False
    for _ in range(max(1, min(3, max_passes))):
        passes += 1
        try:
            raw = await decide(
                client, model=settings.REFLECTION_MODEL, system=REFLECTION_SYSTEM_PROMPT,
                user=(f"REQUEST:\n{request[:6000]}\n\nCRITERIA:\n"
                      + ("\n".join(f"- {c}" for c in criteria) or "- Correct, complete and supported by the request")
                      + f"\n\nANSWER:\n{answer[:12000]}"),
                phase=f"reflection ({step_id})", temperature=0.0)
        except Exception as e:
            logger.warning("Step '%s' — reflection could not run: %s", step_id, e)
            return answer, {"passes": passes, "verdict": "skipped", "error": str(e)[:200]}
        data = parse_json(raw, {}) or {}
        issues.extend(str(i) for i in data.get("issues") or [])
        if data.get("verdict") != "revise" or not str(data.get("revised") or "").strip():
            return answer, {"passes": passes, "verdict": "revised" if revised else "pass", "issues": issues}
        answer, revised = str(data["revised"]), True
    return answer, {"passes": passes, "verdict": "revised", "issues": issues}



def _sampled_out(config: dict) -> bool:
    """True when a sampling review skips this run. No rate: every run is reviewed."""
    import random

    rate = config.get("sample_rate")
    return rate is not None and random.random() >= float(rate)


def open_monitoring_entry(step: WorkflowStep, output: Any) -> None:
    """Human-on-the-loop: record the result for a person to look over, without waiting."""
    from app.services.workflow_engine import execution_logs, reviews

    execution_id = execution_logs.CURRENT_EXECUTION.get()
    if not execution_id:
        return
    try:
        reviews.open_review(execution_id=execution_id, step_id=step.id, engine="monitor",
                            title=f"Monitor: {step.description or step.id}",
                            instructions="Look over this result; it has already been used.",
                            payload=output)
    except Exception as e:
        logger.debug("Monitoring entry not recorded for %s: %s", step.id, e)


def open_mistral_review(step: WorkflowStep, variables: dict) -> dict:
    """The worker side of a human review: open the review row, return what the wait needs.

    Runs as a short activity; the waiting itself happens in the workflow
    (``workflow.wait_condition``), so no activity is held open for hours.
    """
    from app.config import settings
    from app.observability import tracing
    from app.services.workflow_engine import reviews

    config = step.config or {}
    info = tracing.temporal_activity_info() or {}
    execution_id = info.get("execution_id") or "unknown"
    payload = _review_payload(config, variables)
    sla = int(config.get("sla_seconds") or settings.HUMAN_REVIEW_TIMEOUT_SECONDS)
    if _sampled_out(config):
        return {"skip": True, "sla_seconds": sla, "on_timeout": "approve"}
    review = reviews.open_review(
        execution_id=execution_id, step_id=step.id,
        workflow_name=config.get("workflow_name") or info.get("workflow_type"),
        engine="mistral", title=config.get("title") or step.description or f"Review: {step.id}",
        instructions=config.get("instructions") or "", reviewer_role=config.get("reviewer_role") or "",
        payload=payload, editable=config.get("editable") or [], sla_seconds=sla)
    return {"review_id": review["id"], "sla_seconds": sla,
            "on_timeout": config.get("on_timeout") or "fail"}


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _review_payload(config: dict, variables: dict) -> Any:
    """What the reviewer is shown: the records the plan gives the approval, else the
    output of the step it reviews, else every step's output."""
    shown = {}
    for name, ref in (config.get("input_records") or {}).items():
        whole = _WHOLE_TEMPLATE.match(str(ref or "").strip())
        value = lookup_filtered(whole.group(1), variables) if whole else _MISSING
        if value is not _MISSING and value is not None:
            shown[name] = value
    if shown:
        return shown
    review_of = config.get("review_of")
    payload = variables.get(f"step_{review_of}_output") if review_of else None
    if payload is None:
        payload = {k: v for k, v in variables.items() if k.startswith("step_") and k.endswith("_output")}
    return payload


async def run_human_review_step(step: WorkflowStep, variables: dict) -> StepResult:
    """Wait for a person to approve, correct or reject what came before.

    Local engine only: on Mistral Workflows the compiled workflow waits at
    workflow level instead (see ``mistral_workflows_compiler``).
    """
    from app.config import settings
    from app.services.workflow_engine import execution_logs, reviews

    start = time.time()
    config = step.config or {}
    execution_id = execution_logs.CURRENT_EXECUTION.get()
    if not execution_id:
        return StepResult(step_id=step.id, status="failed",
                          error="A human review needs a running execution to wait in.")
    payload = _review_payload(config, variables)
    sla = int(config.get("sla_seconds") or settings.HUMAN_REVIEW_TIMEOUT_SECONDS)
    if _sampled_out(config):
        return StepResult(step_id=step.id, status="completed", duration_ms=(time.time() - start) * 1000,
                          output=review_step_output("not_sampled", record=config.get("output_record"),
                                                    decided_at=_now_iso()),
                          output_preview="Not sampled for review")
    review = reviews.open_review(
        execution_id=execution_id, step_id=step.id, workflow_name=config.get("workflow_name"),
        engine="local", title=config.get("title") or step.description or f"Review: {step.id}",
        instructions=config.get("instructions") or "", reviewer_role=config.get("reviewer_role") or "",
        payload=payload, editable=config.get("editable") or [], sla_seconds=sla)
    settled = await reviews.wait(execution_id, step.id, review["id"], sla)
    status = settled.get("status")
    decision = {"decision": status, "comment": settled.get("comment"),
                "decided_by": settled.get("decided_by"), "review_id": review["id"]}
    duration = (time.time() - start) * 1000

    if status == "timed_out":
        on_timeout = config.get("on_timeout") or "fail"
        if on_timeout == "approve":
            status = "approved"
        else:
            if on_timeout == "escalate":
                reviews.mark_escalated(review["id"])
            target = config.get("escalate_to")
            note = f" — escalated to {target}." if on_timeout == "escalate" and target else "."
            return StepResult(step_id=step.id, status="failed", duration_ms=duration,
                              output={"review": decision},
                              error=f"No review decision within {sla}s{note}")
    if status == "rejected" and not goes_on_when_rejected(config):
        return StepResult(step_id=step.id, status="failed", duration_ms=duration, output={"review": decision},
                          error=f"Rejected by the reviewer: {settled.get('comment') or 'no reason given'}")
    output = review_step_output(
        status, record=config.get("output_record"), decided_by=settled.get("decided_by"),
        comment=settled.get("comment"), decided_at=_now_iso(), edits=settled.get("edits"),
        details={"review_id": review["id"]})
    return StepResult(step_id=step.id, status="completed", output=output, duration_ms=duration,
                      output_preview=f"{status} by {settled.get('decided_by') or 'reviewer'}")



def _entry_text(entry: Any) -> str:
    content = getattr(entry, "content", None)
    if isinstance(content, str):
        return content
    parts = []
    for chunk in content or []:
        text = getattr(chunk, "text", None) if not isinstance(chunk, dict) else chunk.get("text")
        if text:
            parts.append(text)
    return "".join(parts)


_VIOLATED = re.compile(r'"([a-z_]+)"\s*:\s*\{\s*"score"\s*:\s*[-+0-9.eE]+\s*,\s*"violated"\s*:\s*true')


def guardrail_block(exc: Exception) -> Optional[list[str]]:
    """The moderation categories that blocked an agent call; None when it was not a guardrail block."""
    text = str(exc)
    if "blocked by guardrail" not in text.lower():
        return None
    return sorted(set(_VIOLATED.findall(text)))


_BLOCKED_ON = re.compile(r"stopped this step on ((?:'[a-z_]+'(?:, )?)+)")


def blocked_categories(error: str) -> Optional[list[str]]:
    """The categories named by a step error from a guardrail block; None for any other error."""
    text = str(error or "")
    if "blocked by guardrail" not in text.lower():
        return None
    m = _BLOCKED_ON.search(text)
    named = re.findall(r"'([a-z_]+)'", m.group(1)) if m else []
    return sorted(set(named) | set(_VIOLATED.findall(text)))


def guardrail_scores(text: str) -> dict[str, float]:
    """Each violated category's score, from a guardrail 403's body; empty when unreadable.

    The body lists every category with its score; without the score a block on
    a harmless example run cannot be told from a real finding.
    """
    start = text.find("{")
    try:
        body = json.loads(text[start:]) if start >= 0 else {}
    except ValueError:
        return {}
    out: dict[str, float] = {}
    for entry in body.get("guardrails") or [] if isinstance(body, dict) else []:
        for config in (entry or {}).values() if isinstance(entry, dict) else []:
            for name, value in ((config or {}).get("categories") or {}).items():
                if isinstance(value, dict) and value.get("violated") and isinstance(value.get("score"), (int, float)):
                    out[name] = round(float(value["score"]), 3)
    return out


def guardrail_message(agent_id: Any, categories: list[str], exc: Exception) -> str:
    scores = guardrail_scores(str(exc))
    named = ", ".join(f"'{c}'" + (f" (scored {scores[c]})" if c in scores else "")
                      for c in categories) or "a moderation category"
    return (f"Blocked by guardrail policy: agent {agent_id}'s own moderation guardrail stopped this "
            f"step on {named}. If the step's input legitimately contains that kind of content "
            f"(e.g. customer details for 'pii'), exempt the category on the agent — set its threshold "
            f"to 1 under Agents → the agent → Guardrails. [{str(exc)[:300]}]")


#: Agents the agents completion endpoint refused because of a built-in connector;
#: they run through the Conversations API from then on (this process).
CONVERSATION_ONLY_AGENTS: set[str] = set()


def needs_conversations(exc: Exception) -> bool:
    """Mistral refused the agent's tools on the completion endpoint, e.g.
    ``400 invalid_tools: CodeInterpreterTool connector is not supported``."""
    text = str(exc).lower()
    return "connector is not supported" in text or (
        "invalid_tools" in text and ("connector" in text or "not supported" in text))


def _without_input_libraries(agent_id: str, version: Optional[int], variables: dict) -> Optional[dict]:
    """The agent's definition without the document-input libraries this run has no use for.

    None when it has none of those, or needs Mistral's agent runtime regardless.
    """
    from app.services.workflow_engine import agent_call
    from app.workflow_inputs import documents as input_documents

    prof = agent_call.profile(agent_id, version)
    attached = agent_call.library_ids(prof)
    if not attached:
        return None
    return agent_call.without_libraries(prof, input_documents.unneeded_libraries(attached, variables))


def _can_search_documents(step: WorkflowStep, variables: dict) -> bool:
    """Whether this agent can still get at a document whose text is missing here:
    it has the document's library, or is handed the file itself."""
    from app.services.workflow_engine import agent_call
    from app.workflow_inputs import documents as input_documents

    if variables.get(NATIVE_ATTACHMENTS_KEY):
        return True
    attached = agent_call.library_ids(agent_call.profile(str(step.config.get("agent_id") or "")))
    state = variables.get(input_documents.DOCUMENT_STATE_KEY) or {}
    return any(s["unread"] and attached & set(s["library_ids"]) for s in state.values())


async def run_with_handoffs(client: Any, agent_id: str, query: str, step_id: str,
                            max_rounds: int) -> tuple[str, int, bool, list[str]]:
    """Run an agent that delegates to sub-agents, through the Conversations API.

    Mistral executes handoffs server-side; function tools are still ours, so
    their calls come back here, run through the tool router, and are appended.
    Returns ``(answer, last_round, hit_limit, agents_seen)``.

    Each call has the agent time limit of Settings. The opening call is made once
    more when the service did not answer — on the fallback model when the agent
    runs from its stored definition — unless the agent holds a connector that may
    already have acted on another system.
    """
    from app.agents_runtime import serving
    from app.agents_runtime.providers import is_external
    from app.services import local_conversations
    from app.services.tool_registry import execute_tool
    from app.services.workflow_engine import agent_call

    # An agent that is not served runs as a local conversation (stateless
    # Mistral calls with its stored definition); the step's transcript is not
    # kept afterwards.
    client = local_conversations.wrap(client)
    prof = await asyncio.to_thread(agent_call.profile, agent_id)

    async def start(**other):
        return await mistral_async.call(
            client.beta.conversations.start, agent_id=agent_id, inputs=query,
            handoff_execution="server", timeout_ms=agent_call.call_timeout_ms(), **other)

    if agent_call.repeatable(prof):
        local = await asyncio.to_thread(serving.runs_locally, agent_id)
        other_model = agent_call.fallback_model(prof.get("model") or "") if local else None
        if is_external(other_model):
            other_model = None  # Mistral's built-in tools run only on its own models
        response = await agent_call.with_transient_retry(
            start, step_id, "the agent's conversation",
            again=(lambda: start(model=other_model)) if other_model else None)
    else:
        response = await start()
    try:
        return await _handoff_rounds(client, response, step_id, max_rounds, execute_tool)
    finally:
        conversation_id = getattr(response, "conversation_id", None)
        if local_conversations.is_local(conversation_id):
            await asyncio.to_thread(local_conversations.delete, conversation_id)


async def _handoff_rounds(client: Any, response: Any, step_id: str, max_rounds: int,
                          execute_tool) -> tuple[str, int, bool, list[str]]:
    from app.services.workflow_engine import agent_call

    answer, seen = "", []
    for round_num in range(max(1, max_rounds)):
        calls = []
        for entry in getattr(response, "outputs", None) or []:
            kind = getattr(entry, "type", "")
            if kind == "message.output":
                answer = _entry_text(entry) or answer
                if getattr(entry, "agent_id", None):
                    seen.append(entry.agent_id)
            elif kind == "function.call":
                calls.append(entry)
            elif kind == "agent.handoff":
                seen.append(getattr(entry, "next_agent_id", "") or "")
        if not calls:
            return answer, round_num, False, [s for s in dict.fromkeys(seen) if s]
        results = []
        for call in calls:
            raw = getattr(call, "arguments", "") or "{}"
            try:
                arguments = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except Exception:
                arguments = {}
            logger.info("Step '%s' — handoff run calls tool '%s'", step_id, call.name)
            result = await execute_tool(call.name, arguments)
            results.append({"type": "function.result", "tool_call_id": call.tool_call_id,
                            "result": result if isinstance(result, str) else json.dumps(result, default=str)})
        response = await mistral_async.call(
            client.beta.conversations.append, conversation_id=response.conversation_id,
            inputs=results, handoff_execution="server", timeout_ms=agent_call.call_timeout_ms())
    return answer, max(0, max_rounds - 1), True, [s for s in dict.fromkeys(seen) if s]


async def run_agent_step(step: WorkflowStep, variables: dict) -> StepResult:
    """
    Execute an agent step.
    
    Priority:
      1. If step.config has an agent_id → call that agent directly via
         the Mistral conversations API (fast, no new agent created).
      2. Inline model or instructions, no agent → orchestrate(), which creates
         a dynamic agent (slow).
      3. Neither → the step fails: there is no agent to run.
    """
    start = time.time()
    # The local engine refuses such a run before its first step; a published
    # workflow runs its steps one by one on the worker, so it is checked here too.
    from app.services.workflow_engine.validation import lacks_agent, missing_agent_message

    if lacks_agent(step):
        message = missing_agent_message([step.id])
        logger.error("Agent step '%s' not run: %s", step.id, message)
        return StepResult(step_id=step.id, status="failed", error=message, duration_ms=0.0)

    # Set inside the agent branch below; reset in the finally so a leaked scope
    # can never make the *next* step search the wrong industry.
    agent_token = None
    # Same reasoning for the agent's rules: a later step must never inherit
    # this agent's rules in the tool gate.
    rules_token = None

    try:
        from app.dependencies import get_mistral_client

        client = get_mistral_client()
        config = step.config

        # Resolve query template with variables
        query_template = config.get("query_template", config.get("query", ""))
        _missing_refs: list = []
        query = substitute_double_brackets(
            query_template, variables, missing=_missing_refs, mark_missing=True
        )
        if _missing_refs:
            logger.warning(
                "Step '%s' prompt references data no earlier step produced: %s",
                step.id, sorted(set(_missing_refs)),
            )
        # The records the data contract says this step reads, in full.
        _missing_records: list = []
        query += input_records_block(config.get("input_records"), variables, _missing_records)
        _expected_absent = set(config.get("optional_arguments") or [])
        _missing_records = [m for m in _missing_records if m.partition(" ")[0] not in _expected_absent]
        if _missing_records:
            logger.warning("Step '%s' — input record(s) not produced by an earlier step: %s",
                           step.id, ", ".join(_missing_records))
        # Later steps read named fields from this agent's answer; say which —
        # as the full schema when the step has a typed output (data contract).
        output_schema = config.get("output_schema") if isinstance(config.get("output_schema"), dict) else None
        output_fields = [f for f in (config.get("output_fields") or []) if isinstance(f, str)]
        schema_text = ""
        if output_schema:
            from app.services.workflow_engine.structured_output import schema_instruction, top_fields

            schema_text = schema_instruction(output_schema)
            query += schema_text
            output_fields = list(dict.fromkeys([*top_fields(output_schema), *output_fields]))
        elif output_fields:
            from app.services.workflow_engine.output_contracts import contract_instruction

            query += contract_instruction(output_fields)
        # Rules a checking activity downstream holds this answer to.
        requirements = [r for r in (config.get("output_requirements") or []) if isinstance(r, str)]
        if requirements:
            from app.services.workflow_engine.output_contracts import requirements_instruction

            query += requirements_instruction(requirements)

        agent_id = config.get("agent_id")

        if agent_id:
            # ── Resolve agent name → real UUID if needed ──
            # Offloaded: this does synchronous HTTP (agent lookup, and possibly
            # an agent create). Called inline it would block the event loop, and
            # with it every other request the API is serving.
            resolved_id = await asyncio.to_thread(_resolve_agent_id, client, agent_id)
            logger.info("Step '%s' — calling agent %s (resolved: %s) with query (%.300s)", step.id, agent_id, resolved_id, query)

            # Build messages — supports multimodal (text + image) if image data in variables
            messages: list[dict[str, Any]] = _build_multimodal_messages(query, variables)
            # Images and recordings from the run's inputs, as this agent's model takes them.
            plain_messages = messages
            messages = await _with_native_attachments(client, messages, variables, resolved_id)

            # Use conversation_id from config or create a new conversation
            conv_id = config.get("conversation_id")
            base_kwargs: dict[str, Any] = {"agent_id": resolved_id}
            if conv_id:
                base_kwargs["conversation_id"] = conv_id
            # The agent version this step was published against, when runs are
            # held to it (agent_versions; off by default).
            from app.services.workflow_engine.agent_versions import wanted_version

            pinned_version = wanted_version(config)
            if pinned_version is not None:
                base_kwargs["agent_version"] = pinned_version

            result_text = ""
            content = ""

            # Tells the document-graph tool whose libraries to search. Scoped
            # to the tool loop and reset immediately after, so a later step can
            # never inherit this agent's libraries.
            from app.services import tool_registry

            agent_token = tool_registry.CURRENT_AGENT.set(resolved_id)

            # Rules: the step agent's own agent rules (the tool router enforces
            # them on every call it makes), plus the workflow's step rules.
            from app.rules import engine as rules_engine, runtime as rules_runtime, store as rules_store

            wf_rules_ctx = rules_runtime.current_workflow()
            wf_rules = wf_rules_ctx.rules if wf_rules_ctx else []
            agent_rules = await asyncio.to_thread(rules_store.rules_for_agent, resolved_id)
            agent_rules_ctx, rules_token = rules_runtime.activate(agent_rules, "agent", resolved_id)
            # The step's archetype sets its budget (a task agent needs few
            # rounds); the workflow's and the agent's rules still cap it.
            archetype = config.get("archetype") or {}
            MAX_TOOL_ROUNDS = rules_engine.tool_round_limit(
                agent_rules, rules_engine.agent_step_tool_limit(
                    wf_rules, int(archetype.get("max_tool_rounds") or 10))
            )
            hit_tool_limit = False
            #: Which model answered (the agent's own, or the fallback — agent_call).
            call_trace: dict = {}
            handoff_agents: list[str] = []
            # A multi-agent step (Mistral routes sub-tasks to its sub-agents), or
            # an agent whose built-in connectors only the Conversations API runs.
            # The library of a document this prompt already carries in full is no
            # such connector: the agent runs without it.
            light = None if archetype.get("handoffs") else await asyncio.to_thread(
                _without_input_libraries, resolved_id, pinned_version, variables)
            if light is not None:
                base_kwargs["definition"] = light
                logger.info("Step '%s' — its prompt holds the documents in full; agent %s runs "
                            "without their library", step.id, resolved_id)
            conversational = bool(archetype.get("handoffs")) or (
                light is None and resolved_id in CONVERSATION_ONLY_AGENTS)
            if conversational:
                result_text, round_num, hit_tool_limit, handoff_agents = await run_with_handoffs(
                    client, resolved_id, query, step.id, MAX_TOOL_ROUNDS)
                content = result_text

            # An agent set to the Agents SDK runtime runs there when it can
            # (agents_runtime.registry); every other agent takes the loop below.
            sdk_outcome = None if conversational else await _run_on_sdk_runtime(
                step, config, resolved_id, query, messages, pinned_version, MAX_TOOL_ROUNDS,
                schema_text)
            if sdk_outcome is not None:
                result_text = content = sdk_outcome.text
                round_num = sdk_outcome.tool_rounds
                hit_tool_limit = sdk_outcome.hit_tool_limit
                call_trace.update(sdk_outcome.trace)

            for round_num in range(0 if conversational or sdk_outcome is not None else MAX_TOOL_ROUNDS):
                # The Mistral client here is the synchronous one, and a single
                # completion can take tens of seconds. Running it on the event
                # loop froze the whole API for the duration of every step —
                # which is why execution status appeared to stop updating mid-run.
                try:
                    response = await _agent_complete_with_backoff(
                        client, base_kwargs, messages, step.id, call_trace
                    )
                except Exception as e:
                    from app.services import attachments as _att

                    refused = _att.refused_kinds(e) if round_num == 0 else set()
                    if refused and variables.get(NATIVE_ATTACHMENTS_KEY):
                        # The agent's model does not take that kind of input:
                        # hand it over as text (transcript / text read from it).
                        _att.remember_refusal(resolved_id, refused)
                        messages = await _with_native_attachments(
                            client, plain_messages, variables, resolved_id, refused)
                        response = await _agent_complete_with_backoff(
                            client, base_kwargs, messages, step.id, call_trace)
                    elif round_num != 0 or not needs_conversations(e):
                        raise
                    # The agent carries a built-in connector (code interpreter,
                    # image generation…) that the agents completion endpoint
                    # refuses. The Conversations API runs it server-side and
                    # still hands our function tools back to us.
                    CONVERSATION_ONLY_AGENTS.add(resolved_id)
                    logger.info("Step '%s' — agent %s uses a conversation-only connector; "
                                "running it through the Conversations API", step.id, resolved_id)
                    result_text, round_num, hit_tool_limit, handoff_agents = await run_with_handoffs(
                        client, resolved_id, query, step.id, MAX_TOOL_ROUNDS)
                    content = result_text
                    break

                msg = _first_choice_message(response)
                if msg is None:
                    # A choice with no message is a real API outcome (content
                    # filter, empty generation). Stop the loop and fall through
                    # to the non-empty-output guarantee rather than crashing:
                    # one silent agent should not fail the whole workflow.
                    logger.warning(
                        "Step '%s' round %d — no assistant message returned (finish_reason=%s)",
                        step.id, round_num, _finish_reason(response),
                    )
                    break

                # A server-run tool (document_library) returns a transcript. If it
                # stopped mid-round, its last entry is the server's tool result,
                # not the agent's answer, and our own calls are still waiting.
                pending_round = _pending_tool_round(response, round_num)
                if pending_round is not None:
                    replay, tool_calls = pending_round
                    content = ""
                    if not tool_calls:
                        messages.extend(replay)
                        continue
                else:
                    replay = None
                    content = _message_text(msg)
                    tool_calls = _message_tool_calls(msg)

                if not tool_calls:
                    # No tool calls → agent produced final text answer
                    result_text = content
                    logger.info(
                        "Step '%s' round %d — final answer, content_len=%d",
                        step.id, round_num, len(result_text),
                    )
                    break

                # Agent wants to call tools → execute them via tool-service
                logger.info(
                    "Step '%s' round %d — agent requested %d tool call(s)",
                    step.id, round_num, len(tool_calls),
                )

                # Parse every call up front. A call we cannot read must not be
                # skipped silently: the assistant message and the tool results
                # have to stay in lockstep, or the next round replays the same
                # request and the loop spins until MAX_TOOL_ROUNDS.
                parsed_calls = [_parse_tool_call(tc, round_num) for tc in tool_calls]
                parsed_calls = [c for c in parsed_calls if c is not None]

                if not parsed_calls:
                    logger.warning(
                        "Step '%s' round %d — %d tool call(s) requested but none could be parsed; "
                        "using the text answer instead",
                        step.id, round_num, len(tool_calls),
                    )
                    result_text = content
                    break

                # Append the assistant's tool-call message to the conversation
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": raw_args},
                        }
                        for call_id, name, raw_args, _ in parsed_calls
                    ],
                }
                if replay is not None:
                    # The transcript already holds the assistant turn with every
                    # call, plus the server's results for its own calls.
                    messages.extend(replay)
                else:
                    messages.append(assistant_msg)

                # Execute each tool and append its result
                for call_id, tool_name, _raw_args, arguments in parsed_calls:
                    logger.info(
                        "Step '%s' — executing tool '%s' with args: %.200s",
                        step.id, tool_name, str(arguments)[:200],
                    )

                    # Route through the 3-tier router (native -> Docker -> MCP)
                    # rather than straight at the Docker service. Sending every
                    # call to Docker meant a backend-native tool — the industry
                    # knowledge graph among them — was unreachable from a
                    # workflow agent step, while working fine in chat.
                    from app.services.tool_registry import execute_tool
                    tool_result = await execute_tool(tool_name, arguments)
                    logger.info(
                        "Step '%s' — tool '%s' result: %.300s",
                        step.id, tool_name, str(tool_result)[:300],
                    )

                    messages.append({
                        "role": "tool",
                        "name": tool_name,
                        "content": json.dumps(tool_result) if not isinstance(tool_result, str) else tool_result,
                        "tool_call_id": call_id,
                    })

                # If this was the last allowed round, use whatever content we got
                if round_num == MAX_TOOL_ROUNDS - 1:
                    hit_tool_limit = True
                    result_text = content or f"Step '{step.id}' completed after {MAX_TOOL_ROUNDS} tool rounds."
                    logger.warning("Step '%s' — hit MAX_TOOL_ROUNDS cap", step.id)

            # Guarantee non-empty output
            if not result_text or not result_text.strip():
                result_text = f"Step '{step.id}' completed (agent {agent_id} produced no text output)."
                logger.warning("Step '%s' — agent returned empty content after tool loop", step.id)

            # Reflective agents check their answer before anything downstream
            # reads it, and before the rules below see it.
            reflection: dict = {}
            if "reflective" in (archetype.get("patterns") or []):
                result_text, reflection = await reflect(
                    client, step.id, query, result_text, archetype.get("reflection_criteria") or [],
                    max_passes=int(archetype.get("reflection_passes") or 1))

            # Rule outcomes for this step: the agent's own tool budget and
            # answer rules, then the workflow's result redaction — applied
            # before later steps can read the result.
            rules_runtime.record(
                rules_engine.tool_limit_outcomes(agent_rules, round_num + 1, hit_tool_limit),
                scope="agent", subject_id=resolved_id, ctx=agent_rules_ctx,
            )
            result_text, answer_outcomes, refusal = rules_engine.check_answer(result_text, agent_rules)
            rules_runtime.record(answer_outcomes, scope="agent", subject_id=resolved_id, ctx=agent_rules_ctx)
            if refusal:
                raise ValueError(refusal)
            if wf_rules_ctx:
                result_text, redaction_outcomes = rules_engine.redact_step_result(result_text, wf_rules)
                rules_runtime.record(
                    redaction_outcomes, scope="workflow",
                    subject_id=wf_rules_ctx.subject_id, ctx=wf_rules_ctx,
                )

            # Try to parse structured JSON from the agent response so
            # downstream steps can reference individual fields as variables.
            # The old non-greedy "{...}" match stopped at the first "}", so any
            # nested answer fell back to plain text and its fields were lost.
            from app.services.workflow_engine.output_contracts import (
                MISSING, extract_json_object, find_field,
            )

            output: Any = result_text
            parsed_dict = extract_json_object(result_text, output_fields)
            if output_schema:
                # A typed output: held to its schema, converted when it does not match.
                from app.services.workflow_engine.structured_output import conform

                conformed, notes = await conform(client, step.id, result_text, parsed_dict, output_schema)
                for note in notes:
                    logger.warning("Step '%s' — output: %s", step.id, note)
                if isinstance(conformed, dict):
                    parsed_dict = conformed
            if parsed_dict is not None:
                output = parsed_dict
                absent = [f for f in output_fields if find_field(parsed_dict, f) is MISSING]
                if absent:
                    logger.warning(
                        "Step '%s' — answer has no %s, which later steps read (it has: %s)",
                        step.id, ", ".join(absent), ", ".join(map(str, parsed_dict)) or "nothing",
                    )
            elif output_fields:
                logger.warning(
                    "Step '%s' — answer carries no JSON object; later steps read %s from it",
                    step.id, ", ".join(output_fields),
                )

            if (archetype.get("oversight") or {}).get("model") == "human_on_the_loop":
                open_monitoring_entry(step, output)

            from app.observability import annotate

            annotate({
                "gen_ai.agent.id": resolved_id,
                "app.agent.requested": agent_id,
                "app.agent.prompt": query,
                "app.agent.answer": result_text,
                "app.agent.tool_rounds": round_num + 1,
                "app.agent.tool_round_limit": MAX_TOOL_ROUNDS,
                "app.agent.hit_tool_limit": hit_tool_limit,
                "app.agent.rules": [r.get("name") for r in agent_rules] or None,
                "app.agent.type": archetype.get("primary_type"),
                "app.agent.handoffs": handoff_agents or None,
                "app.agent.reflection": reflection or None,
                "app.agent.answered_by": call_trace.get("model") if call_trace.get("fallback") else None,
                "app.agent.fallback_reason": call_trace.get("why") if call_trace.get("fallback") else None,
            })

            duration = (time.time() - start) * 1000

            input_preview = query[:1000] + "..." if len(query) > 1000 else query
            output_preview = result_text[:1000] + "..." if len(result_text) > 1000 else result_text
            
            return StepResult(
                step_id=step.id,
                status="completed",
                output=output,
                duration_ms=duration,
                input_preview=input_preview,
                output_preview=output_preview,
            )
        else:
            # ── Slow path: orchestrate (creates new agent dynamically) ───
            logger.info("Step '%s' — no agent_id in config, using orchestrator", step.id)
            from app.services.orchestrator_service import orchestrate

            result = await orchestrate(
                client=client,
                query=query,
                conversation_id=config.get("conversation_id"),
                cleanup_agent=config.get("cleanup_agent", True),
            )

            output: Any = result.get("response", result)

            # Guarantee non-empty output
            if not output or (isinstance(output, str) and not output.strip()):
                output = f"Orchestrator completed step '{step.id}' but returned no text output."
            
            if isinstance(output, str):
                from app.services.workflow_engine.output_contracts import extract_json_object

                parsed_dict = extract_json_object(output, output_fields)
                if parsed_dict is not None:
                    output = parsed_dict

            duration = (time.time() - start) * 1000
            
            input_preview = query[:1000] + "..." if len(query) > 1000 else query
            out_str = str(output)
            output_preview = out_str[:1000] + "..." if len(out_str) > 1000 else out_str
            
            return StepResult(
                step_id=step.id,
                status="completed",
                output=output,
                duration_ms=duration,
                input_preview=input_preview,
                output_preview=output_preview,
            )
    except Exception as e:
        duration = (time.time() - start) * 1000
        logger.error("Agent step '%s' failed: %s", step.id, e)
        blocked = guardrail_block(e)
        return StepResult(
            step_id=step.id,
            status="failed",
            error=(guardrail_message(step.config.get("agent_id"), blocked, e)
                   if blocked is not None else str(e)),
            duration_ms=duration,
            input_preview=step.config.get("query_template") or step.config.get("instructions", "")
        )

    finally:
        if agent_token is not None:
            from app.services import tool_registry

            tool_registry.CURRENT_AGENT.reset(agent_token)
        if rules_token is not None:
            from app.rules import runtime as rules_runtime

            rules_runtime.reset(rules_token)



def _is_missing_tool(result) -> bool:
    """True when the tool service says the tool does not exist.

    ``execute_tool`` flattens every outcome to a string, so the shape has to be
    matched on text rather than on a dict key.
    """
    text = str(result).lower()
    return (
        "not found" in text
        or "not approved" in text
        or "no module path" in text
    )


def _is_tool_error(result) -> bool:
    """True when the result is an error rather than a tool's output."""
    if isinstance(result, dict):
        return "error" in result
    text = str(result).strip()
    return text.startswith("Error:") or _is_missing_tool(text)


async def _recover_missing_activity(step: WorkflowStep, tool_name: str) -> tuple[bool, str]:
    """Rebuild a missing activity from the requirement it was planned with.

    Returns ``(rebuilt, message)``. A step only carries a requirement when the
    planner built or bound it through the code-requirement pipeline; a step
    without one is not rebuilt. The fallback this replaces synthesised a new
    activity from the step's description and the arguments it happened to
    pass — every argument marked required, no output contract — so the
    "rebuilt" activity rarely returned what the next step read.
    """
    requirement = step.config.get("code_requirement")
    if not isinstance(requirement, dict) or not requirement.get("name"):
        return False, (
            f"Activity '{tool_name}' does not exist on the tool service, and this step "
            f"carries no specification to rebuild it from. Re-plan the workflow, or "
            f"restore the activity."
        )

    from app.core.specs import CodeNeed
    from app.layers.codegen import resolve_code_need

    need = CodeNeed(purpose="activity", origin="runtime", name_hint=tool_name,
                    intent=requirement.get("description", ""),
                    requirement={**requirement, "name": tool_name})
    resolution = await resolve_code_need(need)
    if resolution.usable:
        # The rebuilt code is a new version, so a stale pin must not be sent.
        step.config.pop("tool_version", None)
        return True, f"rebuilt '{tool_name}' as version {resolution.version}"
    return False, f"Activity '{tool_name}' is missing and could not be rebuilt: {resolution.message}"



GOAL_EVALUATION_PROMPT = """\
You judge whether an agent working towards a GOAL has reached it. Compare the RESULT with the
GOAL and the STOP CRITERIA. Be strict: "done" only when every criterion is met.

Return JSON: {"done": true | false, "remaining": ["<what is still missing>"],
              "reason": "<one sentence>"}
"""


async def run_goal_step(step: WorkflowStep, variables: dict) -> StepResult:
    """A goal agent: work, check against the stop criteria, re-plan from what remains — bounded.

    Each iteration is an ordinary agent run whose prompt carries the progress so
    far and what is still missing. The loop stops when the evaluator says the
    goal is met, or at the iteration budget; either way it says which.
    """
    from app.config import settings
    from app.core.decision import decide, parse_json
    from app.dependencies import get_mistral_client

    config = step.config or {}
    archetype = config.get("archetype") or {}
    budget = max(1, min(6, int(archetype.get("goal_iterations") or settings.GOAL_MAX_ITERATIONS)))
    criteria = archetype.get("reflection_criteria") or ["The goal stated in the request is fully achieved"]
    template = config.get("query_template", config.get("query", ""))
    goal_text = substitute_double_brackets(template, variables)
    history: list[dict] = []
    result: Optional[StepResult] = None
    client = get_mistral_client()

    for iteration in range(1, budget + 1):
        run_config = {**config, "archetype": {**archetype, "primary_type": "goal_iteration"}}
        run_vars = dict(variables)
        if history:
            run_config["query_template"] = (
                template + "\n\nPROGRESS SO FAR (your previous attempt):\n{{__goal_progress}}"
                "\n\nWHAT REMAINS:\n{{__goal_remaining}}\n\nRe-plan from here, continue the work, and "
                "return the complete result — not only the new part.")
            run_vars["__goal_progress"] = history[-1]["answer"][:8000]
            run_vars["__goal_remaining"] = "\n".join(f"- {r}" for r in history[-1]["remaining"]) or "- (unstated)"
        result = await run_agent_step(step.model_copy(update={"config": run_config}), run_vars)
        if result.status != "completed":
            return result
        answer = result.output if isinstance(result.output, str) else json.dumps(result.output, default=str)
        try:
            raw = await decide(
                client, model=settings.REFLECTION_MODEL, system=GOAL_EVALUATION_PROMPT,
                user=(f"GOAL:\n{goal_text[:6000]}\n\nSTOP CRITERIA:\n" + "\n".join(f"- {c}" for c in criteria)
                      + f"\n\nRESULT:\n{answer[:12000]}"),
                phase=f"goal check ({step.id}, {iteration}/{budget})", temperature=0.0)
            verdict = parse_json(raw, {}) or {}
        except Exception as e:
            logger.warning("Step '%s' — goal check failed, stopping: %s", step.id, e)
            verdict = {"done": True, "reason": f"The goal check could not run ({str(e)[:120]}); stopped."}
        history.append({"iteration": iteration, "answer": answer, "done": bool(verdict.get("done")),
                        "remaining": [str(r) for r in verdict.get("remaining") or []],
                        "reason": str(verdict.get("reason") or "")})
        if verdict.get("done"):
            break

    goal = {"iterations": len(history), "budget": budget, "done": history[-1]["done"],
            "reason": history[-1]["reason"], "remaining": history[-1]["remaining"]}
    if isinstance(result.output, dict):
        result.output = {**result.output, "_goal": goal}
    result.output_preview = ((result.output_preview or "")[:900]
                             + f"\n[goal {'met' if goal['done'] else 'not met'} after {goal['iterations']} "
                               f"of {budget} iteration(s)]")
    return result


async def run_agent_or_goal_step(step: WorkflowStep, variables: dict) -> StepResult:
    """Agent steps: a goal agent runs its bounded loop; every other type runs once."""
    if ((step.config or {}).get("archetype") or {}).get("primary_type") == "goal":
        return await run_goal_step(step, variables)
    return await run_agent_step(step, variables)


async def _run_api_step(step: WorkflowStep, variables: dict, start: float) -> StepResult:
    """An api or action step (design §9.3–9.4): one gateway operation, mapped."""
    from app.step_makers import api as api_steps

    config = step.config or {}
    schemas = config.get("input_schemas") or {}
    inputs, missing = _resolve_arguments(config.get("arguments") or {}, variables,
                                         {k: (v or {}).get("type") for k, v in schemas.items()})
    if missing:
        return StepResult(step_id=step.id, status="failed",
                          error="Missing input(s): " + ", ".join(sorted({str(m) for m in missing})),
                          duration_ms=(time.time() - start) * 1000)
    try:
        output = await api_steps.run(config, inputs)
    except api_steps.ApiStepError as e:
        env = e.envelope
        return StepResult(step_id=step.id, status="failed",
                          error=f"{config.get('operation')}: {env.get('error_type')}: {env.get('message')}",
                          duration_ms=(time.time() - start) * 1000)
    return StepResult(step_id=step.id, status="completed", output=output, duration_ms=(time.time() - start) * 1000)


async def run_tool_step(step: WorkflowStep, variables: dict) -> StepResult:
    """Execute a tool step — calls tool_registry.execute() (native/dynamic/MCP)."""
    start = time.time()
    try:
        from app.services.tool_registry import execute_tool
        from app.services.tool_registry import refresh_dynamic_tools

        config = step.config
        tool_name = config.get("tool_name", "")

        from app.step_makers import api as api_steps

        if api_steps.is_api_step(config) and not tool_name:
            return await _run_api_step(step, variables, start)

        # Resolve arguments against the tool's own declared parameter types.
        #
        # Every argument used to be run through string substitution, so an
        # object parameter received the previous step's output as a JSON
        # *string* and the tool rejected it. A value that is exactly one
        # {{reference}} now resolves to the referenced data itself.
        parameters = await _tool_parameters(tool_name)
        param_types = _param_types(parameters)
        arguments, unresolved = _resolve_arguments(
            _without_absent(config, variables), variables, param_types
        )
        # Then shape every nested value to the schema too: an upstream model
        # that grouped a list into an object ({"Aisha": {"high": [...]}}) or
        # wrote "High" for the enum "high" deep inside an argument failed the
        # strict activity with a 422 that no retry could fix.
        if not unresolved:
            from app.services.workflow_engine.conform import conform_arguments, fill_absent_nulls

            arguments, reshaped = conform_arguments(arguments, parameters)
            arguments = fill_absent_nulls(arguments, parameters, reshaped)
            for note in reshaped:
                logger.warning("Tool step '%s': %s", step.id, note)
        if unresolved:
            duration = (time.time() - start) * 1000
            refs = ", ".join(f"{{{{{r}}}}}" for r in sorted(set(unresolved)))
            message = (
                f"Arguments reference {refs}, which no earlier step produced. "
                f"Either the producing step has not run yet, or it returns "
                f"different field names from the ones referenced."
                + _produced_fields_hint(unresolved, variables)
            )
            logger.error("Tool step '%s': %s", step.id, message)
            return StepResult(
                step_id=step.id,
                status="failed",
                error=message,
                duration_ms=duration,
                input_preview=json.dumps(config.get("arguments", {}), default=str)[:1000],
            )

        # Check the arguments against the activity's input schema before the
        # call. The tool service would reject them with a 422 naming only the
        # first problem; here every mismatch is listed, which is what a fix
        # (by hand or by Refine with AI) needs. A list wrapped in one record is
        # still unwrapped first, as after a rejection.
        from app.services.workflow_engine.conform import argument_problems

        problems = argument_problems(arguments, parameters)
        if problems:
            fixed, via = _unwrapped_arguments(arguments, param_types)
            if fixed is not None and not argument_problems(fixed, parameters):
                logger.warning("Tool step '%s': used the inner list of %s to match the schema.",
                               step.id, ", ".join(via))
                arguments, problems = fixed, []
        if problems:
            duration = (time.time() - start) * 1000
            message = (f"{tool_name}: the arguments do not match the activity's input schema — "
                       + "; ".join(problems))
            logger.error("Tool step '%s': %s", step.id, message[:500])
            return StepResult(
                step_id=step.id,
                status="failed",
                error=message,
                duration_ms=duration,
                input_preview=json.dumps(arguments, default=str)[:1000],
            )

        # The version the workflow was planned and validated against. Without
        # a pin (older workflows) the tool's active version runs.
        version = config.get("tool_version")
        result = await execute_tool(tool_name, arguments, version=version)

        # The activity is gone (deleted, or a fresh tool service): rebuild it
        # from the requirement the planner stored on this step. Never in a
        # deployed worker — it runs the package's tested code or fails, rather
        # than generating unreviewed code at run time.
        from app.services import bundled_tools

        if _is_missing_tool(result) and not bundled_tools.enabled():
            logger.info("Activity '%s' not found — attempting recovery", tool_name)
            rebuilt, message = await _recover_missing_activity(step, tool_name)
            logger.info("Recovery of '%s': %s", tool_name, message)
            if rebuilt:
                await refresh_dynamic_tools()
                result = await execute_tool(tool_name, arguments)
            else:
                duration = (time.time() - start) * 1000
                return StepResult(
                    step_id=step.id,
                    status="failed",
                    error=message,
                    duration_ms=duration,
                    input_preview=json.dumps(arguments, default=str)[:1000],
                )

        # A list parameter handed one whole record — an invoice with its own
        # "line_items" — instead of the records themselves. Retried with the
        # inner list only after the tool itself rejects the value, so a tool
        # that genuinely wants that single record is never second-guessed.
        if _envelope_error(_as_data(result)) or _is_tool_error(result):
            fixed, via = _unwrapped_arguments(arguments, param_types)
            if fixed is not None:
                retry = await execute_tool(tool_name, fixed, version=config.get("tool_version"))
                if not (_envelope_error(_as_data(retry)) or _is_tool_error(retry)):
                    logger.warning(
                        "Tool step '%s': %s — the input was one record wrapping a list; "
                        "used its %s instead.",
                        step.id,
                        ", ".join(via),
                        ", ".join(f"'{f}'" for f in via.values()),
                    )
                    arguments, result = fixed, retry

        duration = (time.time() - start) * 1000

        input_preview = json.dumps(arguments, default=str)[:1000]
        out_str = str(result)
        output_preview = out_str[:1000] + "..." if len(out_str) > 1000 else out_str

        # A tool that could not do its job is a failed step.
        #
        # Tools report failure as {"status": "error", ...} with HTTP 200, and
        # that envelope used to be recorded as a *completed* step. The run then
        # carried on, and a settlement letter was written to a customer from
        # calculations that had never succeeded — with the agent inventing the
        # figures it was not given. Failing here makes the compiled activity
        # raise, which halts the workflow on both executors.
        parsed = _as_data(result)
        envelope_error = _envelope_error(parsed)
        if envelope_error or _is_tool_error(result):
            message = (
                f"{tool_name}: {envelope_error}" if envelope_error else out_str[:1000]
            )
            # The tool service names the path ("validated_student_records/4")
            # but not the value; show the record so the cause is visible.
            from app.services.workflow_engine.conform import argument_problem

            detail = argument_problem(arguments, parameters)
            if detail:
                message += f" — {detail}"
            logger.error("Tool step '%s' failed: %s", step.id, message[:300])
            return StepResult(
                step_id=step.id,
                status="failed",
                error=message,
                duration_ms=duration,
                input_preview=input_preview,
                output_preview=output_preview,
            )

        # The step's output is the tool's data, not its envelope, so
        # {{step_x_output.field}} addresses the field directly.
        output = _unwrap(parsed)

        return StepResult(
            step_id=step.id,
            status="completed",
            output=output,
            duration_ms=duration,
            input_preview=input_preview,
            output_preview=output_preview,
        )
    except Exception as e:
        duration = (time.time() - start) * 1000
        logger.error("Tool step '%s' failed: %s", step.id, e)
        return StepResult(
            step_id=step.id,
            status="failed",
            error=text_of(e),
            duration_ms=duration,
            input_preview=json.dumps(step.config.get("arguments", {}), default=str)[:1000]
        )


def substitute_for_eval(text: str, variables: dict) -> str:
    """Replace {{key}} with Python literals so the expression can be eval'd.

    Uses the same JSON-aware lookup as prompt substitution, so a condition can
    read a field out of an agent's JSON answer. A "true"/"false" string — the
    way a model often writes a boolean — becomes a real boolean.
    """
    if not isinstance(text, str):
        return text

    def repl(match):
        key = match.group(1).strip()
        val = lookup_filtered(key, variables)
        if val is _MISSING or val is None:
            return "None"
        if isinstance(val, bool):
            return "True" if val else "False"
        if isinstance(val, str) and val.strip().lower() in ("true", "false"):
            return "True" if val.strip().lower() == "true" else "False"
        if isinstance(val, (int, float)):
            return str(val)
        if isinstance(val, str):
            return repr(val)
        if isinstance(val, (dict, list)):
            return json.dumps(val)
        return repr(str(val))

    return re.sub(r'\{{2,}([^{}]+)\}{2,}', repl, text)


async def run_condition_step(step: WorkflowStep, variables: dict) -> StepResult:
    """Evaluate a condition and return which branch to take."""
    start = time.time()
    try:
        config = step.config
        expression = config.get("expression", "True")

        # Substitute {{var.prop}} → properly quoted Python literals
        expression = substitute_for_eval(expression, variables)

        logger.info("Condition step '%s' — evaluating: %s", step.id, expression)

        # The same restricted scope plan validation checks against
        # (expression_sandbox): JSON-style constants and the safe builtins.
        from app.services.workflow_engine.expression_sandbox import eval_condition

        result = eval_condition(expression)

        branch = config.get("true_step") if result else config.get("false_step")

        # If condition evaluated to a falsy path and there's a fallback, prefer it
        if not branch:
            branch = config.get("fallback_step")

        duration = (time.time() - start) * 1000
        return StepResult(
            step_id=step.id,
            status="completed",
            output={"condition_result": bool(result), "next_step": branch},
            duration_ms=duration,
        )
    except Exception as e:
        duration = (time.time() - start) * 1000
        logger.error("Condition step '%s' failed: %s", step.id, e)
        # On failure, use fallback_step if available instead of crashing
        fallback = step.config.get("fallback_step")
        if fallback:
            logger.info("Condition step '%s' — using fallback_step '%s'", step.id, fallback)
            return StepResult(
                step_id=step.id,
                status="completed",
                output={"condition_result": False, "next_step": fallback},
                duration_ms=duration,
            )
        return StepResult(step_id=step.id, status="failed", error=text_of(e), duration_ms=duration)


async def run_transform_step(step: WorkflowStep, variables: dict) -> StepResult:
    """Transform/reshape data between steps."""
    start = time.time()
    try:
        config = step.config

        # A decision table or expression program (design §9.5–9.6): typed,
        # checked when it was made, and deterministic.
        from app.step_makers import expression as expression_steps

        if expression_steps.is_expression_step(config):
            schemas = config.get("input_schemas") or {}
            inputs, missing = _resolve_arguments(
                config.get("arguments") or {}, variables,
                {k: (v or {}).get("type") for k, v in schemas.items()})
            if missing:
                raise ValueError("Missing input(s): " + ", ".join(sorted({str(m) for m in missing})))
            # An earlier step's output can arrive as JSON text, or with "1" where the
            # record says 1: shaped to each input's schema, as activity arguments are.
            from app.services.workflow_engine.conform import conform

            inputs = {k: conform(v, schemas.get(k)) if isinstance(schemas.get(k), dict) else v
                      for k, v in inputs.items()}
            output = await asyncio.to_thread(expression_steps.run, config, inputs)
            duration = (time.time() - start) * 1000
            return StepResult(step_id=step.id, status="completed", output=output, duration_ms=duration)

        # Support simple key mappings
        mappings = config.get("mappings", {})
        output = {}
        for target_key, source_expr in mappings.items():
            if isinstance(source_expr, str) and source_expr.startswith("$"):
                # Reference to a variable: $variable_name
                var_name = source_expr[1:]
                output[target_key] = variables.get(var_name)
            elif isinstance(source_expr, str) and "{{" in source_expr:
                output[target_key] = substitute_double_brackets(source_expr, variables)
            else:
                output[target_key] = source_expr

        # Support Python transform code (advanced)
        transform_code = config.get("transform_code")
        if transform_code:
            # One expression (its value is the output) or statements that
            # assign `output` — the contract the planner is given and plan
            # validation checks (expression_sandbox).
            from app.services.workflow_engine.expression_sandbox import run_transform

            result = run_transform(transform_code, variables, output)
            if result is not None:
                output = result

        duration = (time.time() - start) * 1000
        return StepResult(step_id=step.id, status="completed", output=output, duration_ms=duration)
    except Exception as e:
        duration = (time.time() - start) * 1000
        logger.error("Transform step '%s' failed: %s", step.id, e)
        return StepResult(step_id=step.id, status="failed", error=text_of(e), duration_ms=duration)


def _check_connector_rules(step: WorkflowStep, connector_id: str) -> None:
    """Apply the running workflow's connector rules to one connector step.

    Replaces the old report-only egress logger. Whether a violation stops the
    step or is only recorded is now the rule's own "When violated" setting on
    the Rules page ("Sensitive data stays internal", "Blocked connectors"),
    rather than a fixed choice made here. Raises to fail the step on a block.
    """
    from app.rules import engine as rules_engine, runtime as rules_runtime

    wf = rules_runtime.current_workflow()
    if not wf or not wf.rules:
        return
    outcomes, refusal = rules_engine.check_connector_step(step, connector_id, wf.rules)
    rules_runtime.record(outcomes, scope="workflow", subject_id=wf.subject_id, ctx=wf)
    if refusal:
        raise ValueError(refusal)


def resolve_connector_arguments(step: WorkflowStep, variables: dict) -> dict:
    """Render a connector step's argument template against the workflow variables.

    Shared with the compiled Workflows module, which calls this from inside its
    generated activities — so a connector call receives identical arguments
    whether it runs locally or on a Mistral worker.
    """
    config = step.config or {}
    template = config.get("arguments", config.get("arguments_template", {})) or {}
    if not isinstance(template, dict):
        return {}

    arguments = {}
    for key, value in template.items():
        if isinstance(value, str) and "{{" in value:
            arguments[key] = substitute_double_brackets(value, variables)
        else:
            arguments[key] = value
    return arguments


async def run_connector_step(step: WorkflowStep, variables: dict) -> StepResult:
    """Call a single tool on a Mistral Connector.

    This is the *local* execution path — used by the in-process DAG engine and
    by dev runs. When the same definition is compiled and deployed, the emitted
    module calls the connector through the Workflows SDK's injected
    ``ConnectorClient`` (``ToolCallClient`` on SDK v3) instead, so credentials resolve against the triggering
    user rather than this backend's API key. Both paths read the same step
    config, which is what keeps a local run faithful to a deployed one.
    """
    start = time.time()
    config = step.config or {}
    connector_id = config.get("connector_id") or config.get("connector_name") or ""
    tool_name = config.get("tool_name", "")

    try:
        from app.services import connector_service

        if not connector_id:
            raise ValueError("Connector step is missing 'connector_id'")
        if not tool_name:
            raise ValueError("Connector step is missing 'tool_name'")

        # Arguments are templated the same way tool steps template theirs, so
        # {{variables}} behave identically across both step kinds.
        arguments = resolve_connector_arguments(step, variables)

        _check_connector_rules(step, connector_id)

        logger.info(
            "Step '%s' — calling connector '%s' tool '%s'", step.id, connector_id, tool_name
        )
        from app.gateway.observe import connector_call as observed

        # Checked and audited by the gateway (observe mode), as a compiled run is.
        raw = await observed(step, arguments, lambda: connector_service.call_connector_tool(
            connector_id,
            tool_name,
            arguments,
            credentials_name=config.get("credentials_name"),
        ))
        output = connector_service.flatten_tool_result(raw)

        duration = (time.time() - start) * 1000
        out_str = str(output)
        return StepResult(
            step_id=step.id,
            status="completed",
            output=output,
            duration_ms=duration,
            input_preview=json.dumps(arguments)[:1000],
            output_preview=out_str[:1000] + "..." if len(out_str) > 1000 else out_str,
        )
    except Exception as e:
        duration = (time.time() - start) * 1000
        logger.error("Connector step '%s' failed: %s", step.id, e)
        return StepResult(
            step_id=step.id,
            status="failed",
            error=text_of(e),
            duration_ms=duration,
            input_preview=json.dumps(config.get("arguments", {}))[:1000],
        )


# ── Step Runner Dispatcher ─────────────────────────────────────────────────

STEP_RUNNERS = {
    StepType.AGENT: run_agent_or_goal_step,
    StepType.TOOL: run_tool_step,
    StepType.CONNECTOR: run_connector_step,
    StepType.CONDITION: run_condition_step,
    StepType.TRANSFORM: run_transform_step,
    StepType.HUMAN_REVIEW: run_human_review_step,
}


async def run_step(step: WorkflowStep, variables: dict) -> StepResult:
    """Run one step under the identity its writes are recorded under.

    On the Workflows worker the identity comes from the activity, so a write an
    earlier attempt applied is not applied again; in a resumed run it names the
    first run, whose writes count as this run's (``app.gateway.idempotency``).
    """
    from app.gateway.context import RESUMED_RUN_KEY, RUN_IDENTITY, RunIdentity
    from app.observability import tracing

    resumed = variables.get(RESUMED_RUN_KEY)
    if resumed is not None:
        variables = {k: v for k, v in variables.items() if k != RESUMED_RUN_KEY}
    resumed = resumed if isinstance(resumed, dict) else {}
    activity = tracing.temporal_activity_info() or {}
    if not activity and not resumed:
        return await _run_step(step, variables)
    token = RUN_IDENTITY.set(RunIdentity(
        run_id=activity.get("execution_id"), step_id=step.id, workflow=activity.get("workflow_type"),
        ledger_run_id=resumed.get("run"), resumed_at=resumed.get("at")))
    try:
        return await _run_step(step, variables)
    finally:
        RUN_IDENTITY.reset(token)


async def _run_step(step: WorkflowStep, variables: dict) -> StepResult:
    """Dispatch to the appropriate step runner, as one traced step.

    Both executors come through here — the local DAG engine and the compiled
    activities on the Workflows worker — so this is where a step's span lives.
    Locally it nests under the engine's workflow span. On the worker nothing is
    current, so it attaches to the execution's root, derived from the
    execution id Temporal hands the activity: the run stays one trace.
    """
    from app.observability import GEN_AI_WORKFLOW_NAME, tracing

    step_type = step.type.value if hasattr(step.type, "value") else str(step.type)
    attrs: dict[str, Any] = {
        "app.step.id": step.id,
        "app.step.type": step_type,
        "app.step.description": step.description or None,
        "app.step.config": step.config,
        "app.step.parallel_group": step.parallel_group or None,
        "app.step.variables": variables,
    }
    if step_type == "agent":
        attrs["gen_ai.agent.id"] = (step.config or {}).get("agent_id")
    elif step_type in ("tool", "connector"):
        attrs["gen_ai.tool.name"] = (step.config or {}).get("tool_name")

    parent = None
    activity = tracing.temporal_activity_info()
    if activity and not tracing.current_span().get_span_context().is_valid:
        parent = tracing.workflow_remote_parent(activity["execution_id"])
        attrs.update({
            GEN_AI_WORKFLOW_NAME: activity["workflow_type"],
            "app.workflow.name": activity["workflow_type"],
            "app.execution.id": activity["execution_id"],
            "app.execution.source": "mistral",
            "app.activity.type": activity["activity_type"],
            "app.activity.attempt": activity["attempt"],
        })
    else:
        from app.rules import runtime as rules_runtime
        from app.services.workflow_engine import execution_logs

        wf = rules_runtime.current_workflow()
        if wf is not None:
            attrs[GEN_AI_WORKFLOW_NAME] = wf.subject_id
        attrs["app.execution.id"] = execution_logs.CURRENT_EXECUTION.get()

    with tracing.span(f"step {step.id}", kind="step", attrs=attrs, parent=parent) as span:
        runner = STEP_RUNNERS.get(step.type)
        from app.services.workflow_engine import dry_run

        if dry_run.stubs(step):
            # A dry run: no outside system is touched and nobody is waited for.
            result = dry_run.stub_result(step, variables)
        elif not runner:
            result = StepResult(step_id=step.id, status="failed", error=f"Unknown step type: {step.type}")
        else:
            # A document input arrives as a reference to its library; the step
            # reads the document's text. After the span's attributes are set,
            # so traces carry the reference rather than the document.
            from app.workflow_inputs import documents as input_documents

            step_variables = await input_documents.materialise(variables, step)
            unread = input_documents.unread_documents(step, step_variables)
            if step.type == StepType.AGENT:
                native = input_documents.native_attachments(step, variables)
                if native:
                    step_variables = {**step_variables, NATIVE_ATTACHMENTS_KEY: native}
            if unread and not (step.type == StepType.AGENT and await asyncio.to_thread(
                    _can_search_documents, step, step_variables)):
                # Going on would have the step work from a document it never saw.
                result = StepResult(step_id=step.id, status="failed", error=(
                    "Mistral did not return the text of " + "; ".join(unread)
                    + ". Run the workflow again, or upload the document again."))
            else:
                result = await runner(step, step_variables)

        tracing.set_attrs(span, {
            "app.step.status": result.status,
            "app.step.duration_ms": round(result.duration_ms, 1) if result.duration_ms else None,
            "app.step.input": result.input_preview,
            "app.step.output": result.output,
            "app.step.error": result.error,
            "app.step.next": (result.output or {}).get("next_step") if isinstance(result.output, dict) else None,
        })
        if result.status == "failed":
            tracing.mark_error(span, result.error or "Step failed", error_type="step_failed")

    if parent is not None:
        # The worker process can be recycled at any moment by the supervisor's
        # hot reload; do not leave this step's spans sitting in a batch.
        await asyncio.to_thread(tracing.flush)
    return result
