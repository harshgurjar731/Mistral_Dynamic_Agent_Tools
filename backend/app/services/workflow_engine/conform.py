"""
Conform a step's arguments to the tool's input schema — at every depth.

A tool step's arguments are earlier steps' outputs, and those outputs are often
written by a language model. The model gets the content right and the shape
wrong in a handful of recurring ways:

    {"Aisha": {"high": ["Ship mockups"], "low": []}}   where a list was declared
    {"items": [...]}                                   a list behind one key
    "High"                                             for the enum value "high"
    "250,000"                                          for a number
    {"text": "..."}                                    for a plain string

Activities validate their inputs strictly, so each of these failed the run with
a 422 — and since the argument resolver only shaped *top-level* parameters, any
mismatch nested inside an object (``summary.action_items``) always got through
to the tool and failed there.

``conform`` walks the value and the JSON schema together and reshapes only what
does not already match: a value that is valid is returned untouched. Nothing is
invented — a grouped object becomes a list of its own items, and the group keys
are kept by writing them into the item field they name (an ``owner`` or a
``priority``) or, for plain-string items, as a label on the text.
"""

from __future__ import annotations

import json
from typing import Any, Optional

#: Item fields that hold an item's text, best first.
_TEXT_HINTS = ("description", "task", "text", "action", "item", "title", "content",
               "summary", "detail", "statement", "note", "value", "name")
#: Item fields a group key can name, best first.
_GROUP_HINTS = ("owner", "assignee", "assigned", "responsible", "person", "who", "member",
                "category", "group", "section", "type", "kind", "priority", "severity",
                "urgency", "status", "level", "label", "key")
_RANK_WORDS = {"critical", "urgent", "high", "medium", "moderate", "normal", "low", "minor",
               "major", "p0", "p1", "p2", "p3", "p4"}
_RANK_FIELDS = ("priority", "severity", "urgency", "importance", "level")
_TRUE = {"true", "yes", "y", "1", "on"}
_FALSE = {"false", "no", "n", "0", "off"}


def conform_arguments(arguments: dict, parameters: Optional[dict]) -> tuple[dict, list[str]]:
    """``arguments`` reshaped to the tool's ``parameters`` schema, and what changed."""
    props = (parameters or {}).get("properties")
    if not isinstance(props, dict) or not isinstance(arguments, dict):
        return arguments, []
    notes: list[str] = []
    out = {}
    for key, value in drop_optional_nulls(arguments, parameters, notes, "").items():
        schema = props.get(key)
        out[key] = conform(value, schema, notes, key) if isinstance(schema, dict) else value
    return out, notes


def drop_optional_nulls(value: dict, schema: Any, notes: Optional[list] = None, path: str = "") -> dict:
    """``value`` without the optional fields that are null where null is not allowed.

    "No email" arrives as ``"email": null`` — from a run form's empty field, an
    upstream model, or a worked example — while the schema says ``email`` is an
    optional *string*. An activity validates strictly and refused the whole call
    ("None is not of type 'string'"). Absent is what null means for an optional
    field, so the key is left out. A required field is never touched.
    """
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict) or not isinstance(value, dict):
        return value
    required = set(schema.get("required") or [])
    out = {}
    for key, item in value.items():
        prop = props.get(key)
        if (item is None and isinstance(prop, dict) and key not in required
                and _types(prop) and "null" not in _types(prop)
                and not (prop.get("anyOf") or prop.get("oneOf"))):
            if notes is not None:
                notes.append(f"{path + '.' if path else ''}{key}: null left out (the field is optional)")
            continue
        out[key] = item
    return out


def conform(value: Any, schema: Any, notes: Optional[list] = None, path: str = "") -> Any:
    """``value`` reshaped to ``schema`` where it does not already match it."""
    notes = notes if notes is not None else []
    if not isinstance(schema, dict) or value is None:
        return value

    branches = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(branches, list) and "type" not in schema:
        for branch in branches:
            if isinstance(branch, dict) and _matches(value, _types(branch)):
                return conform(value, branch, notes, path)
        return value

    types = _types(schema)
    if not types:
        return value
    if not _matches(value, types):
        target = next((t for t in types if t != "null"), None)
        reshaped = _reshape(value, target, schema, notes, path)
        if not _matches(reshaped, types):
            return value  # nothing safe to do; the tool reports the mismatch
        value = reshaped
    return _descend(value, schema, notes, path)


