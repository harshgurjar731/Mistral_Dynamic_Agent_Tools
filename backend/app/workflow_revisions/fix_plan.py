"""
The fix plan of a Refine-with-AI turn — what will be done, shown before it is done and updated as it happens.

A turn used to be one opaque request: the model's edits came back as a finished
proposal, and a fault inside an activity's *code* could not be fixed at all —
the user had to leave the workflow, find the activity and rebuild it by hand.

Now a turn is planned first and carried out item by item:

1. **Diagnosis** (no model): the failed run being fixed — the given execution,
   or the latest run when it failed — is read: which steps failed, with what
   error and input, and the code of each failing activity.
2. **Analysis** (the ``workflow_revision`` route on the Settings page): the
   instruction and that diagnosis become workflow edits *and* code fixes.
3. **Plan**: one item per edit and per code fix, plus the checks, published as
   a ``fix_plan`` event and re-published whenever an item changes, so the UI
   shows each item move from pending to done (or failed) live.
4. Each code fix rebuilds the activity through the code pipeline (its model
   routes are on the Settings page too), tested against its worked examples and
   the input it failed on; the proposal pins the workflow step to the new
   version, so applying the proposal adopts the fixed code.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Item statuses, in the order an item moves through them.
STATUSES = ("pending", "in_progress", "completed", "failed", "skipped")
_CODE_BUDGET = 6000
_PREVIEW_BUDGET = 2000
#: An error is worth more room than an input: a traceback names its cause on the last line.
_ERROR_BUDGET = 4000

#: The instruction asks for something to be put right (rather than for a change).
_ABOUT_A_FAULT = re.compile(
    r"\b(fix|error|errors|fail\w*|crash\w*|broke\w*|wrong|issue|bug|debug|repair|problem|"
    r"not work\w*|(?:does|do|did)(?:n['’]t| not) work|stuck|incorrect|correct it)\b", re.I)
#: …and for nothing else, so a failure no edit can fix is answered at once.
_ONLY_A_FIX = re.compile(
    r"\s*(?:please\s+)?(?:fix|repair|solve|resolve|debug)\s+(?:the\s+|this\s+|that\s+|my\s+)?"
    r"(?:last\s+|latest\s+|failed\s+|failing\s+)*"
    r"(?:run|runs|error|errors|failure|step|workflow|issue|problem|it)?"
    r"\s*(?:[:.,-]\s*find the cause and correct it)?\s*[.!]*\s*", re.I)


def about_a_fault(spec) -> bool:
    """The turn is there to fix a failure: opened from a failed run, or says so."""
    return bool(spec.execution_id or spec.code_fixes or _ABOUT_A_FAULT.search(spec.instruction or ""))


def asks_for_a_fix(spec) -> bool:
    """The words themselves ask for something to be put right."""
    return bool(_ABOUT_A_FAULT.search(spec.instruction or ""))


def only_a_fix(spec) -> bool:
    return bool(_ONLY_A_FIX.fullmatch(spec.instruction or ""))


def shorten(text: Any, budget: int = _ERROR_BUDGET) -> str:
    """``text`` within ``budget``, keeping its start and its end."""
    text = str(text or "").strip()
    if len(text) <= budget:
        return text
    head = budget // 3
    return f"{text[:head]}\n… [{len(text) - budget} characters left out] …\n{text[-(budget - head):]}"


# ── Diagnosis ─────────────────────────────────────────────────────────────


def _step_for(name: str, steps: list[dict]) -> Optional[dict]:
    """The workflow step a progress entry belongs to (by id, then by activity name)."""
    name = str(name or "")
    for s in steps:
        if s.get("id") == name:
            return s
    for s in steps:
        if s.get("id") and (name.endswith(s["id"]) or s["id"] in name.split(".")):
            return s
    for s in steps:
        if (s.get("config") or {}).get("tool_name") == name:
            return s
    return None


async def _latest_execution(workflow_name: str) -> Optional[str]:
    from app.services.workflow_engine import executions

    try:
        listing = await executions.list_runs(workflow_identifier=workflow_name, page_size=5)
    except Exception as e:  # noqa: BLE001
        logger.debug("No runs listed for %s: %s", workflow_name, e)
        return None
    items = listing.get("executions") or listing.get("items") or []
    if not items:
        return None
    latest = items[0]
    status = str(latest.get("status") or "").upper()
    return latest.get("execution_id") if status in ("FAILED", "TIMED_OUT") else None


async def _activity_record(tool_name: str, version: Optional[int]) -> Optional[dict]:
    from app.services.tool_resolver import tool_resolver

    versions = await tool_resolver.get_tool_versions(tool_name)
    chosen = None
    for v in versions:
        if version is not None and v.get("version_no") == version:
            chosen = v
            break
        if version is None and v.get("is_active"):
            chosen = v
            break
    chosen = chosen or (versions[0] if versions else None)
    if chosen and not chosen.get("source_code") and chosen.get("id") is not None:
        full = await tool_resolver.get_tool(int(chosen["id"]))
        chosen = full or chosen
    return chosen


def activity_input(step: dict, value: Any) -> Optional[dict]:
    """The arguments an activity step was called with, from what a run recorded for it.

    A local run records the arguments; a run on Mistral records everything the
    step could read — all the workflow's variables — and handing those to a
    rebuild made the new version answer an input it is never called with.
    """
    from app.services.workflow_engine.step_runners import _resolve_arguments

    template = (step.get("config") or {}).get("arguments") or {}
    if not isinstance(value, dict) or not isinstance(template, dict) or not template:
        return value if isinstance(value, dict) and not template else None
    if set(value) <= set(template):
        return value
    try:
        arguments, missing = _resolve_arguments(template, value, {})
    except Exception as e:  # noqa: BLE001
        logger.debug("Arguments of %s could not be worked out: %s", step.get("id"), e)
        return None
    return None if missing else arguments


def _parsed(preview: str) -> Optional[dict]:
    try:
        value = json.loads(preview or "")
    except (TypeError, ValueError):
        return None                     # cut off: not a value to test anything with
    return value if isinstance(value, dict) else None


async def _code_of(config: dict) -> dict:
    """The code behind an activity step: its Python, or its SQL statement."""
    from app.db_connections import queries

    name, version = config["tool_name"], config.get("tool_version")
    try:
        if queries.is_query_tool(name):
            q = await asyncio.to_thread(queries.get, name)
            return {"code": str(q.get("sql") or "")[:_CODE_BUDGET], "code_kind": "sql"} if q else {}
        record = await _activity_record(name, version)
    except Exception as e:  # noqa: BLE001
        logger.warning("The code of activity %s could not be read: %s", name, e)
        return {}
    if not record:
        return {}
    return {"tool_id": record.get("id"), "code": str(record.get("source_code") or "")[:_CODE_BUDGET]}


async def diagnose(workflow_name: str, base: dict, execution_id: Optional[str]) -> dict:
    """What went wrong in the run being fixed. Never raises; {} when there is nothing to read.

    ``{"unreadable": why}`` when a run was named but could not be read: the turn
    goes on from the instruction, and says so instead of claiming nothing failed."""
    from app.services.workflow_engine import executions

    asked = execution_id
    try:
        execution_id = execution_id or await _latest_execution(workflow_name)
        if not execution_id:
            return {}
        detail = await executions.fetch_execution(execution_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("Could not read run %s for the fix: %s", execution_id, e)
        return {"execution_id": asked, "unreadable": str(e) or type(e).__name__} if asked else {}
    if detail is None:
        return {"execution_id": asked, "unreadable": "the run was not found"} if asked else {}

    steps = [s for s in (base or {}).get("steps") or [] if isinstance(s, dict)]
    failed, code = [], []
    for entry in detail.steps:
        if entry.status != "FAILED" or entry.internal:
            continue
        step = _step_for(entry.name, steps) or {}
        config = step.get("config") or {}
        preview = entry.input_preview or ""
        row = {
            "step_id": step.get("id") or entry.name,
            "step_type": step.get("type"),
            "error": shorten(entry.error),
            # A preview is the start of the value. A repair once "fixed a
            # truncated agent prompt" because the preview it was shown was cut.
            "input_preview": (preview[:_PREVIEW_BUDGET]
                              + ("" if len(preview) < min(_PREVIEW_BUDGET, 1000) else
                                 " …[preview only — the real input was complete, not cut off]")),
        }
        from app.services.workflow_engine import failures

        row["failure_kind"] = failures.kind(entry.error, str(step.get("type") or ""))
        if row["failure_kind"] == failures.TRANSIENT:
            row["note"] = ("NOT a fault of the workflow: " + failures.describe(entry.error)
                           + ". No edit to wiring, templates, conditions or activity code fixes "
                             "this — propose no change for this step.")
        if step.get("type") == "tool" and config.get("tool_name"):
            row["tool_name"] = config["tool_name"]
            row["tool_version"] = config.get("tool_version")
            given = activity_input(step, _parsed(preview))
            if given:
                row["input"] = given
            code.append((row, config))
        failed.append(row)

    for (row, _), found in zip(code, await asyncio.gather(*(_code_of(c) for _, c in code))):
        row.update(found)
    if not failed and detail.error:
        from app.services.workflow_engine import failures

        failed.append({"step_id": None, "error": shorten(detail.error),
                       "failure_kind": failures.kind(detail.error)})
    return {
        "execution_id": execution_id,
        "status": detail.status,
        "error": shorten(detail.error),
        "failed_steps": failed,
        "started_at": detail.start_time,
    }


def mark_outdated(diagnosis: dict, saved_at: Any) -> None:
    """Say so when the workflow was saved again after the failed run started."""
    from app.services.workflow_engine.resume import _utc

    started, saved = _utc(diagnosis.get("started_at")), _utc(str(saved_at or ""))
    if started and saved and saved > started:
        diagnosis["outdated"] = ("The workflow was saved again after this run: what failed may be fixed "
                                 "already. Compare the error with the workflow as it is now.")


def add_recorded_input(diagnosis: dict, base: dict, recorded: Any) -> None:
    """Give each failed activity its exact input, from what the run recorded for the step."""
    if recorded is None:
        return
    steps = {s.get("id"): s for s in (base or {}).get("steps") or [] if isinstance(s, dict)}
    for row in diagnosis.get("failed_steps") or []:
        step = steps.get(row.get("step_id"))
        if step and row.get("tool_name"):
            given = activity_input(step, recorded.variables)
            if given:
                row["input"] = given


def verdict(diagnosis: dict) -> Optional[dict]:
    """The problem to report when no change to the workflow can fix the run; else None."""
    from app.services.workflow_engine import failures
    from app.workflow_revisions import problems

    failed = diagnosis.get("failed_steps") or []
    kinds = {f.get("failure_kind") for f in failed}
    if not failed or not kinds <= {failures.TRANSIENT, failures.GUARDRAIL}:
        return None
    first = failed[0]
    where = f"Step '{first['step_id']}'" if first.get("step_id") else "The run"
    if failures.GUARDRAIL in kinds:
        first = next(f for f in failed if f.get("failure_kind") == failures.GUARDRAIL)
        return problems.make("guardrail", f"Step '{first.get('step_id')}' was refused by its agent's own "
                                          f"guardrail: {first.get('error')}", step_id=first.get("step_id"))
    return problems.make("service_failure", f"{where} failed because {failures.describe(first.get('error'))}. "
                                            f"The error was: {first.get('error')}", step_id=first.get("step_id"))


def diagnosis_record(spec) -> Optional[dict]:
    """What the chat shows about the failed run (no code, no inputs); None when the turn is not about it."""
    d = spec.diagnosis or {}
    if not about_a_fault(spec) or not (d.get("failed_steps") or d.get("unreadable")):
        return None
    return {**{k: d.get(k) for k in ("execution_id", "status", "error", "unreadable") if d.get(k)},
            "outdated": bool(d.get("outdated")),
            "failed_steps": [{k: f.get(k) for k in ("step_id", "step_type", "error", "tool_name", "failure_kind")}
                             for f in d.get("failed_steps") or []]}


def diagnosis_for_prompt(diagnosis: dict) -> str:
    if diagnosis and diagnosis.get("unreadable"):
        return f"(the failed run could not be read: {diagnosis['unreadable']})"
    if not diagnosis or not diagnosis.get("failed_steps"):
        return "(no failed run to fix)"
    shown = {**diagnosis, "failed_steps": [
        # The exact input replaces its cut-off preview, unless it is itself too long to show.
        {k: v for k, v in f.items() if k not in ("tool_id", "input", "input_preview")}
        | ({"input": f["input"]} if f.get("input") and len(json.dumps(f["input"], default=str)) <= _PREVIEW_BUDGET * 2
           else {"input_preview": f.get("input_preview")})
        for f in diagnosis["failed_steps"]]}
    return json.dumps(shown, indent=2, default=str)


# ── The plan ──────────────────────────────────────────────────────────────


def _item(item_id: str, kind: str, title: str, detail: str = "", **extra) -> dict:
    return {"id": item_id, "kind": kind, "title": title.strip()[:200], "detail": detail.strip()[:600],
            "status": "pending", "note": "", **extra}


def _op_title(op: dict) -> str:
    kind = op.get("op")
    sid = op.get("step_id") or (op.get("step") or {}).get("id") or ""
    return {
        "add_step": f"Add step '{sid}'",
        "remove_step": f"Remove step '{sid}'",
        "update_step": f"Update step '{sid}'",
        "rename_step": f"Rename '{sid}' to '{op.get('new_id')}'",
        "move_step": f"Move step '{sid}'",
        "set_next_steps": f"Reconnect step '{sid}'",
        "set_parallel_group": "Change which steps run in parallel",
        "set_entry_step": f"Start the workflow at '{sid}'",
        "update_workflow": "Update the workflow description",
        "upsert_input": f"Declare run input '{(op.get('field') or {}).get('name', '')}'",
        "remove_input": f"Remove run input '{op.get('name', '')}'",
    }.get(kind, str(kind or "Edit").replace("_", " ").capitalize())


def build_plan(spec) -> list[dict]:
    """One item per workflow edit, per code fix, then the checks that close the turn."""
    plan: list[dict] = []
    for i, op in enumerate(spec.operations):
        plan.append(_item(f"op{i}", "workflow", _op_title(op), str(op.get("reason") or ""), op_index=i))
    for i, fix in enumerate(spec.code_fixes):
        plan.append(_item(f"code{i}", "code",
                          f"Fix the code of activity '{fix.get('tool_name')}'",
                          f"{fix.get('problem', '')} → {fix.get('change', '')}".strip(" →"),
                          fix_index=i, step_id=fix.get("step_id")))
    plan.append(_item("validate", "check", "Check the workflow still runs",
                      "The same structural checks and workflow rules as publishing."))
    if any(f.get("failure_kind") == "design" and f.get("step_id")
           for f in (spec.diagnosis or {}).get("failed_steps") or []) and about_a_fault(spec):
        plan.append(_item("proof", "check", "Try the fix on the step that failed",
                          "Runs that step again with exactly what it was given."))
    plan.append(_item("propose", "check", "Prepare the change for your review",
                      "Nothing is saved until you apply it."))
    return plan


def publish(ctx, spec) -> None:
    """Send the whole plan; the UI replaces its copy with the latest one."""
    ctx.emit("fix_plan", {"items": spec.plan, "diagnosis": diagnosis_record(spec)})


def mark(ctx, spec, item_id: str, status: str, note: str = "") -> None:
    for item in spec.plan:
        if item["id"] == item_id:
            if item["status"] == status and (not note or item.get("note") == note):
                return
            item["status"] = status
            if note:
                item["note"] = note[:1200]
            publish(ctx, spec)
            return


def item_for(spec, *, op_index: Optional[int] = None, fix_index: Optional[int] = None) -> Optional[dict]:
    for item in spec.plan:
        if op_index is not None and item.get("op_index") == op_index:
            return item
        if fix_index is not None and item.get("fix_index") == fix_index:
            return item
    return None


def clean_code_fixes(raw: Any, base: dict) -> list[dict]:
    """The model's code fixes, kept only for activities the workflow actually runs."""
    tools = {(s.get("config") or {}).get("tool_name"): s.get("id")
             for s in (base or {}).get("steps") or [] if s.get("type") == "tool"}
    out, seen = [], set()
    for fix in raw if isinstance(raw, list) else []:
        if not isinstance(fix, dict):
            continue
        name = str(fix.get("tool_name") or "").strip()
        if name not in tools or name in seen:
            continue
        change = str(fix.get("change") or "").strip()
        if not change:
            continue
        seen.add(name)
        out.append({"tool_name": name, "step_id": fix.get("step_id") or tools[name],
                    "problem": str(fix.get("problem") or "").strip()[:600], "change": change[:2000]})
    return out[:5]
