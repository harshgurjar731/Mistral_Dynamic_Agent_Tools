"""
Reading a workflow's inputs out of a chat message.

In the playground a person answers in their own words — "it's for Asha, about
2,500, due next Friday" — and the chat model says which inputs that gives. The
model only *reads*: every value it returns is converted to the input's type and
held to the same check the run itself applies (``run_input``). What does not
pass is reported and never kept, and what is still missing is worked out here,
not by the model. Nothing is started from here.

Two markers keep long or exact text out of the model's hands: ``$MESSAGE`` for
"the whole message is the value" and ``$EXAMPLE`` for "the workflow's own
example". Both are replaced with the exact text.

Documents are uploaded, never typed, so document inputs are listed for the
model but cannot be filled by it.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date
from typing import Any, Optional

from app.workflow_inputs import run_input, schema

logger = logging.getLogger(__name__)

INTENTS = ("provide", "question", "run", "cancel")
WHOLE_MESSAGE = "$MESSAGE"
EXAMPLE = "$EXAMPLE"

#: How much of the conversation and of each value the model is shown.
MAX_TURNS = 8
MAX_TURN_CHARS = 2_000
MAX_VALUE_CHARS = 400

# A run can write to real systems, so the model's word that the person asked
# for it is not enough: the message itself has to say so.
_RUN_WORDS = re.compile(
    r"\b(run|start|go|execute|launch|proceed|begin|submit|confirm(?:ed)?|yes|yep|ok(?:ay)?|sure|continue|do it)\b",
    re.I)
_NEGATED = re.compile(r"\b(don'?t|do not|not|never|wait|stop|hold|before)\b", re.I)

_TRUE = {"true", "yes", "y", "1", "on"}
_FALSE = {"false", "no", "n", "0", "off"}

_SYSTEM = """\
You collect the inputs of one workflow from a chat with a person. Read the
person's latest message (and any attached file) and report what it gives.

Answer with one JSON object and nothing else:
{{"intent": "provide|question|run|cancel", "values": {{"<input name>": <value>}}, "clear": ["<input name>"], "reply": "<text>"}}

values
- Only inputs from INPUTS, by their exact name, and only what the person stated
  or an attached file contains. Never guess, assume or make up a value.
- A short plain answer is the value of the input just asked for (ASKED).
- Use the input's type: numbers as numbers without currency signs or thousands
  separators, booleans as true/false, a list as a JSON array, a record as a
  JSON object with the field names of its schema.
- Dates as YYYY-MM-DD, dates with a time as ISO 8601. Today is {today}; resolve
  "tomorrow" or "next Friday" from it.
- An input with "options" takes exactly one of them, spelled as listed.
- When the whole message is the text of an input, use "{message}" as its value.
- When the person asks to use the example value of an input, use "{example}".
- Inputs of type "file" are uploaded with a button. Never put them in values.
- To change a value given before, return the new value.

clear: inputs whose current value the person wants removed, else [].

intent
- "run" only when the person asks to start the workflow now or confirms it.
- "cancel" when they want to stop filling in this workflow.
- "question" when they ask something instead of giving a value.
- "provide" otherwise.