def drop_optional_nulls_deep(value: Any, schema: Any) -> Any:
    """:func:`drop_optional_nulls` at every depth of a record or a list of records."""
    if isinstance(value, dict) and isinstance(schema, dict):
        value = drop_optional_nulls(value, schema)
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        return {k: drop_optional_nulls_deep(v, props.get(k)) for k, v in value.items()}
    if isinstance(value, list) and isinstance(schema, dict) and isinstance(schema.get("items"), dict):
        return [drop_optional_nulls_deep(v, schema["items"]) for v in value]
    return value


def fill_absent_nulls(value: Any, schema: Any, notes: Optional[list] = None, path: str = "") -> Any:
    """``value`` with the required nested fields it lacks set to null, where null is allowed.

    "No reason code" is an absent key from one step and a required, nullable
    field to the next: a validation step returned ``{"passed": true}`` and the
    step after it refused the record for want of ``reject_reason_code``. Absent
    is what null means there. A field that does not allow null is never filled,
    nor is one of a record an earlier step rejected (its reason is then truly
    missing), nor a top-level argument, whose absence is a wiring fault.
    """
    notes = notes if notes is not None else []
    if not isinstance(schema, dict):
        return value
    branches = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(branches, list) and "type" not in schema:
        branch = next((b for b in branches if isinstance(b, dict) and _matches(value, _types(b))), None)
        return fill_absent_nulls(value, branch, notes, path) if branch else value
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [fill_absent_nulls(v, schema["items"], notes, f"{path}[{i}]") for i, v in enumerate(value)]
    props = schema.get("properties")
    if not isinstance(value, dict) or not isinstance(props, dict):
        return value
    out = {k: fill_absent_nulls(v, props.get(k), notes, f"{path}.{k}" if path else k)
           for k, v in value.items()}
    if path and not _marked_rejected(value):
        for name in _missing_required(value, schema):
            if _allows_null(props.get(name)):
                out[name] = None
                notes.append(f"{path}: '{name}' was absent, passed as null")
    return out


def _allows_null(schema: Any) -> bool:
    if not isinstance(schema, dict):
        return False
    enum = schema.get("enum")
    if isinstance(enum, list) and None not in enum:
        return False
    branches = schema.get("anyOf") or schema.get("oneOf")
    if isinstance(branches, list) and "type" not in schema:
        return any(_allows_null(b) for b in branches)
    return "null" in _types(schema)


# ── Matching ──────────────────────────────────────────────────────────────


def _types(schema: dict) -> list[str]:
    t = schema.get("type")
    if isinstance(t, str):
        return [t]
    if isinstance(t, list):
        return [x for x in t if isinstance(x, str)]
    if isinstance(schema.get("properties"), dict):
        return ["object"]
    if "items" in schema:
        return ["array"]
    return []


def _is(value: Any, t: str) -> bool:
    if t == "object":
        return isinstance(value, dict)
    if t == "array":
        return isinstance(value, list)
    if t == "string":
        return isinstance(value, str)
    if t == "boolean":
        return isinstance(value, bool)
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "null":
        return value is None
    return True


def _matches(value: Any, types: list[str]) -> bool:
    return not types or any(_is(value, t) for t in types)


def _descend(value: Any, schema: dict, notes: list, path: str) -> Any:
    if isinstance(value, dict):
        props = schema.get("properties")
        if isinstance(props, dict):
            value = _lift_required(value, schema, notes, path)
            value = drop_optional_nulls(value, schema, notes, path)
            return {k: conform(v, props[k], notes, f"{path}.{k}") if isinstance(props.get(k), dict) else v
                    for k, v in value.items()}
        return value
    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            conformed = [conform(v, items, notes, f"{path}[{i}]") for i, v in enumerate(value)]
            return _drop_rejected(conformed, items, notes, path)
        return value
    if isinstance(value, str):
        enum = schema.get("enum")
        if isinstance(enum, list) and value not in enum:
            match = next((e for e in enum if isinstance(e, str)
                          and e.strip().lower() == value.strip().lower()), None)
            if match is not None:
                notes.append(f"{path}: '{value}' read as the allowed value '{match}'")
                return match
    return value


