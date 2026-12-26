"""
Run inputs in the data contract: their real types, and only what a person supplies.

The contract knew one kind of run input, an object, so a document the person uploads
became an object with a text field, and nothing said that existing customers, a
watchlist or the next record number are read or worked out by a step. Here a run-input
record keeps how it is collected (``record["input"]``: a file, a date-time, a number…),
is held to the list of inputs in the request when there is one, and a value that comes
from the database is sent back to be read there.
"""

from __future__ import annotations

from typing import Any, Optional

from app.workflow_inputs import schema as base
from app.workflow_inputs.listed import looks_up

RUN_INPUT = "run_input"

#: Describes the uploaded files (name, type, text of each): a record any step may read.
DOCUMENTS = base.DOCUMENTS_VARIABLE

_SCALARS = {"string", "number", "integer", "boolean"}
_JSON_FORMAT = {"datetime": "date-time", "date": "date"}
_FORM_FORMAT = {v: k for k, v in _JSON_FORMAT.items()}


def _type_of(schema: Any) -> str:
    t = (schema or {}).get("type") if isinstance(schema, dict) else None
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    return str(t or "object")


def documents_schema(files: list[str]) -> dict:
    """The schema of ``run_documents`` for a run with these file inputs."""
    one = {"type": "object", "properties": {
        "file_name": {"type": "string", "description": "Name of the uploaded file"},
        "mime": {"type": "string", "description": "Media type of the file"},
        "text": {"type": "string", "description": "The file's full text"}},
        "required": ["file_name", "mime", "text"]}
    return {"type": "object", "required": list(files), "properties": {
        name: {"type": "object", "description": f"The files given as {name}",
               "properties": {
                   "file_name": {"type": "string", "description": "Name of the file (the first, when several)"},
                   "files": {"type": "array", "description": "One entry per file, in order", "items": one}},
               "required": ["file_name", "files"]}
        for name in files}}


def settle(records: dict[str, dict], listed: dict[str, dict]) -> None:
    """Give every run-input record its real type, in place; the request's list wins."""
    for name, rec in records.items():
        if rec.get("origin") != RUN_INPUT or name == DOCUMENTS:
            continue
        said = {k: v for k, v in (rec.get("input") or {}).items() if v is not None} \
            if isinstance(rec.get("input"), dict) else {}
        schema = rec.get("schema") if isinstance(rec.get("schema"), dict) else {}
        want = listed.get(name) or {}
        kind = want.get("type") or base.normalise_type(said.get("type") or _type_of(schema))
        if kind not in base.INPUT_TYPES:
            kind = _type_of(schema)
        rec["description"] = rec.get("description") or want.get("description") or ""
        words = rec["description"] or name.replace("_", " ")
        field: dict[str, Any] = {"type": kind, "required": bool(want.get("required", said.get("required", True)))}
        if kind == "file":
            source = want or said
            for key in ("accept", "multiple", "max_files", "max_size_mb"):
                if source.get(key) is not None:
                    field[key] = source[key]
            rec["schema"] = {"type": "string", "description": f"{words} (the documents' full text)"}
        elif kind in _SCALARS:
            form = want.get("format") or _FORM_FORMAT.get(str(schema.get("format"))) or said.get("format")
            if form:
                field["format"] = form
            keep = {k: v for k, v in schema.items()
                    if k in ("enum", "minimum", "maximum") and _type_of(schema) == kind}
            rec["schema"] = {"type": kind, "description": schema.get("description") or words, **keep}
            if form in _JSON_FORMAT:
                rec["schema"]["format"] = _JSON_FORMAT[form]
        rec["input"] = field


