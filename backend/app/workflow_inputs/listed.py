"""
The run inputs a request lists, read from its own words.

A request often says exactly what the run form asks for::

    INPUTS (run form)
    - setup_request: file, required, multiple, accepts image, pdf. The set-up request.
    - processed_at: datetime, required. The moment treated as "now".

The plan of o2c_customer_onboarding ignored such a list: its form asked the person to
type the existing customers, the watchlist and the next record numbers, all of which
the request says are read from the database. A list like this is therefore read here,
without a model, and the data contract is held to it: these inputs, these types, no
others.
"""

from __future__ import annotations

import re
from typing import Any

from app.workflow_inputs import schema as base

_HEADER = re.compile(
    r"^[\s#*_>]*(?:\d+[.)]\s*)?(?:the\s+)?(?:(?:run|workflow|form|run[\s-]form)\s+)?inputs?\b"
    r"\s*(?:\([^)\n]*\))?\s*[*_]*\s*:?\s*[*_]*\s*$", re.IGNORECASE)
_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+[`*_]*([a-z][a-z0-9_]{1,60})[`*_]*\s*(?::|—|–|-|\()\s*(.*)$")
_TYPES = {
    "file": "file", "files": "file", "document": "file", "documents": "file", "upload": "file",
    "object": "object", "json": "object", "record": "object",
    "list": "array", "array": "array",
    "string": "string", "text": "string", "date": "string", "datetime": "string", "timestamp": "string",
    "number": "number", "decimal": "number", "amount": "number",
    "integer": "integer", "int": "integer", "boolean": "boolean", "bool": "boolean",
}
_FORMATS = {"date": "date", "datetime": "datetime", "timestamp": "datetime"}


def _field(name: str, text: str) -> dict:
    """One listed input: ``type`` is None when the line does not begin with one."""
    head, _, description = text.partition(". ")
    words = [w.strip().lower() for w in re.split(r"[,;()]", head)]
    first = re.split(r"\s+", words[0])[0].rstrip(".:") if words and words[0] else ""
    kind = _TYPES.get(first)
    field: dict[str, Any] = {
        "name": name, "type": kind, "required": not re.search(r"\boptional\b|\bnot required\b", head, re.I),
        "description": (description if kind else text).strip() or f"The {name.replace('_', ' ')}.",
    }
    if first in _FORMATS:
        field["format"] = _FORMATS[first]
    if kind == "file":
        accepts = re.search(r"\baccepts?\b(.*)$", head, re.IGNORECASE)
        named = re.findall(r"[a-z]+", accepts.group(1).lower()) if accepts else []
        groups = [g for g in dict.fromkeys(named) if g in base.ACCEPT_GROUPS]
        if groups:
            field["accept"] = groups
        field["multiple"] = bool(re.search(r"\bmultiple\b", head, re.IGNORECASE)) or first in ("files", "documents")
    return field


def listed_inputs(request: str) -> dict[str, dict]:
    """``{name: {"name", "type", "required", "description", …}}`` of the request's list
    of run inputs, in order; {} when it has none."""
    lines = str(request or "").splitlines()
    for i, line in enumerate(lines):
        if not _HEADER.match(line):
            continue
        found: dict[str, list[str]] = {}
        current = None
        for text in lines[i + 1:]:
            item = _ITEM.match(text)
            if item and base.valid_name(item.group(1)):
                current = item.group(1)
                found.setdefault(current, []).append(item.group(2).strip())
            elif not text.strip():
                continue
            elif current and text[:1].isspace() and not re.match(r"^\s*(?:[-*•]|\d+[.)])\s", text):
                found[current].append(text.strip())     # the item goes on
            else:
                break
        if found:
            return {name: _field(name, " ".join(parts)) for name, parts in found.items()}
    return {}


#: Names of what a workflow looks up or numbers itself, never typed by a person.
_LOOKED_UP = re.compile(r"^(existing|highest|staged|next|latest|last|current_max|max)_|"
                        r"_(already_exist(s|ing)?|in_database|from_database)$")


def looks_up(name: str) -> bool:
    """Whether an input's name says its value comes from stored data."""
    return bool(_LOOKED_UP.search(name or ""))
