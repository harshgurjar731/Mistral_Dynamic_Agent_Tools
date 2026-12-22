"""
Recordings (design §4.8, §10.2): record a real call once, replay it in tests.

* ``record`` mode runs the call live — a read, or a write on a connection that
  is not production — and stores the request's canonical form and the
  redacted envelope under the call's ``recording_set``.
* ``replay`` mode looks the request up and returns the stored envelope with
  provenance ``replay``. It needs no credential and never reaches the system;
  a request with no recording is ``replay_miss``, never a guess.

The request key is the adapter's canonical request (method, rendered path,
sorted query, body for HTTP; statement and parameters for SQL) — no headers,
no credentials. An operation may narrow it: ``definition.match_on`` lists the
canonical fields that identify a request, ``definition.match_ignore`` lists
dotted paths to drop (a timestamp in the body).

:func:`infer_schema` derives a JSON Schema from recorded responses, for an
operation registered by example with no output schema.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import uuid
from typing import Any, Optional

from app.database import SessionLocal
from app.gateway.models import GatewayRecording

logger = logging.getLogger(__name__)


def _drop(data: Any, path: list[str]) -> None:
    if not path or not isinstance(data, dict):
        return
    if len(path) == 1:
        data.pop(path[0], None)
    else:
        _drop(data.get(path[0]), path[1:])


def canonical(adapter, op, args: dict) -> dict:
    request = copy.deepcopy(adapter.canonical_request(op, args))
    d = op.definition or {}
    match_on = d.get("match_on")
    if isinstance(match_on, list) and match_on:
        request = {k: request.get(k) for k in match_on}
    for path in d.get("match_ignore") or []:
        _drop(request, str(path).split("."))
    return request


def digest(request: dict) -> str:
    return hashlib.sha256(json.dumps(request, sort_keys=True, default=str).encode()).hexdigest()


def find(recording_set: str, op, adapter, args: dict) -> Optional[dict]:
    """The recorded envelope for this request, or None."""
    key = digest(canonical(adapter, op, args))
    db = SessionLocal()
    try:
        row = (db.query(GatewayRecording)
               .filter(GatewayRecording.recording_set == recording_set, GatewayRecording.op_ref == op.ref,
                       GatewayRecording.request_digest == key).first())
        return json.loads(row.envelope) if row is not None else None
    finally:
        db.close()


def save(recording_set: str, op, adapter, args: dict, envelope: dict, *, source: str = "recorded") -> str:
    """Store (or replace) a recording. ``envelope`` must already be scrubbed of secrets."""
    from app.auth.context import current_workspace_id

    request = canonical(adapter, op, args)
    key = digest(request)
    stored = {k: v for k, v in envelope.items() if k not in ("cost", "idempotent_replay")}
    db = SessionLocal()
    try:
        row = (db.query(GatewayRecording)
               .filter(GatewayRecording.recording_set == recording_set, GatewayRecording.op_ref == op.ref,
                       GatewayRecording.request_digest == key).first())
        if row is None:
            row = GatewayRecording(id=uuid.uuid4().hex, workspace_id=current_workspace_id(),
                                   recording_set=recording_set, op_ref=op.ref, request_digest=key)
            db.add(row)
        row.op_version = op.version
        row.request = json.dumps(request, sort_keys=True, default=str)
        row.envelope = json.dumps(stored, sort_keys=True, default=str)
        row.source = source
        db.commit()
        return row.id
    finally:
        db.close()


def list_recordings(recording_set: Optional[str] = None, op_ref: Optional[str] = None) -> list[dict]:
    db = SessionLocal()
    try:
        q = db.query(GatewayRecording)
        if recording_set:
            q = q.filter(GatewayRecording.recording_set == recording_set)
        if op_ref:
            q = q.filter(GatewayRecording.op_ref == op_ref)
        return [{"id": r.id, "recording_set": r.recording_set, "op_ref": r.op_ref, "op_version": r.op_version,
                 "request": json.loads(r.request), "envelope": json.loads(r.envelope), "source": r.source,
                 "created_at": r.created_at.isoformat() if r.created_at else None}
                for r in q.order_by(GatewayRecording.created_at).all()]
    finally:
        db.close()


def delete(recording_set: str, op_ref: Optional[str] = None) -> int:
    db = SessionLocal()
    try:
        q = db.query(GatewayRecording).filter(GatewayRecording.recording_set == recording_set)
        if op_ref:
            q = q.filter(GatewayRecording.op_ref == op_ref)
        n = q.delete()
        db.commit()
        return n
    finally:
        db.close()


# ── Schema inference ──────────────────────────────────────────────────────

_TYPE = {bool: "boolean", int: "integer", float: "number", str: "string", type(None): "null"}


def _type_of(value: Any) -> str:
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return _TYPE.get(type(value), "string")


def _merge(a: Optional[dict], b: dict) -> dict:
    if a is None:
        return b
    types = sorted(set(_as_list(a.get("type"))) | set(_as_list(b.get("type"))))
    if types == ["integer", "number"]:
        types = ["number"]
    out: dict = {"type": types[0] if len(types) == 1 else types}
    if "object" in types:
        pa, pb = a.get("properties") or {}, b.get("properties") or {}
        out["properties"] = {k: _merge(pa.get(k), pb[k]) if k in pb else pa[k] for k in {**pa, **pb}}
        req_a = set(a.get("required") or pa) if "object" in _as_list(a.get("type")) else set(pb)
        req_b = set(b.get("required") or pb) if "object" in _as_list(b.get("type")) else set(pa)
        out["required"] = sorted(req_a & req_b)
    if "array" in types:
        ia, ib = a.get("items"), b.get("items")
        merged = _merge(ia, ib) if ia and ib else (ia or ib)
        if merged:
            out["items"] = merged
    return out


def _as_list(t: Any) -> list:
    return t if isinstance(t, list) else ([t] if t else [])


def _schema_of(value: Any) -> dict:
    t = _type_of(value)
    if t == "object":
        return {"type": "object", "properties": {k: _schema_of(v) for k, v in value.items()},
                "required": sorted(value)}
    if t == "array":
        items = None
        for v in value:
            items = _merge(items, _schema_of(v))
        return {"type": "array", **({"items": items} if items else {})}
    return {"type": t}


def infer_schema(values: list) -> dict:
    """The narrowest schema every value fits: a field is required when every
    value has it; a field seen with two types gets both."""
    schema = None
    for v in values:
        schema = _merge(schema, _schema_of(v))
    return schema or {}


def infer_output_schema(op_ref: str, recording_set: Optional[str] = None) -> dict:
    data = [r["envelope"].get("data") for r in list_recordings(recording_set, op_ref)
            if r["envelope"].get("status") == "success"]
    return infer_schema(data)
