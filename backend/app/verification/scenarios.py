"""
Scenarios (design §11.1): what a workflow version is run on, and what must happen.

A scenario, as stored and as the API takes it::

    {
      "id": "partial_with_damage",
      "title": "Inter-unit delivery with transit damage",
      "source": "decision:validate:6",            # where it comes from (see below)
      "as_of": "2026-12-11T08:00:00",             # the run's frozen clock
      "preconditions": [                          # real rows, bound on the copy
        {"entity": "shipments", "bind": "shipment",
         "where": {"shipment_status": "in_transit", "transport_arrangement": "inter_unit_facility"},
         "absent": [{"entity": "customer_receipts", "on": {"shipment_id": "shipment_id"}}]},
        {"entity": "shipment_lines", "bind": "lines", "all": true, "min_rows": 2,
         "where": {"shipment_id": "$shipment.shipment_id"}}
      ],
      "setup": [{"sql": "UPDATE shipments SET asn_sent_at = NULL WHERE shipment_id = :id",
                 "params": {"id": "$shipment.shipment_id"}}],
      "run_input": {"from": "expression", "outputs": {"confirmation": "{...CEL...}"}},
      "reviews": {"review_rejected_items": "approved"},
      "expect": {
        "status": "COMPLETED",
        "outputs": {"step_results_output.result.decision": "recorded"},
        "decisions": {"validate": {"decision": "recorded"}},
        "effects": [{"entity": "customer_returns", "action": "insert", "count": 1,
                     "values": {"return_reason": "damaged", "return_qty": 3}}],
        "no_effects": ["invoices"],
        "text": [{"path": "step_notice_output.notice.body", "rubric": "names the shipment", "required": false}]
      }
    }

**Values.** Anywhere in ``where``, ``params``, ``run_input`` templates and
expectations, a string ``"$name.path"`` is a bound value and ``{"expr": "…"}``
is an expression in the platform's expression language over the bindings
(``decimal(3) * lines[1].unit_price``). An expectation given as a bound value
or an expression is *computed*; read from a decision table, *computed*;
written or approved by a person, *approved*; drafted by a model and not
approved, *model* — which the promotion gate does not accept (design I4), and
which verification reports as advisory: a miss is a warning, never a failure.
What the run itself shows — a failed step, an output that breaks its record, a
re-sent write that changes rows — fails a scenario whoever wrote it.

**Sources.** ``decision:<step>:<rule>`` (one per rule of every decision table),
``exception:<name>`` (a handled process exception), ``effect:<step>`` (reaches a
writing step), ``typical``, ``user`` (a person), ``model`` (drafted).

The connection a precondition reads is the scenario's ``connection``, the
precondition's own, or the only SQL connection the workflow uses.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from app.database import SessionLocal
from app.verification.models import ScenarioRecord

_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_BIND = re.compile(r"^\$([A-Za-z_][A-Za-z0-9_]*)((?:\.[A-Za-z0-9_]+|\[\d+\])*)$")
ACTIONS = ("insert", "update", "delete")
#: Provenance a promotion accepts (design §11.6 item 5).
TRUSTED = ("computed", "approved", "replayed")


class ScenarioError(ValueError):
    pass


class BindError(Exception):
    """A precondition found no rows: the verification data's fault, never a step's."""


# ── Values ────────────────────────────────────────────────────────────────


def get_path(value: Any, path: str) -> Any:
    """``a.b[0].c`` inside ``value``. Raises KeyError when a part is missing."""
    if not path:
        return value
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", path):
        if part.startswith("["):
            index = int(part[1:-1])
            if not isinstance(value, list) or index >= len(value):
                raise KeyError(path)
            value = value[index]
        else:
            if isinstance(value, str) and value[:1] in "{[":
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
            if not isinstance(value, dict) or part not in value:
                raise KeyError(path)
            value = value[part]
    return value


def is_computed(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"expr"}


def is_bound(value: Any) -> bool:
    """A ``"$name.path"`` reference to a bound row."""
    return isinstance(value, str) and bool(_BIND.match(value))


def is_derived(value: Any) -> bool:
    """Read from the bound rows or computed from them — not a value someone wrote.
    An object or list is derived when every value in it is (``{"in": ["$a.x", …]}``)."""
    if is_computed(value) or is_bound(value):
        return True
    if isinstance(value, dict) and value:
        return all(is_derived(v) for v in value.values())
    if isinstance(value, list) and value:
        return all(is_derived(v) for v in value)
    return False


def resolve(value: Any, bindings: dict) -> Any:
    """Bound references and expressions in ``value``, replaced by their values."""
    if isinstance(value, str):
        m = _BIND.match(value)
        if m:
            name, rest = m.group(1), m.group(2).lstrip(".")
            if name not in bindings:
                raise ScenarioError(f"'{value}' names no binding ({', '.join(bindings) or 'none'})")
            try:
                return get_path(bindings[name], rest)
            except KeyError:
                raise ScenarioError(f"'{value}': the bound {name} has no {rest}") from None
        return value
    if is_computed(value):
        from app.expressions.program import evaluate, plain
        from app.expressions.syntax import ExpressionError

        try:
            return plain(evaluate(str(value["expr"]), dict(bindings)))
        except ExpressionError as e:
            raise ScenarioError(f"expression {value['expr']!r}: {e}") from None
    if isinstance(value, dict):
        return {k: resolve(v, bindings) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, bindings) for v in value]
    return value


# ── The format ────────────────────────────────────────────────────────────


def _provenance_of(value: Any, scenario_trust: str) -> str:
    return "computed" if is_derived(value) else scenario_trust


def decision_provenance(scenario: dict, step: str, want: Any) -> str:
    """A decision expectation: computed when the scenario was made from that
    decision table's rule, or when every value is read from the bound rows."""
    if str(scenario.get("source") or "").startswith(f"decision:{step}:"):
        return "computed"
    return _provenance_of(want, trust(scenario))