reply: one or two short sentences in the person's language. Answer their
question from INPUTS if they asked one; otherwise say briefly what you
understood. Do not ask for the next input and do not say the workflow has
started: the app does both."""


def readable_fields(definition) -> list[dict]:
    """Every input a run takes, those the entry step reads undeclared included."""
    implicit = [{"name": n, "type": "string", "required": True,
                 "description": "Read by the first step."} for n in schema.implicit_inputs(definition)]
    return schema.declared_fields(definition) + implicit


def _shorten(value: Any, limit: int = MAX_VALUE_CHARS) -> Any:
    if schema.holds_documents(value):
        return [f"(uploaded) {r.get('name', 'document')}" for r in schema.document_refs(value)]
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return value if len(text) <= limit else text[:limit] + "…"


def _described(field: dict) -> dict:
    out = {"name": field["name"], "type": schema.normalise_type(field.get("type")),
           "required": field.get("required", True) is not False}
    for key in ("label", "description", "format", "items", "min", "max", "schema"):
        if field.get(key) not in (None, "", []):
            out[key] = field[key]
    if field.get("enum"):
        out["options"] = field["enum"]
    if field.get("example") not in (None, ""):
        out["example"] = _shorten(field["example"])
    return out


def _prompt(definition, message: str, current: dict, asked: Optional[str], history: list[dict]) -> str:
    turns = [f"{t.get('role')}: {str(t.get('content') or '')[:MAX_TURN_CHARS]}"
             for t in history[-MAX_TURNS:] if str(t.get("content") or "").strip()]
    return "\n\n".join([
        f"WORKFLOW: {definition.name}\n{definition.description or ''}".strip(),
        "INPUTS:\n" + json.dumps([_described(f) for f in readable_fields(definition)],
                                 ensure_ascii=False, indent=1, default=str),
        "CURRENT VALUES:\n" + json.dumps({k: _shorten(v) for k, v in current.items()},
                                         ensure_ascii=False, default=str),
        f"ASKED: {asked or '(nothing in particular)'}",
        "CONVERSATION SO FAR:\n" + ("\n".join(turns) or "(none)"),
        "LATEST MESSAGE:\n" + (message or "(only the attached file)"),
    ])


# ── Values ──────────────────────────────────────────────────────────────────


def _number(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = re.sub(r"[\s,_$£€₹%]", "", value)
    try:
        n = float(text)
    except ValueError:
        return value
    if n != n or n in (float("inf"), float("-inf")):
        return value
    return int(n) if n.is_integer() and not re.search(r"[.eE]", text) else n


def coerce(field: dict, value: Any) -> Any:
    """``value`` as the input's type when it plainly is one; otherwise unchanged,
    for the check to refuse."""
    options = field.get("enum")
    if isinstance(options, list) and options:
        said = str(value).strip().lower()
        return next((o for o in options if str(o).strip().lower() == said), value)
    kind = schema.normalise_type(field.get("type"))
    if kind in ("number", "integer"):
        n = _number(value)
        return int(n) if kind == "integer" and isinstance(n, float) and n.is_integer() else n
    if kind == "boolean" and not isinstance(value, bool):
        said = str(value).strip().lower()
        return True if said in _TRUE else False if said in _FALSE else value
    if kind == "string" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if kind in ("object", "array") and isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            if kind == "array" and str(field.get("items") or "") in ("string", "number", "integer"):
                value = [p.strip() for p in re.split(r"[\n,;]", value) if p.strip()]
    if kind == "array" and isinstance(value, list) and str(field.get("items") or "") in ("number", "integer"):
        return [_number(v) for v in value]
    return value


def accept(definition, values: dict, message: str = "") -> tuple[dict, dict]:
    """``(accepted, problems)`` — each value converted and held to the run's own check."""
    fields = {f["name"]: f for f in readable_fields(definition)}
    accepted, problems = {}, {}
    for name, value in (values or {}).items():
        field = fields.get(name)
        if field is None or schema.is_file_field(field) or value is None or value == "":
            continue
        if value == WHOLE_MESSAGE:
            value = message.strip()
        elif value == EXAMPLE:
            value = field.get("example") if field.get("example") is not None else field.get("default")
            if value is None:
                problems[name] = "This input has no example value."
                continue
        value = coerce(field, value)
        found = run_input.check_value(field, value)
        if found:
            problems[name] = "; ".join(found)
        else:
            accepted[name] = value
    return accepted, problems


def _plain_answer(definition, asked: Optional[str], message: str) -> dict:
    """The message as the value of the input just asked for — used when the model
    is unavailable, so a plain answer still counts."""
    field = next((f for f in readable_fields(definition) if f["name"] == asked), None)
    if field is None or not message.strip() or schema.is_file_field(field):
        return {}
    return {asked: message.strip()}


# ── Reading a message ───────────────────────────────────────────────────────


async def _ask(client, model: Optional[str], prompt: str, attachments: list[dict]) -> dict:
    from app.services import chat_service
    from app.services.workflow_engine.output_contracts import extract_json_object

    content: Any = prompt
    if attachments:
        content = [{"type": "text", "text": prompt}] + [{**a, "type": "attachment"} for a in attachments]
    system = _SYSTEM.format(today=date.today().strftime("%A %Y-%m-%d"), message=WHOLE_MESSAGE, example=EXAMPLE)
    result = await chat_service.chat_completion(client, {
        "model": model, "temperature": 0, "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
    })
    text = result["choices"][0]["message"]["content"]
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = extract_json_object(text, ["intent", "values", "reply"])
    if not isinstance(parsed, dict):
        raise ValueError("the model's answer was not a JSON object")
    return parsed


async def read_message(client, definition, *, message: str = "", current: Optional[dict] = None,
                       asked: Optional[str] = None, history: Optional[list[dict]] = None,
                       attachments: Optional[list[dict]] = None, model: Optional[str] = None) -> dict:
    """What one chat message gives the workflow.

    ``values`` are the inputs it sets (already checked), ``problems`` the ones it
    tried to set with a value the run would refuse, ``clear`` the ones to empty.
    ``model_error`` is set when the model could not be used; a plain answer to
    the input just asked for is then still read.
    """
    current = current or {}
    error = None
    try:
        parsed = await _ask(client, model,
                            _prompt(definition, message, current, asked, history or []), attachments or [])
    except Exception as e:  # noqa: BLE001 — the chat goes on without the model
        logger.warning("Reading inputs of '%s' from chat failed: %s", definition.name, e)
        error = str(e)[:400]
        parsed = {"intent": "provide", "values": _plain_answer(definition, asked, message)}

    raw = parsed.get("values")
    values, problems = accept(definition, raw if isinstance(raw, dict) else {}, message)
    names = {f["name"] for f in readable_fields(definition)}
    clear = parsed.get("clear")
    clear = [n for n in clear if n in names and n not in values] if isinstance(clear, list) else []

    intent = str(parsed.get("intent") or "").lower()
    if intent not in INTENTS:
        intent = "provide"
    if intent == "run" and (not _RUN_WORDS.search(message) or _NEGATED.search(message)):
        intent = "provide"
    reply = parsed.get("reply")
    return {"intent": intent, "values": values, "problems": problems, "clear": clear,
            "reply": reply.strip() if isinstance(reply, str) else "", "model_error": error}
