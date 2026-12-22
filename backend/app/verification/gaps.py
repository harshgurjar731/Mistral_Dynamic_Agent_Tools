"""
Scenarios for coverage gaps (design §11.6, item 4).

``missing`` says which coverage targets — a decision-table rule, a step that
writes — no scenario reaches yet: from the latest verification report when
there is one (targets no *passing* scenario reached), else from the stored
scenarios' ``source`` (a scenario made from ``decision:validate:3``, or designed for
it — ``gap:decision:validate:3`` — claims it).

``fill`` asks the model for scenarios aimed at those gaps, grounded on real
rows exactly like the build's scenario designer (verify_layers): each one is
checked for form, bound read-only on the live database (personal data
masked), its run input checked against the run form, and only then stored —
with ``source`` the target it aims at and the model as author, so its
literal expectations stay advisory until a person approves it. A design that
finds no rows, or whose input the form refuses, is reported, not stored.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: A gap scenario's ``source``: ``gap:<target id>``.
GAP_PREFIX = "gap:"

GAP_USER_PROMPT = """\
GOAL:
{goal}

STEPS:
{steps}

RUN INPUT SCHEMA:
{input_schema}

EXAMPLE INPUT:
{example}

TABLES of {connection} (the rows scenarios start from):
{tables}

EXISTING SCENARIOS (do not repeat them):
{existing}