def effect_provenance(scenario: dict, effect: dict) -> str:
    values = list((effect.get("values") or {}).values()) + list((effect.get("where") or {}).values())
    return "computed" if values and all(is_derived(v) for v in values) else trust(scenario)


def normalise(raw: Any) -> dict:
    """A checked copy of ``raw`` with defaults filled in. Raises :class:`ScenarioError`."""
    if not isinstance(raw, dict):
        raise ScenarioError("A scenario is an object.")
    sid = str(raw.get("id") or "").strip()
    if not _ID.match(sid):
        raise ScenarioError(f"Scenario id {sid!r} must be lower_snake_case (a letter first, at most 64).")
    out: dict = {"id": sid, "title": str(raw.get("title") or sid.replace("_", " "))[:200],
                 "source": str(raw.get("source") or "user")[:120]}
    for key in ("as_of", "connection"):
        if raw.get(key) is not None:
            out[key] = str(raw[key])
    pre = raw.get("preconditions") or []
    if not isinstance(pre, list):
        raise ScenarioError("'preconditions' is a list.")
    names: set[str] = set()
    out["preconditions"] = []
    for i, p in enumerate(pre):
        if not isinstance(p, dict) or not p.get("entity") or not p.get("bind"):
            raise ScenarioError(f"Precondition {i + 1} needs 'entity' and 'bind'.")
        bind = str(p["bind"])
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", bind) or bind in names:
            raise ScenarioError(f"Precondition {i + 1}: bind name {bind!r} must be a new identifier.")
        names.add(bind)
        if p.get("where") is not None and not isinstance(p["where"], dict):
            raise ScenarioError(f"Precondition {i + 1}: 'where' is {{field: value}}.")
        out["preconditions"].append({
            "entity": str(p["entity"]), "bind": bind, "where": p.get("where") or {},
            "absent": p.get("absent") or [], "all": bool(p.get("all")),
            "min_rows": max(1, int(p.get("min_rows") or 1)), "limit": int(p.get("limit") or 50),
            **({"connection": str(p["connection"])} if p.get("connection") else {}),
            **({"order_by": str(p["order_by"])} if p.get("order_by") else {}),
            **({"expect_none": True} if p.get("expect_none") else {})})
    setup = raw.get("setup") or []
    if not isinstance(setup, list) or any(not isinstance(s, dict) or not s.get("sql") for s in setup):
        raise ScenarioError("'setup' is a list of {sql, params}.")
    out["setup"] = [{"sql": str(s["sql"]), "params": s.get("params") or {},
                     **({"connection": str(s["connection"])} if s.get("connection") else {})} for s in setup]
    run_input = raw.get("run_input")
    if run_input is None and isinstance(raw.get("input"), dict):
        run_input = {"from": "literal", "value": raw["input"]}
    if not isinstance(run_input, dict) or run_input.get("from") not in ("literal", "template", "expression"):
        raise ScenarioError("'run_input' is {from: literal|template|expression, …}.")
    if run_input["from"] == "expression" and not isinstance(run_input.get("outputs"), dict):
        raise ScenarioError("An expression run input has 'outputs': {field: expression}.")
    out["run_input"] = run_input
    reviews = raw.get("reviews") or {}
    if isinstance(reviews, list):
        reviews = {str(r.get("step")): str(r.get("decision") or "approved") for r in reviews if isinstance(r, dict)}
    if not isinstance(reviews, dict):
        raise ScenarioError("'reviews' is {step: decision}.")
    out["reviews"] = {str(k): str(v) for k, v in reviews.items()}
    expect = raw.get("expect") or {}
    if isinstance(expect, list):           # the dry run's older [{path, equals}] form
        expect = {"outputs": {e["path"]: ({"in": e["in"]} if "in" in e else e.get("equals"))
                              for e in expect if isinstance(e, dict) and e.get("path")}}
    if not isinstance(expect, dict):
        raise ScenarioError("'expect' is an object.")
    effects = expect.get("effects") or []
    for e in effects:
        if not isinstance(e, dict) or not e.get("entity") or e.get("action") not in ACTIONS:
            raise ScenarioError("Each expected effect is {entity, action: insert|update|delete, count?, "
                                "where?, values?}.")
    out["expect"] = {
        "status": str(expect.get("status") or "COMPLETED").upper(),
        "outputs": dict(expect.get("outputs") or {}),
        "decisions": dict(expect.get("decisions") or {}),
        "effects": [{"entity": str(e["entity"]), "action": e["action"],
                     **({"count": int(e["count"])} if e.get("count") is not None else {}),
                     "where": e.get("where") or {}, "values": e.get("values") or {},
                     **({"connection": str(e["connection"])} if e.get("connection") else {})}
                    for e in effects],
        "no_effects": [str(n) for n in expect.get("no_effects") or []],
        "text": [{"path": str(t["path"]), "rubric": str(t["rubric"]), "required": bool(t.get("required"))}
                 for t in expect.get("text") or [] if isinstance(t, dict) and t.get("path") and t.get("rubric")],
        "idempotent": bool(expect.get("idempotent", True)),
    }
    out["approved_by"] = raw.get("approved_by")
    out["approved_at"] = raw.get("approved_at")
    return out