# ── Missing required fields ───────────────────────────────────────────────

_VALID_FLAGS = ("valid", "isvalid", "passed", "ok", "validated", "eligible", "accepted")
_STATUS_KEYS = ("status", "validationstatus", "validation", "result", "outcome", "state")
_REJECTED = {"invalid", "rejected", "failed", "fail", "error", "excluded", "skipped", "incomplete"}
_ERROR_KEYS = ("errors", "validationerrors", "issues", "problems", "missingfields",
               "rejectionreason", "error")


def _missing_required(value: dict, schema: dict) -> list[str]:
    required = schema.get("required") or []
    return [r for r in required if isinstance(r, str) and r not in value]


def _lift_required(value: dict, schema: dict, notes: list, path: str) -> dict:
    """Recover a required field present under another spelling or one level down.

    ``subjectMarks`` / ``"Subject Marks"`` for ``subject_marks``, or a record
    wrapped as ``{"student": {..., "subject_marks": ...}}``. Only an
    unambiguous match counts; nothing is filled in that the value lacks.
    """
    from app.services.workflow_engine.output_contracts import MISSING, find_field

    missing = _missing_required(value, schema)
    if not missing:
        return value
    props = schema.get("properties") or {}
    out = dict(value)
    for name in missing:
        found = find_field(out, name)
        if found is MISSING:
            continue
        # Drop a top-level alias so the record does not carry the value twice,
        # unless the alias is itself a declared property.
        alias = next((k for k in out if k != name and _norm_key(k) == _norm_key(name)), None)
        if alias is not None and alias not in props:
            out.pop(alias)
        out[name] = found
        notes.append(f"{path}: '{name}' taken from "
                     + (f"'{alias}'" if alias is not None else "a nested field of the same name"))
    return out


def _norm_key(key: Any) -> str:
    return "".join(ch for ch in str(key).lower() if ch.isalnum())


def _marked_rejected(record: dict) -> bool:
    """Whether an earlier step explicitly marked this record as not usable."""
    for k, v in record.items():
        key = _norm_key(k)
        if key in _VALID_FLAGS or key.startswith("is") and key[2:] in _VALID_FLAGS:
            if v is False or (isinstance(v, str) and v.strip().lower() in ("false", "no")):
                return True
        if key in _STATUS_KEYS and isinstance(v, str) and v.strip().lower() in _REJECTED:
            return True
        if key in _ERROR_KEYS and v not in (None, "", [], {}, False):
            return True
    return False


def _drop_rejected(items_value: list, items: dict, notes: list, path: str) -> list:
    """Leave out records an earlier step rejected, when they lack required fields.

    A validation step that keeps its rejects in the list — ``{"student_id":
    "S5", "is_valid": false, "errors": ["no marks"]}`` — hands the next tool a
    record it cannot use. Only records that are both explicitly rejected *and*
    missing a required field are dropped; any other incomplete record is left
    for the tool to refuse, so data is never silently lost.
    """
    if not (items.get("required") and any(isinstance(v, dict) for v in items_value)):
        return items_value
    kept, dropped = [], []
    for i, v in enumerate(items_value):
        if isinstance(v, dict) and _missing_required(v, items) and _marked_rejected(v):
            dropped.append(i)
        else:
            kept.append(v)
    if dropped and kept:
        notes.append(f"{path}: left out {len(dropped)} record(s) an earlier step marked invalid "
                     f"(index {', '.join(map(str, dropped))})")
        return kept
    return items_value  # all rejected: nothing to compute on, let the tool say so


def argument_problem(arguments: dict, parameters: Optional[dict]) -> str:
    """Where ``arguments`` break the schema, with the offending value; '' if valid."""
    if not isinstance(parameters, dict) or not parameters.get("properties"):
        return ""
    try:
        import jsonschema

        error = jsonschema.exceptions.best_match(
            jsonschema.Draft202012Validator({**parameters, "type": "object"}).iter_errors(arguments))
    except Exception:  # noqa: BLE001 — no jsonschema or an unreadable schema
        return ""
    if error is None:
        return ""
    where = "/".join(str(p) for p in error.absolute_path) or "arguments"
    shown = json.dumps(error.instance, default=str)
    if len(shown) > 400:
        shown = shown[:400] + "…"
    return f"{where}: {error.message}. The value it got: {shown}"


