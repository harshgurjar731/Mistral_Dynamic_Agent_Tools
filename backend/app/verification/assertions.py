"""
Checking what a scenario run did (design §11.4).

| Kind       | How |
|------------|-----|
| outputs    | typed comparison at a path in the run's variables: strings, integers, enums and booleans exact; decimals equal at the expected value's scale; dates and times compared as instants of the same kind |
| decisions  | the step's record against the scenario's expectation, and every decision table that ran re-evaluated on the inputs it received |
| effects    | the rows each watched table gained, changed and lost on the copy (``snapshot`` before and after, by primary key), against ``count``, ``where`` and ``values`` |
| no_effects | the table did not change at all |
| text       | a rubric line checked by the review model; a warning unless ``required`` |

``snapshot`` reads whole tables of a **copy** (never the user's database): up to
``VERIFY_DIFF_MAX_ROWS`` rows row by row, a bigger table by its count only.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

logger = logging.getLogger(__name__)

MISSING = object()


# ── Typed comparison ──────────────────────────────────────────────────────


def _decimal(value: Any) -> Optional[Decimal]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, Decimal)):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(repr(value))
    if isinstance(value, str):
        text = value.strip()
        if not text or not any(ch.isdigit() for ch in text):
            return None
        try:
            return Decimal(text)
        except InvalidOperation:
            return None
    return None


def _instant(value: Any):
    if isinstance(value, datetime):
        return value.replace(microsecond=value.microsecond)
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10 and value[4:5] == "-" and value[7:8] == "-":
        text = value.strip().replace("Z", "+00:00")
        try:
            if len(text) == 10:
                return date.fromisoformat(text)
            return datetime.fromisoformat(text.replace(" ", "T"))
        except ValueError:
            return None
    return None


def same(actual: Any, expected: Any) -> bool:
    """``actual`` equals ``expected`` by the value's type (design §11.4 "Outputs")."""
    if expected is None or actual is None:
        return expected is None and actual is None
    if isinstance(expected, bool) or isinstance(actual, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual == expected
    if isinstance(expected, (list, tuple)):
        if isinstance(actual, str):
            try:
                actual = json.loads(actual)
            except ValueError:
                return False
        return isinstance(actual, list) and len(actual) == len(expected) and \
            all(same(a, e) for a, e in zip(actual, expected))
    if isinstance(expected, dict):
        if isinstance(actual, str):
            try:
                actual = json.loads(actual)
            except ValueError:
                return False
        return isinstance(actual, dict) and set(actual) == set(expected) and \
            all(same(actual[k], expected[k]) for k in expected)
    if isinstance(expected, str) and isinstance(actual, str):
        # Two strings are compared as decimals only when both are plain numbers
        # and one has a fraction ("22200.00" = "22200.0"); "007" and "7" stay different.
        if _NUMBER.match(expected) and _NUMBER.match(actual) and ("." in expected or "." in actual):
            return _equal_decimals(Decimal(actual), Decimal(expected))
        ei, ai = _instant(expected), _instant(actual)
        if ei is not None and ai is not None:
            return _equal_instants(ai, ei)
        return actual == expected
    ed, ad = _decimal(expected), _decimal(actual)
    if ed is not None and ad is not None:
        return _equal_decimals(ad, ed)
    ei, ai = _instant(expected), _instant(actual)
    if ei is not None and ai is not None:
        return _equal_instants(ai, ei)
    return actual == expected or str(actual) == str(expected)


_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def _equal_decimals(actual: Decimal, expected: Decimal) -> bool:
    """Equal at the expected value's scale (design §11.4: decimals after quantising)."""
    exponent = expected.as_tuple().exponent
    scale = max(0, -exponent) if isinstance(exponent, int) else 0
    try:
        unit = Decimal(1).scaleb(-scale)
        return actual.quantize(unit) == expected.quantize(unit)
    except InvalidOperation:
        return actual == expected


def _equal_instants(actual, expected) -> bool:
    """Dates and times: a time without a zone is UTC, like the databases' TIMESTAMP columns."""
    if isinstance(expected, datetime) and isinstance(actual, datetime):
        from datetime import timezone

        def utc(v: datetime) -> datetime:
            return v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v

        return utc(actual) == utc(expected)
    if isinstance(expected, datetime) != isinstance(actual, datetime):
        a = actual.date() if isinstance(actual, datetime) else actual
        e = expected.date() if isinstance(expected, datetime) else expected
        return a == e
    return actual == expected


def check_value(actual: Any, expected: Any) -> Optional[str]:
    """None when ``actual`` meets ``expected``; else what is wrong. ``expected`` may be a
    literal or ``{"in": […]}``, ``{"exists": bool}``, ``{"min": n}``, ``{"max": n}``."""
    if isinstance(expected, dict) and expected and set(expected) <= {"in", "exists", "min", "max"}:
        if "exists" in expected:
            exists = actual is not MISSING and actual is not None
            if bool(expected["exists"]) != exists:
                return "is missing" if expected["exists"] else f"is {_show(actual)}, expected nothing"
        if actual is MISSING:
            return "is missing" if expected.get("exists", True) else None
        if "in" in expected and not any(same(actual, e) for e in expected["in"] or []):
            return f"is {_show(actual)}, expected one of {_show(expected['in'])}"
        number = _decimal(actual)
        if "min" in expected and (number is None or number < _decimal(expected["min"])):
            return f"is {_show(actual)}, expected at least {expected['min']}"
        if "max" in expected and (number is None or number > _decimal(expected["max"])):
            return f"is {_show(actual)}, expected at most {expected['max']}"
        return None
    if actual is MISSING:
        return "is missing"
    return None if same(actual, expected) else f"is {_show(actual)}, expected {_show(expected)}"


def _show(value: Any) -> str:
    if value is MISSING:
        return "missing"
    text = json.dumps(value, default=str)
    return text if len(text) <= 160 else text[:157] + "…"


def lookup(variables: dict, path: str) -> Any:
    from app.verification.scenarios import get_path

    try:
        return get_path(variables, path)
    except KeyError:
        return MISSING


# ── Snapshots and diffs (copies only) ─────────────────────────────────────


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return value


def snapshot(url: str, tables: list[str], *, schema: Optional[str] = None,
             max_rows: Optional[int] = None) -> dict:
    """``{table: {"key": [cols], "rows": {key_json: row} | None, "count": n}}`` for a copy."""
    from sqlalchemy import MetaData, Table, create_engine, func, select
    from sqlalchemy.pool import NullPool

    from app.config import settings

    limit = int(max_rows if max_rows is not None else getattr(settings, "VERIFY_DIFF_MAX_ROWS", 50_000))
    engine = create_engine(url, poolclass=NullPool)
    out: dict = {}
    try:
        meta = MetaData()
        with engine.connect() as conn:
            for name in sorted(set(tables)):
                try:
                    table = Table(name, meta, schema=schema, autoload_with=conn)
                except Exception:  # noqa: BLE001 — a table the copy lacks: nothing to compare
                    out[name] = {"key": [], "rows": {}, "count": 0, "missing": True}
                    continue
                count = int(conn.execute(select(func.count()).select_from(table)).scalar() or 0)
                key = [c.name for c in table.primary_key.columns]
                if count > limit:
                    out[name] = {"key": key, "rows": None, "count": count}
                    continue
                query = select(table)
                if key:
                    query = query.order_by(*[table.c[k] for k in key])
                rows: dict = {}
                for r in conn.execute(query):
                    row = {k: _jsonable(v) for k, v in r._mapping.items()}
                    ident = json.dumps([row[k] for k in key] if key else row, sort_keys=True, default=str)
                    if not key and ident in rows:
                        ident = f"{ident}#{len(rows)}"
                    rows[ident] = row
                out[name] = {"key": key, "rows": rows, "count": count}
    finally:
        engine.dispose()
    return out


def diff(before: dict, after: dict) -> dict:
    """``{table: {"inserted": [rows], "updated": [{"before","after","changed"}], "deleted": [rows],
    "count_delta": n, "row_level": bool}}`` — only tables that changed."""
    out: dict = {}
    for name in sorted(set(before) | set(after)):
        b, a = before.get(name) or {}, after.get(name) or {}
        if b.get("rows") is None or a.get("rows") is None:
            delta = int(a.get("count") or 0) - int(b.get("count") or 0)
            if delta:
                out[name] = {"inserted": [], "updated": [], "deleted": [], "count_delta": delta,
                             "row_level": False}
            continue
        br, ar = b["rows"], a["rows"]
        inserted = [ar[k] for k in ar if k not in br]
        deleted = [br[k] for k in br if k not in ar]
        updated = []
        for k in ar:
            if k in br and ar[k] != br[k]:
                changed = sorted(c for c in ar[k] if ar[k].get(c) != br[k].get(c))
                updated.append({"before": br[k], "after": ar[k], "changed": changed})
        if inserted or deleted or updated:
            out[name] = {"inserted": inserted, "updated": updated, "deleted": deleted,
                         "count_delta": len(inserted) - len(deleted), "row_level": True}
    return out


# ── Effects ───────────────────────────────────────────────────────────────


def _rows_for(change: dict, action: str) -> list[dict]:
    if action == "insert":
        return change.get("inserted") or []
    if action == "delete":
        return change.get("deleted") or []
    return [u["after"] for u in change.get("updated") or []]


def _matches(row: dict, where: dict) -> bool:
    return all(k in row and same(row[k], v) for k, v in where.items())


def check_effect(expected: dict, changes: dict) -> Optional[str]:
    """None when the table changed as ``expected`` says (``where``/``values`` already resolved)."""
    table = expected["entity"].lower()
    change = changes.get(table) or {"inserted": [], "updated": [], "deleted": [], "row_level": True}
    action = expected["action"]
    if not change.get("row_level", True):
        if action == "insert" and expected.get("count") is not None:
            got = int(change.get("count_delta") or 0)
            return None if got == int(expected["count"]) else \
                f"{table}: {got} row(s) added (compared by count), expected {expected['count']}"
        return None
    rows = [r for r in _rows_for(change, action) if _matches(r, expected.get("where") or {})]
    want = expected.get("count")
    if want is not None and len(rows) != int(want):
        where = f" where {_show(expected['where'])}" if expected.get("where") else ""
        return f"{table}: {len(rows)} row(s) {action}ed{where}, expected {want}"
    if want is None and not rows:
        return f"{table}: no row {action}ed" + (f" where {_show(expected['where'])}" if expected.get("where") else "")
    for row in rows:
        for column, value in (expected.get("values") or {}).items():
            if column not in row:
                return f"{table}.{column} does not exist"
            if not same(row[column], value):
                return f"{table}.{column} is {_show(row[column])}, expected {_show(value)}"
    return None


def check_no_effect(table: str, changes: dict) -> Optional[str]:
    change = changes.get(table.lower())
    if not change:
        return None
    parts = []
    for key, word in (("inserted", "added"), ("updated", "changed"), ("deleted", "removed")):
        if change.get(key):
            parts.append(f"{len(change[key])} {word}")
    if not parts and change.get("count_delta"):
        parts.append(f"count changed by {change['count_delta']}")
    return f"{table} must not change, but {', '.join(parts)}"


# ── Text (a model check) ──────────────────────────────────────────────────

_JUDGE_SYSTEM = """\
You check one text a workflow wrote against one rubric line. Answer ONLY JSON:
{"pass": true | false, "quote": "<the words in the text that decide it, or empty>", "reason": "<one sentence>"}"""


async def judge_text(text: str, rubric: str) -> dict:
    """``{"pass", "quote", "reason"}``; ``{"pass": None, "reason": …}`` when no model answered."""
    try:
        from app.core.decision import decide, parse_json
        from app.dependencies import get_mistral_client

        raw = await decide(get_mistral_client(), system=_JUDGE_SYSTEM,
                           user=f"RUBRIC LINE: {rubric}\n\nTEXT:\n{text[:6000]}", phase="verification text",
                           route="verification_text", tier="fast")
        data = parse_json(raw, None)
        if isinstance(data, dict) and isinstance(data.get("pass"), bool):
            return {"pass": data["pass"], "quote": str(data.get("quote") or "")[:300],
                    "reason": str(data.get("reason") or "")[:300]}
        return {"pass": None, "reason": "the review model's answer was not JSON"}
    except Exception as e:  # noqa: BLE001 — a text check never fails a run by itself
        return {"pass": None, "reason": f"not checked: {type(e).__name__}: {e}"[:300]}


# ── Decisions ─────────────────────────────────────────────────────────────


def recheck_decision(step, variables: dict, output: Any) -> Optional[str]:
    """Re-evaluate a decision table on the inputs the step received; None when it agrees."""
    from app.services.workflow_engine.step_runners import _resolve_arguments
    from app.step_makers import expression

    config = step.config or {}
    schemas = config.get("input_schemas") or {}
    inputs, missing = _resolve_arguments(config.get("arguments") or {}, variables,
                                         {k: (v or {}).get("type") for k, v in schemas.items()})
    if missing:
        return None
    try:
        again = expression.run(config, inputs)
    except Exception as e:  # noqa: BLE001
        return f"the table could not be re-evaluated: {e}"
    record = config.get("output_record")
    want = again.get(record) if record else {k: v for k, v in again.items() if k != "matched_rules"}
    got = (output or {}).get(record) if record and isinstance(output, dict) else output
    if isinstance(got, dict) and not record:
        got = {k: v for k, v in got.items() if k != "matched_rules"}
    return None if same(got, want) else f"the step returned {_show(got)}, its table gives {_show(want)}"