def trust(scenario: dict) -> str:
    """The provenance of the scenario's own (non-computed) expectations."""
    if scenario.get("approved_by") or str(scenario.get("source") or "") == "user":
        return "approved"
    return "model"


def expectations(scenario: dict) -> list[dict]:
    """Every expectation with its kind and provenance (design §11.4 "Provenance")."""
    base = trust(scenario)
    out = []
    expect = scenario.get("expect") or {}
    for path, value in (expect.get("outputs") or {}).items():
        out.append({"kind": "output", "what": path, "provenance": _provenance_of(value, base)})
    for step, want in (expect.get("decisions") or {}).items():
        # Read from the decision table's own rule when the scenario targets one.
        out.append({"kind": "decision", "what": step,
                    "provenance": decision_provenance(scenario, step, want)})
    for e in expect.get("effects") or []:
        out.append({"kind": "effect", "what": f"{e['action']} {e['entity']}",
                    "provenance": effect_provenance(scenario, e)})
    for name in expect.get("no_effects") or []:
        out.append({"kind": "no_effect", "what": name, "provenance": base})
    for item in expect.get("text") or []:
        if item.get("required"):
            out.append({"kind": "text", "what": item["path"], "provenance": base})
    return out


def trusted(provenance: str) -> bool:
    """An expectation a failure may rest on: computed from the bound rows, approved
    by a person, or replayed. A model's own expectation is only advisory."""
    return provenance in TRUSTED