def add_documents(records: dict[str, dict], bindings: dict[str, dict]) -> None:
    """Define ``run_documents`` when a step reads it and the run has documents."""
    files = [n for n, r in records.items()
             if r.get("origin") == RUN_INPUT and (r.get("input") or {}).get("type") == "file"]
    readers = [b for b in bindings.values() if DOCUMENTS in (b.get("consumes") or [])]
    records.pop(DOCUMENTS, None)
    if not readers:
        return
    if not files:
        for b in readers:
            b["consumes"] = [r for r in b["consumes"] if r != DOCUMENTS]
        return
    records[DOCUMENTS] = {"description": "The uploaded files: name, type and text of each",
                          "origin": RUN_INPUT, "schema": documents_schema(files)}


def _asked(records: dict[str, dict]) -> list[str]:
    return [n for n, r in records.items() if r.get("origin") == RUN_INPUT and n != DOCUMENTS]


def unlisted(contract: Optional[dict], listed: dict[str, dict]) -> list[str]:
    """Run inputs the request's own list does not have; [] when it has no list."""
    return [n for n in _asked((contract or {}).get("records") or {}) if n not in listed] if listed else []


def problems(contract: dict, listed: dict[str, dict], tables: dict, request: str) -> list[str]:
    """Run inputs a person cannot supply, or the request lists and no step reads."""
    records = contract.get("records") or {}
    out = []
    extra = unlisted(contract, listed)
    for name in extra:
        out.append(f"'{name}' is a run input, but the request lists exactly these: {', '.join(listed)}. "
                   f"Make it (or each of its values) part of the record of the step that reads it from the "
                   f"database or works it out; a new number or key is made by a step from what was read")
    for name, field in listed.items():
        rec = records.get(name)
        if rec is None:
            out.append(f"the request lists the run input '{name}', but there is no record of that name — add it "
                       f"with origin run_input, consumed by the step that reads it")
        elif rec.get("origin") != RUN_INPUT:
            out.append(f"the request lists '{name}' as a run input, but its origin is '{rec.get('origin')}'")
        elif field.get("type") in ("object", "array") and _type_of(rec.get("schema")) != field["type"]:
            out.append(f"the request says '{name}' is {field['type']}, but its schema is "
                       f"{_type_of(rec.get('schema'))}")
    if tables:
        said = str(request or "").lower()
        for name in _asked(records):
            fields = ((records[name].get("schema") or {}).get("properties") or {})
            for path, word in [(name, name)] + [(f"{name}.{f}", f) for f in fields]:
                if looks_up(word) and word.lower() not in said and name not in extra:
                    out.append(f"'{path}' is asked of the person running the workflow, but it names stored data — "
                               f"have the step that reads the database return it, or a step work it out")
    return out


def form_field(name: str, rec: dict) -> dict:
    """The run-form field of one run-input record."""
    given = rec.get("input") if isinstance(rec.get("input"), dict) else {}
    kind = given.get("type") or "object"
    field = {"name": name, "type": kind, "required": bool(given.get("required", True)),
             "label": name.replace("_", " ").capitalize(),
             "description": rec.get("description") or f"The {name.replace('_', ' ')}."}
    if kind in ("object", "array"):
        field["schema"] = rec["schema"]
    for key in ("format", "accept", "multiple", "max_files", "max_size_mb"):
        if given.get(key) is not None:
            field[key] = given[key]
    if kind in _SCALARS and (rec.get("schema") or {}).get("enum"):
        field["enum"] = rec["schema"]["enum"]
    return field


def hold_types(fields: list[dict], settled: list[dict]) -> list[dict]:
    """``fields`` with what the contract settled put back: a later layer may describe an
    input better, but not turn a document into text or add one of its own."""
    by_name = {f["name"]: f for f in settled}
    out = []
    for field in fields:
        fixed = by_name.get(field.get("name"))
        if fixed:
            field = {**field, **{k: fixed[k] for k in ("type", "required", "accept", "multiple", "max_files")
                                 if k in fixed}}
            if fixed["type"] == "file":
                field = base.normalise_file_field({k: v for k, v in field.items() if k not in ("schema", "example")})
            elif "format" in fixed:
                field["format"] = fixed["format"]
        out.append(field)
    return out