def argument_problems(arguments: dict, parameters: Optional[dict], limit: int = 8) -> list[str]:
    """Every place ``arguments`` break the schema (up to ``limit``); [] if valid or unknown.

    Checked before the activity is called, with the same validator the tool
    service uses, so one failed step names every mismatch at once — the
    missing nested field and the wrong type — instead of the first 422.
    """
    if not isinstance(parameters, dict) or not parameters.get("properties"):
        return []
    try:
        import jsonschema

        validator = jsonschema.Draft202012Validator({**parameters, "type": "object"})
        errors = sorted(validator.iter_errors(arguments), key=lambda e: list(e.absolute_path))
    except Exception:  # noqa: BLE001 — no jsonschema or an unreadable schema
        return []
    out = []
    for error in errors[:limit]:
        where = "/".join(str(p) for p in error.absolute_path) or "arguments"
        shown = json.dumps(error.instance, default=str)
        if len(shown) > 160:
            shown = shown[:160] + "…"
        out.append(f"{where}: {error.message} (got {shown})")
    if len(errors) > limit:
        out.append(f"…and {len(errors) - limit} more")
    return out


# ── Reshaping ─────────────────────────────────────────────────────────────


def _parse(text: str) -> Any:
    t = text.strip()
    if t[:1] in ("{", "["):
        try:
            return json.loads(t)
        except ValueError:
            pass
    return text


def _reshape(value: Any, target: Optional[str], schema: dict, notes: list, path: str) -> Any:
    if isinstance(value, str) and target in ("object", "array"):
        parsed = _parse(value)
        if _is(parsed, target):
            return parsed
        value = parsed

    if target == "array":
        items = schema.get("items") if isinstance(schema.get("items"), dict) else {}
        if isinstance(value, dict):
            return _to_array(value, items, notes, path)
        if value is not None and _matches(value, _types(items)):
            notes.append(f"{path}: single value wrapped in a list")
            return [value]
        return value

    if target == "object":
        if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
            notes.append(f"{path}: one-item list unwrapped to its object")
            return value[0]
        return value

    if target == "string":
        if isinstance(value, dict) and len(value) == 1 and isinstance(next(iter(value.values())), str):
            return next(iter(value.values()))
        if isinstance(value, (dict, list, bool)):
            return json.dumps(value)
        if isinstance(value, (int, float)):
            return str(value)
        return value

    if target in ("number", "integer"):
        v = value
        if isinstance(v, dict) and len(v) == 1:
            v = next(iter(v.values()))
        if isinstance(v, str):
            cleaned = v.strip().replace(",", "").lstrip("$£€¥₹").strip()
            try:
                v = float(cleaned)
            except ValueError:
                return value
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            if target == "integer":
                return int(v) if float(v).is_integer() else value
            return v
        return value

    if target == "boolean":
        v = value
        if isinstance(v, dict) and len(v) == 1:
            v = next(iter(v.values()))
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.strip().lower() in _TRUE | _FALSE:
            return v.strip().lower() in _TRUE
        if isinstance(v, (int, float)) and v in (0, 1):
            return bool(v)
        return value

    return value