# ── Binding (design §7.4) ──────────────────────────────────────────────────


def bind(scenario: dict, *, copy_set: Optional[str], connection: Optional[str],
         masked_values: Optional[set] = None) -> dict:
    """Bind every precondition to real rows. ``{name: row}`` or ``{name: [rows]}`` with
    ``all``. Raises :class:`BindError` when a precondition finds too few rows.
    ``masked_values`` collects the values a live read masked (``find_rows``)."""
    from app.systems import rows as system_rows

    bindings: dict = {}
    for p in scenario.get("preconditions") or []:
        conn = p.get("connection") or scenario.get("connection") or connection
        if not conn:
            raise BindError(f"Precondition {p['bind']}: no connection to read {p['entity']} from.")
        where = resolve(p.get("where") or {}, bindings)
        try:
            found = system_rows.find_rows(conn, p["entity"], where, absent=p.get("absent") or None,
                                          limit=int(p.get("limit") or 50) if p.get("all") else
                                          max(1, int(p.get("min_rows") or 1)),
                                          order_by=p.get("order_by"), copy_set=copy_set,
                                          **({"masked_values": masked_values} if masked_values is not None
                                             else {}))
        except system_rows.RowsError as e:
            raise ScenarioError(f"Precondition {p['bind']}: {e}") from None
        if p.get("expect_none"):
            if found:
                raise BindError(f"Precondition {p['bind']}: {p['entity']} has a row where it must have none.")
            bindings[p["bind"]] = None
            continue
        if len(found) < int(p.get("min_rows") or 1):
            raise BindError(f"Precondition {p['bind']}: {p['entity']} has {len(found)} row(s) where "
                            f"{json.dumps(where, default=str)} — the scenario needs "
                            f"{p.get('min_rows') or 1}.")
        if p.get("all"):
            bindings[p["bind"]] = found
        else:
            # The rows were filtered on the needed count; the first is the scenario's.
            bindings[p["bind"]] = found[0]
    return bindings


def required_rows(chosen: list[dict], connection: Optional[str]) -> dict[str, dict]:
    """``{connection: {entity: [where]}}`` — the literal conditions of every
    precondition, so a subset copy of a large database holds the scenarios' rows
    (``copies.provision(required=…)``). A condition that refers to another
    binding (``$shipment.id``) is left out: the closure over foreign keys brings
    those rows in with their parents."""
    out: dict[str, dict] = {}
    for scenario in chosen:
        for p in scenario.get("preconditions") or []:
            conn = p.get("connection") or scenario.get("connection") or connection
            if not conn:
                continue
            where = {k: v for k, v in (p.get("where") or {}).items()
                     if not is_bound(v) and not is_computed(v) and not isinstance(v, (dict, list))}
            if where:
                out.setdefault(conn, {}).setdefault(p["entity"], []).append(where)
    return out


def build_input(scenario: dict, bindings: dict) -> dict:
    """The run input: a literal, a template with bound values, or expressions over the bindings."""
    spec = scenario["run_input"]
    if spec["from"] == "literal":
        value = spec.get("value") or {}
    elif spec["from"] == "template":
        value = resolve(spec.get("template") or {}, {**bindings, **{
            k: resolve(v, bindings) for k, v in (spec.get("bindings") or {}).items()}})
    else:
        value = {name: resolve({"expr": text}, bindings) for name, text in spec["outputs"].items()}
    if not isinstance(value, dict):
        raise ScenarioError("The run input must be an object.")
    return value


# ── Storage ───────────────────────────────────────────────────────────────


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _row_dict(row: ScenarioRecord) -> dict:
    try:
        definition = json.loads(row.definition or "{}")
    except ValueError:
        definition = {}
    definition.update({"id": row.scenario_id, "source": row.source, "approved_by": row.approved_by,
                       "approved_at": row.approved_at.isoformat() if row.approved_at else None,
                       "status": row.status})
    return definition