GAPS — no scenario reaches these yet. Design one scenario per gap (at most {count}),
each starting from rows that make the workflow reach it. Give each scenario a
"target" with the gap's id.
{gaps}
"""


def missing(workflow: str, definition) -> list[dict]:
    """Coverage targets no scenario reaches yet: ``[{"id", "kind", "step", …}]``."""
    from app.verification import run as verification
    from app.verification import scenarios as stored
    from app.workflow_revisions import store

    targets = stored.coverage_targets(definition)
    if not targets:
        return []
    report = None
    try:
        versions = store.list_versions(workflow)
        newest = max((int(v.get("version_no") or 0) for v in versions), default=0)
        report = verification.latest(workflow, newest) if newest else None
    except Exception as e:  # noqa: BLE001 — fall back on the scenarios' own claims
        logger.debug("No verification report for %s: %s", workflow, e)
    if report and isinstance(report.get("coverage"), dict) and "missing" in report["coverage"]:
        gone = set(report["coverage"]["missing"])
        return [t for t in targets if t["id"] in gone]
    claimed = {str(s.get("source") or "").removeprefix(GAP_PREFIX) for s in stored.list_for(workflow)}
    return [t for t in targets if t["id"] not in claimed]


def _gap_lines(gaps: list[dict]) -> str:
    lines = []
    for t in gaps:
        if t["kind"] == "decision":
            then = json.dumps(t.get("then"), default=str)[:200] if t.get("then") is not None else ""
            lines.append(f"- {t['id']}: step '{t['step']}' rule {t['rule']}" + (f" (then {then})" if then else ""))
        else:
            lines.append(f"- {t['id']}: step '{t['step']}' writes to the database")
    return "\n".join(lines)


def _sid(name: str, taken: set[str]) -> str:
    sid = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")[:56] or "gap"
    if not sid[0].isalpha():
        sid = f"s_{sid}"
    base, n = sid, 2
    while sid in taken:
        sid, n = f"{base}_{n}", n + 1
    return sid


def check_design(raw: dict, connection: str, definition, *, index: int,
                 ground=None) -> tuple[Optional[dict], str]:
    """One designed scenario, checked: ``(stored form, "")`` or ``(None, why)``.
    ``ground`` binds it (a test passes its own); the default reads the live
    database read-only, personal data masked."""
    from app.layers.workflow import verify_layers
    from app.verification import scenarios as stored
    from app.workflow_inputs import run_input

    designed = verify_layers.ScenarioDesignLayer._grounded(raw, connection, index)
    if designed.get("format_error"):
        return None, designed["format_error"]
    try:
        bindings, value = (ground or verify_layers.ground)(designed, connection, None)
        verify_layers.resolved_expectations(designed, bindings)
    except (stored.BindError, stored.ScenarioError) as e:
        return None, str(e)
    problems = run_input.check(definition, value)
    if problems:
        return None, "input — " + "; ".join(problems[:3])
    form = {"title": designed["name"], "preconditions": designed["preconditions"],
            "run_input": designed["run_input"], "setup": designed.get("setup") or [],
            "connection": connection, "source": f"{GAP_PREFIX}{raw.get('target') or 'model'}",
            "expect": {"outputs": {e["path"]: verify_layers._expectation_value(e)
                                   for e in designed.get("expect") or []},
                       "effects": designed.get("effects") or [],
                       "no_effects": designed.get("no_effects") or []}}
    return form, ""


async def fill(workflow: str, client: Any, *, count: int = 3) -> dict:
    """Design, check and store scenarios for the gaps. ``{"gaps", "added", "rejected"}``."""
    from app.config import settings
    from app.core.decision import decide, parse_json
    from app.expressions import SIGNATURES
    from app.layers.workflow import verify_layers
    from app.services.workflow_engine import engine
    from app.systems import catalog
    from app.verification import scenarios as stored

    definition = await asyncio.to_thread(engine.get_workflow, workflow)
    if definition is None:
        raise LookupError(f"No workflow {workflow}.")
    gaps = await asyncio.to_thread(missing, workflow, definition)
    if not gaps:
        return {"gaps": [], "added": [], "rejected": []}
    connection = await asyncio.to_thread(verify_layers.grounding_connection, definition)
    if not connection:
        raise ValueError("Scenarios for gaps start from real rows: the workflow must use one SQL "
                         "connection with a catalog (IR_COMPILER on).")
    existing = await asyncio.to_thread(stored.list_for, workflow)
    gaps = gaps[:max(1, count)]
    user = GAP_USER_PROMPT.format(
        goal=definition.description or definition.name,
        steps=json.dumps([{"id": s.id, "type": getattr(s.type, "value", s.type), "description": s.description}
                          for s in definition.steps], indent=1)[:12000],
        input_schema=json.dumps([f.model_dump() if hasattr(f, "model_dump") else f
                                 for f in definition.input_schema or []], default=str)[:8000],
        example=json.dumps(verify_layers._example(definition), default=str)[:4000],
        connection=connection,
        tables=catalog.describe_for_prompt(connection, budget_chars=12000),
        existing="\n".join(f"- {s['id']}: {s.get('title') or ''} ({s.get('source') or ''})"
                           for s in existing[:30]) or "(none)",
        gaps=_gap_lines(gaps), count=len(gaps))
    system = verify_layers.GROUNDED_SYSTEM_PROMPT.format(signatures=SIGNATURES).replace(
        '{"name": "string",', '{"name": "string", "target": "the gap id",')
    data = parse_json(await decide(client, model=settings.MISTRAL_ORCHESTRATOR_MODEL, system=system, user=user,
                                   phase="coverage gaps", temperature=0.2), None) or {}
    taken = {s["id"] for s in await asyncio.to_thread(stored.list_for, workflow, include_retired=True)}
    wanted = {g["id"] for g in gaps}
    added, rejected = [], []
    for i, raw in enumerate(data.get("scenarios") or []):
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or f"Gap {i + 1}")[:80]
        if raw.get("target") not in wanted:
            rejected.append({"name": name, "why": f"aims at {raw.get('target')!r}, not one of the gaps"})
            continue
        form, why = await asyncio.to_thread(check_design, raw, connection, definition, index=i)
        if form is None:
            rejected.append({"name": name, "target": raw.get("target"), "why": why})
            continue
        form["id"] = _sid(name, taken)
        taken.add(form["id"])
        # ``source`` is "gap:<target>": not "user", unapproved, and not a rule's own
        # "decision:<step>:<n>" (which makes the decision expectation computed), so the
        # model's literal expectations stay advisory until a person approves it.
        saved = await asyncio.to_thread(stored.save, workflow, form)
        added.append({"id": saved.get("id", form["id"]), "target": raw["target"], "title": name})
    return {"gaps": gaps, "added": added, "rejected": rejected}


__all__ = ["missing", "check_design", "fill"]