def _to_array(value: dict, items: dict, notes: list, path: str) -> Any:
    """A list built from an object that stands where a list was declared."""
    # {"action_items": [...]} — the list behind one key.
    if len(value) == 1 and isinstance(next(iter(value.values())), list):
        notes.append(f"{path}: list taken from its single key '{next(iter(value))}'")
        return next(iter(value.values()))

    if not _is_group(value):
        # One record where a list of records was declared.
        if _matches(value, _types(items)):
            notes.append(f"{path}: single object wrapped in a list")
            return [value]
        return value

    # A grouped object: {"Aisha": {"high": [...], "low": []}, ...}.
    item_props = items.get("properties") if isinstance(items.get("properties"), dict) else {}
    item_is_object = "object" in _types(items) or bool(item_props)
    keys_by_depth: list[set] = []
    _collect_keys(value, 0, keys_by_depth)

    fields: list[tuple[Optional[str], dict]] = []  # per depth: (field, canonical spellings)
    taken: set = set()
    for keys in keys_by_depth:
        field, canon = _group_field(keys, item_props, taken) if item_is_object else (None, {})
        if field:
            taken.add(field)
        fields.append((field, canon))
    text_field = _text_field(item_props, items.get("required") or [], taken) if item_is_object else None

    out: list = []
    _flatten(value, [], fields, text_field, item_is_object, out)

    kept = [f for f, _ in fields if f]
    how = f"group keys kept as {', '.join(kept)}" if kept else (
        "group keys kept as labels" if not item_is_object else "group keys had no field to go in")
    notes.append(f"{path}: grouped object flattened into a list of {len(out)} ({how})")
    return out


def _is_group(value: Any) -> bool:
    """An object whose every value is a list or, recursively, another group."""
    return (isinstance(value, dict) and bool(value)
            and all(isinstance(v, list) or _is_group(v) for v in value.values()))


def _collect_keys(value: dict, depth: int, out: list) -> None:
    while len(out) <= depth:
        out.append(set())
    for k, v in value.items():
        out[depth].add(str(k))
        if isinstance(v, dict):
            _collect_keys(v, depth + 1, out)


def _string_props(props: dict) -> list[str]:
    return [k for k, d in props.items()
            if isinstance(d, dict) and ("string" in _types(d) or not _types(d))]


def _rank(name: str, hints: tuple) -> int:
    lowered = name.lower()
    return next((i for i, h in enumerate(hints) if h in lowered), len(hints))


def _group_field(keys: set, props: dict, taken: set) -> tuple[Optional[str], dict]:
    lowered = {k.strip().lower() for k in keys}
    # A field whose enum lists every key: unambiguous.
    for name, d in props.items():
        enum = d.get("enum") if isinstance(d, dict) else None
        if name in taken or not isinstance(enum, list):
            continue
        spelled = {str(e).strip().lower(): e for e in enum}
        if lowered <= set(spelled):
            return name, {k: spelled[k.strip().lower()] for k in keys}
    candidates = [n for n in _string_props(props)
                  if n not in taken and not (isinstance(props[n], dict) and props[n].get("enum"))]
    if lowered <= _RANK_WORDS:
        ranked = [n for n in candidates if _rank(n, _RANK_FIELDS) < len(_RANK_FIELDS)]
        if ranked:
            return min(ranked, key=lambda n: _rank(n, _RANK_FIELDS)), {}
    candidates = [n for n in candidates if _rank(n, _RANK_FIELDS) == len(_RANK_FIELDS)
                  and _rank(n, _GROUP_HINTS) < len(_GROUP_HINTS)]
    if candidates:
        return min(candidates, key=lambda n: _rank(n, _GROUP_HINTS)), {}
    return None, {}


def _text_field(props: dict, required: list, taken: set) -> Optional[str]:
    names = [n for n in _string_props(props) if n not in taken
             and not (isinstance(props[n], dict) and props[n].get("enum"))]
    if not names:
        return None
    return min(names, key=lambda n: (_rank(n, _TEXT_HINTS), n not in required))


def _flatten(value: dict, labels: list, fields: list, text_field: Optional[str],
             item_is_object: bool, out: list) -> None:
    for key, child in value.items():
        trail = [*labels, str(key)]
        if isinstance(child, dict):
            _flatten(child, trail, fields, text_field, item_is_object, out)
            continue
        for leaf in child:
            out.append(_item(leaf, trail, fields, text_field, item_is_object))


def _item(leaf: Any, trail: list, fields: list, text_field: Optional[str], item_is_object: bool) -> Any:
    if not item_is_object:
        if isinstance(leaf, str) and trail:
            return f"[{' / '.join(trail)}] {leaf}"
        return leaf
    if isinstance(leaf, dict):
        record = dict(leaf)
    elif text_field:
        record = {text_field: leaf}
    else:
        return leaf
    for depth, key in enumerate(trail):
        field, canon = fields[depth] if depth < len(fields) else (None, {})
        if field:
            record.setdefault(field, canon.get(key, key))
    return record