def save(workflow: str, raw: dict, *, source: Optional[str] = None, actor: Optional[str] = None) -> dict:
    """Create or replace one scenario. A person's edit (``actor``) approves it."""
    scenario = normalise({**raw, **({"source": source} if source else {})})
    db = SessionLocal()
    try:
        row = db.query(ScenarioRecord).filter(ScenarioRecord.workflow == workflow,
                                              ScenarioRecord.scenario_id == scenario["id"]).first()
        if row is None:
            row = ScenarioRecord(id=uuid.uuid4().hex, workflow=workflow, scenario_id=scenario["id"])
            db.add(row)
        stored = {k: v for k, v in scenario.items() if k not in ("approved_by", "approved_at")}
        row.definition = json.dumps(stored, default=str)
        row.source = scenario["source"]
        row.status = "active"
        if actor:
            row.approved_by, row.approved_at = actor, _now()
        elif scenario.get("approved_by"):
            row.approved_by = str(scenario["approved_by"])
            row.approved_at = _now()
        else:
            row.approved_by = row.approved_at = None
        db.commit()
        db.refresh(row)
        return _row_dict(row)
    finally:
        db.close()


def list_for(workflow: str, *, include_retired: bool = False) -> list[dict]:
    db = SessionLocal()
    try:
        q = db.query(ScenarioRecord).filter(ScenarioRecord.workflow == workflow)
        if not include_retired:
            q = q.filter(ScenarioRecord.status == "active")
        return [_row_dict(r) for r in q.order_by(ScenarioRecord.created_at, ScenarioRecord.scenario_id).all()]
    finally:
        db.close()


def approve(workflow: str, scenario_id: str, actor: str) -> Optional[dict]:
    db = SessionLocal()
    try:
        row = db.query(ScenarioRecord).filter(ScenarioRecord.workflow == workflow,
                                              ScenarioRecord.scenario_id == scenario_id).first()
        if row is None:
            return None
        row.approved_by, row.approved_at = actor, _now()
        db.commit()
        db.refresh(row)
        return _row_dict(row)
    finally:
        db.close()


def retire(workflow: str, scenario_id: str) -> bool:
    db = SessionLocal()
    try:
        row = db.query(ScenarioRecord).filter(ScenarioRecord.workflow == workflow,
                                              ScenarioRecord.scenario_id == scenario_id).first()
        if row is None:
            return False
        row.status = "retired"
        db.commit()
        return True
    finally:
        db.close()


# ── Coverage (design §11.1, §11.6 item 4) ─────────────────────────────────


def coverage_targets(definition) -> list[dict]:
    """What the scenarios together must reach: every rule of every decision table and
    every step that writes. ``[{"id", "kind", "step", "rule"?, "then"?}]``."""
    from app.verification import effects as step_effects

    targets: list[dict] = []
    for step in definition.steps:
        table = (step.config or {}).get("decision_table")
        if isinstance(table, dict):
            # 1-based, as decision tables number their rules (and report the matched ones).
            for i, rule in enumerate(table.get("rules") or [], start=1):
                targets.append({"id": f"decision:{step.id}:{i}", "kind": "decision", "step": step.id, "rule": i,
                                "then": rule.get("then") if isinstance(rule, dict) else None})
    for step_id in step_effects.writing_steps(definition):
        targets.append({"id": f"effect:{step_id}", "kind": "effect", "step": step_id})
    return targets


def covered(targets: list[dict], outcomes: list[dict]) -> dict:
    """``{"covered": [ids], "missing": [ids]}`` from passing scenario outcomes."""
    hit: set[str] = set()
    for outcome in outcomes:
        if not outcome.get("passed"):
            continue
        for step, rules in (outcome.get("matched_rules") or {}).items():
            # A per-item table matched one list of rules per item.
            for r in (x for item in rules for x in (item if isinstance(item, list) else [item])):
                hit.add(f"decision:{step}:{r}")
        for step in outcome.get("wrote") or []:
            hit.add(f"effect:{step}")
    ids = [t["id"] for t in targets]
    return {"covered": [i for i in ids if i in hit], "missing": [i for i in ids if i not in hit]}
