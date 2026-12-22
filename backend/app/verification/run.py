"""
Verifying one workflow version end to end (design §11.2–11.5).

``verify(workflow, version)`` runs every active scenario of the workflow on the
version's definition and returns (and stores) the report::

    {"run_id", "workflow", "version", "status": "passed" | "failed",
     "environment": {connections: [{connection, mode, reason}]},
     "scenarios": [outcome, …], "coverage": {covered, missing},
     "untrusted": [expectations whose provenance a promotion does not accept],
     "isolation": "process" | "docker" | …, "attributions": [...]}

Each scenario, in order:

1. a copy of every copied connection (its own when the workflow writes);
2. its preconditions bound to rows of the copy, its ``setup`` applied, its run
   input built from the bindings;
3. the tables the version writes, and the scenario's expected and forbidden
   effects, snapshotted;
4. the workflow run through the local engine inside a verification context
   (copy / replay / simulate per connection, frozen clock, scripted reviews);
5. the tables snapshotted again and diffed; outputs, decisions, effects,
   no-effects and text checked; every write re-sent with its idempotency key
   and the tables checked again for no change. An unmet expectation fails the
   scenario only when it is trusted (computed from the bound rows, approved by
   a person); a model's own is ``advisory``;
6. each problem attributed (``attribution``) and the copy dropped.

A scenario whose precondition finds no rows, or whose copy cannot be made, is
**inconclusive**: it does not pass, and it is attributed to the verification
data, never to a step.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from app.database import SessionLocal
from app.verification import assertions, attribution, effects as step_effects, environment, scenarios
from app.verification.context import VerificationContext, enabled
from app.verification.models import VerificationRunRecord

logger = logging.getLogger(__name__)


class VerificationError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def definition_for(workflow: str, version: Optional[int]) -> tuple[Any, int]:
    """The definition of ``version``, or the working definition recorded as a version."""
    from app.services.workflow_engine import engine
    from app.services.workflow_engine.models import WorkflowDefinition
    from app.workflow_revisions import store

    if version is not None:
        found = store.get_version(workflow, int(version))
        if found is None:
            raise VerificationError(f"{workflow} has no version {version}.")
        return WorkflowDefinition(**found["definition"]), int(version)
    current = engine.get_workflow(workflow)
    if current is None:
        raise VerificationError(f"No workflow {workflow}.")
    number = store.record_version(workflow, current, source="verification", label="Verified")
    return current, int(number)


def isolation() -> str:
    """The runner's isolation for code steps: process (in this backend) or the service's."""
    from app import runner_client

    if not runner_client.remote():
        return "process"
    try:
        import httpx

        from app.config import settings

        body = httpx.get(f"{settings.RUNNER_URL.rstrip('/')}/v1/health", timeout=5).json()
        return str(body.get("isolation") or "unknown")
    except Exception:  # noqa: BLE001
        return "unknown"


# ── One scenario ──────────────────────────────────────────────────────────


def _watched(definition, scenario: dict, plan: environment.Plan) -> dict[str, set]:
    """connection → tables to snapshot: what the version writes, plus the scenario's
    expected and forbidden effects (on the scenario's connection)."""
    out: dict[str, set] = {c: set(t) for c, t in step_effects.written_tables(definition).items()
                           if c in plan.copied}
    default = scenario.get("connection") or plan.default_sql_connection
    expect = scenario.get("expect") or {}
    for e in expect.get("effects") or []:
        conn = e.get("connection") or default
        if conn in plan.copied:
            out.setdefault(conn, set()).add(e["entity"].lower())
    for name in expect.get("no_effects") or []:
        if default in plan.copied:
            out.setdefault(default, set()).add(name.lower())
    return out


def _snapshots(copy_set: str, watched: dict[str, set]) -> dict:
    return {conn: assertions.snapshot(environment.copy_url(copy_set, conn), sorted(tables))
            for conn, tables in watched.items() if tables}


def _apply_setup(scenario: dict, bindings: dict, copy_set: Optional[str], default: Optional[str]) -> None:
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    for item in scenario.get("setup") or []:
        conn = item.get("connection") or scenario.get("connection") or default
        url = environment.copy_url(copy_set, conn) if copy_set and conn else None
        if not url:
            raise scenarios.BindError(f"Setup needs a copy of {conn or 'the database'}; there is none.")
        engine = create_engine(url, poolclass=NullPool)
        try:
            with engine.begin() as c:
                c.execute(text(item["sql"]), scenarios.resolve(item.get("params") or {}, bindings))
        finally:
            engine.dispose()


async def run_scenario(workflow: str, definition, version: int, scenario: dict, plan: environment.Plan,
                       *, run_id: str, shared_copy: Optional[str] = None) -> dict:
    """Run and check one scenario. Never raises for the scenario's own failures."""
    from app.services.workflow_engine import engine

    kinds = {sid: e.kind for sid, e in step_effects.of_definition(definition).items()}
    by_step = step_effects.of_definition(definition)
    outcome: dict = {"id": scenario["id"], "title": scenario.get("title"), "source": scenario.get("source"),
                     "passed": False, "inconclusive": False, "problems": [], "warnings": [],
                     "advisory": [], "attributions": [], "matched_rules": {}, "wrote": [], "effects": {},
                     "provenance": scenarios.expectations(scenario), "modes": plan.modes}
    base = scenarios.trust(scenario)

    def fail(problem: str, blame: dict) -> None:
        outcome["problems"].append(problem)
        outcome["attributions"].append(blame)

    def expected(provenance: str, problem: str, blame: dict) -> None:
        """An unmet expectation: a failure when it is computed or approved; a model's
        own expectation is advisory — reported, never failing the scenario."""
        if scenarios.trusted(provenance):
            fail(problem, blame)
        else:
            outcome["advisory"].append(problem)
            outcome["warnings"].append(f"model-written expectation not met (advisory): {problem}")

    writes = any(e.writes_data for e in by_step.values())
    copy_set, own_copy = shared_copy, False
    try:
        if plan.copied and (writes or shared_copy is None):
            copy_set, problems = await asyncio.to_thread(environment.provision, plan, scenarios=[scenario])
            own_copy = True
            if problems:
                outcome["inconclusive"] = True
                for p in problems:
                    fail(f"no copy of {p['connection']}: {p['error']}", attribution.for_data(
                        f"the copy of {p['connection']} could not be made: {p['error']}"))
                return outcome
        default_conn = scenario.get("connection") or plan.default_sql_connection
        try:
            bindings = await asyncio.to_thread(scenarios.bind, scenario, copy_set=copy_set,
                                               connection=default_conn)
            await asyncio.to_thread(_apply_setup, scenario, bindings, copy_set, default_conn)
            run_input = scenarios.build_input(scenario, bindings)
        except scenarios.BindError as e:
            outcome["inconclusive"] = True
            fail(str(e), attribution.for_data(str(e)))
            return outcome
        except scenarios.ScenarioError as e:
            outcome["inconclusive"] = True
            fail(f"the scenario is malformed: {e}", attribution.for_data(f"the scenario is malformed: {e}"))
            return outcome
        outcome["bindings"] = {k: (v if not isinstance(v, list) else f"{len(v)} rows")
                               for k, v in bindings.items()}
        outcome["input"] = run_input

        watched = _watched(definition, scenario, plan)
        before = await asyncio.to_thread(_snapshots, copy_set, watched) if copy_set else {}
        check = VerificationContext(
            run_id=run_id, scenario_id=scenario["id"], workflow=workflow, version=version, copy_set=copy_set,
            recording_set=plan.recording_set, modes=plan.modes, default_mode="simulate",
            as_of=scenario.get("as_of") or _now().replace(microsecond=0).isoformat(),
            reviews=scenario.get("reviews") or {})
        execution_id = f"verify-{run_id[:8]}-{scenario['id']}"[:80] + f"-{uuid.uuid4().hex[:6]}"
        outcome["execution_id"] = execution_id
        try:
            with enabled(check):
                run = await engine.execute_workflow(workflow, dict(run_input), execution_id=execution_id,
                                                    wait_for_result=True,
                                                    definition=definition.model_copy(deep=True), version=version)
        except Exception as e:  # noqa: BLE001 — a crash is the scenario's failure
            fail(f"the run crashed: {type(e).__name__}: {e}",
                 {"target": "workflow", "step": None, "kind": "", "reason": str(e)[:300]})
            return outcome
        after = await asyncio.to_thread(_snapshots, copy_set, watched) if copy_set else {}
        changes = {conn: assertions.diff(before.get(conn) or {}, after.get(conn) or {}) for conn in after}
        outcome["effects"] = {conn: {t: {"inserted": len(c["inserted"]), "updated": len(c["updated"]),
                                         "deleted": len(c["deleted"]), "count_delta": c["count_delta"]}
                                     for t, c in ch.items()} for conn, ch in changes.items()}
        status = str(getattr(run.status, "value", run.status)).upper()
        outcome["status"] = status
        variables = run.variables or {}
        results = {r.step_id: r for r in run.step_results}
        steps = {s.id: s for s in definition.steps}

        # The run itself.
        for r in run.step_results:
            if r.status == "failed":
                fail(f"step '{r.step_id}' failed: {(r.error or '')[:300]}",
                     attribution.for_failed_step(r.step_id, kinds, r.error or ""))
        expect = scenario.get("expect") or {}
        if status != expect.get("status", "COMPLETED") and not any(r.status == "failed" for r in run.step_results):
            reason = (run.result or {}).get("error") if isinstance(run.result, dict) else None
            fail(f"the run ended {status.lower()}" + (f": {reason}" if reason else "")
                 + f", expected {expect.get('status', 'COMPLETED').lower()}",
                 {"target": "workflow", "step": None, "kind": "", "reason": str(reason or status)[:300]})

        # Decisions: what ran, re-checked against its own table, and what the scenario expects.
        for sid, r in results.items():
            step = steps.get(sid)
            if step is None or not (step.config or {}).get("decision_table") or r.status != "completed":
                continue
            if isinstance(r.output, dict) and r.output.get("matched_rules") is not None:
                outcome["matched_rules"][sid] = list(r.output.get("matched_rules") or [])
            problem = assertions.recheck_decision(step, variables, r.output)
            if problem:
                fail(f"decision '{sid}': {problem}", attribution.for_decision(sid, problem))
        for sid, want in (expect.get("decisions") or {}).items():
            r = results.get(sid)
            if r is None or r.status != "completed":
                expected(scenarios.decision_provenance(scenario, sid, want), f"decision '{sid}' did not run",
                         attribution.for_decision(sid, "the step did not run"))
                continue
            step = steps.get(sid)
            record = ((step.config or {}).get("output_record") if step else None)
            got = (r.output or {}).get(record) if record and isinstance(r.output, dict) else r.output
            for field_name, raw in (want or {}).items():
                value = scenarios.resolve(raw, bindings)
                actual = (got or {}).get(field_name, assertions.MISSING) if isinstance(got, dict) else assertions.MISSING
                problem = assertions.check_value(actual, value)
                if problem:
                    expected(scenarios.decision_provenance(scenario, sid, raw),
                             f"decision '{sid}'.{field_name} {problem}",
                             attribution.for_decision(sid, f"{field_name} {problem}"))

        # Outputs.
        for path, raw in (expect.get("outputs") or {}).items():
            want = scenarios.resolve(raw, bindings)
            problem = assertions.check_value(assertions.lookup(variables, path), want)
            if problem:
                expected(scenarios._provenance_of(raw, base), f"{path} {problem}",
                         attribution.for_output(path, kinds, problem))

        # Effects (copied connections: row level; simulated: by the calls made).
        outcome["wrote"] = sorted({j["step_id"] for j in check.journal if j.get("status") == "success"
                                   and j.get("step_id")})
        default_changes = changes.get(default_conn) if default_conn else None
        for e in expect.get("effects") or []:
            conn = e.get("connection") or default_conn
            resolved = {**e, "where": scenarios.resolve(e.get("where") or {}, bindings),
                        "values": scenarios.resolve(e.get("values") or {}, bindings)}
            if conn in changes:
                problem = assertions.check_effect(resolved, changes[conn])
            else:
                wrote_table = any(j.get("status") == "success" and e["entity"].lower() in
                                  (by_step.get(j.get("step_id")) or step_effects.StepEffects("", "")).writes
                                  for j in check.journal)
                problem = None if wrote_table else f"{e['entity']}: no {e['action']} was made (simulated)"
                outcome["warnings"].append(f"{e['action']} {e['entity']} checked by the calls made, not the "
                                           f"rows ({conn} is not copied)")
            if problem:
                expected(scenarios.effect_provenance(scenario, e), problem,
                         attribution.for_effect(e["entity"], conn, by_step, problem))
        for table in expect.get("no_effects") or []:
            if default_changes is None:
                outcome["warnings"].append(f"no change to {table} not checked ({default_conn} is not copied)")
                continue
            problem = assertions.check_no_effect(table, default_changes)
            if problem:
                expected(base, problem, attribution.for_effect(table, default_conn, by_step, problem))

        # Text.
        for item in expect.get("text") or []:
            value = assertions.lookup(variables, item["path"])
            if value is assertions.MISSING or not isinstance(value, str) or not value.strip():
                message = f"{item['path']} has no text to check"
                if item.get("required"):
                    expected(base, message, attribution.for_output(item["path"], kinds, "is empty"))
                else:
                    outcome["warnings"].append(message)
                continue
            verdict = await assertions.judge_text(value, item["rubric"])
            if verdict.get("pass") is False:
                message = f"{item['path']} fails \"{item['rubric']}\": {verdict.get('reason')}"
                if item.get("required"):
                    expected(base, message, attribution.for_output(item["path"], kinds, "fails its rubric"))
                else:
                    outcome["warnings"].append(message)
            elif verdict.get("pass") is None:
                outcome["warnings"].append(f"{item['path']}: {verdict.get('reason')}")

        # Idempotency: every write re-sent with its key changes nothing (§11.4, I7).
        if expect.get("idempotent", True) and copy_set and not outcome["problems"]:
            outcome["idempotency"] = await _resend(check, copy_set, watched, after)
            for problem in outcome["idempotency"]["problems"]:
                step = problem.get("step")
                fail(f"re-sent write: {problem['reason']}",
                     {"target": attribution._TARGET_BY_KIND.get(kinds.get(step or "", ""), "data_step"),
                      "step": step, "kind": kinds.get(step or "", ""), "reason": problem["reason"]})
        outcome["passed"] = not outcome["problems"]
        return outcome
    finally:
        if own_copy and copy_set:
            await asyncio.to_thread(environment.drop, copy_set)


async def _resend(check: VerificationContext, copy_set: str, watched: dict, after: dict) -> dict:
    """Re-send every successful write of the run with the same context (so the same
    idempotency key) and check the copy did not change again."""
    from app.gateway import client

    again = dataclasses.replace(check, resending=True, journal=[])
    sent, problems = 0, []
    with enabled(again):
        for entry in check.journal:
            if entry.get("status") != "success" or entry.get("mode") != "copy":
                continue
            sent += 1
            envelope = await asyncio.to_thread(client.invoke_sync, entry["ref"], entry["args"], entry["ctx"],
                                               item_key=entry.get("item_key"), op_version=entry.get("op_version"))
            if envelope.get("status") != "success":
                problems.append({"step": entry.get("step_id"),
                                 "reason": f"{entry['ref']} failed when re-sent: {envelope.get('message')}"})
            elif not envelope.get("idempotent_replay") and not assertions.same(envelope.get("data"), entry.get("data")):
                problems.append({"step": entry.get("step_id"),
                                 "reason": f"{entry['ref']} returned different data when re-sent"})
    final = await asyncio.to_thread(_snapshots, copy_set, watched)
    for conn in final:
        changed = assertions.diff(after.get(conn) or {}, final[conn])
        for table, c in changed.items():
            writers = [j.get("step_id") for j in check.journal if j.get("connection") == conn]
            problems.append({"step": writers[-1] if writers else None,
                             "reason": f"{table} changed again ({len(c['inserted'])} added, {len(c['updated'])} "
                                       f"changed, {len(c['deleted'])} removed): a write was applied twice"})
    return {"resent": sent, "problems": problems}


# ── A whole verification ──────────────────────────────────────────────────


def _store(record_id: str, **fields) -> None:
    db = SessionLocal()
    try:
        row = db.get(VerificationRunRecord, record_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, json.dumps(value, default=str) if key == "report" else value)
        db.commit()
    finally:
        db.close()


async def verify(workflow: str, *, version: Optional[int] = None, scenario_ids: Optional[list] = None,
                 scenario_list: Optional[list] = None,
                 progress: Optional[Callable[[dict], None]] = None) -> dict:
    """Verify ``version`` (default: the working definition, recorded as a version)."""
    from app.config import settings

    definition, version = await asyncio.to_thread(definition_for, workflow, version)
    if scenario_list is not None:
        chosen = [scenarios.normalise(s) for s in scenario_list]
    else:
        chosen = await asyncio.to_thread(scenarios.list_for, workflow)
        if scenario_ids:
            chosen = [s for s in chosen if s["id"] in set(scenario_ids)]
    if not chosen:
        raise VerificationError(f"{workflow} has no scenarios to verify. Add or generate some first.")
    plan = await asyncio.to_thread(environment.plan, definition, workflow,
                                   extra_connections=[s["connection"] for s in chosen if s.get("connection")])
    run_id = uuid.uuid4().hex
    db = SessionLocal()
    try:
        db.add(VerificationRunRecord(id=run_id, workflow=workflow, version=version, kind="verification",
                                     status="running", report="{}", started_at=_now()))
        db.commit()
    finally:
        db.close()

    def emit(event: dict) -> None:
        if progress is not None:
            try:
                progress(event)
            except Exception:  # noqa: BLE001 — progress never breaks a verification
                pass

    emit({"type": "start", "run_id": run_id, "version": version, "scenarios": len(chosen),
          "environment": plan.to_dict()})
    effects_by_step = step_effects.of_definition(definition)
    writes = any(e.writes_data for e in effects_by_step.values())
    shared, shared_problems = (None, [])
    if plan.copied and not writes:
        shared, shared_problems = await asyncio.to_thread(environment.provision, plan, scenarios=chosen)
    gate = asyncio.Semaphore(max(1, int(getattr(settings, "VERIFY_PARALLEL", 4) or 1)))

    async def one(scenario: dict) -> dict:
        async with gate:
            emit({"type": "scenario_start", "id": scenario["id"]})
            if shared_problems:
                outcome = {"id": scenario["id"], "passed": False, "inconclusive": True,
                           "problems": [f"no copy: {p['error']}" for p in shared_problems],
                           "attributions": [attribution.for_data(str(p["error"])) for p in shared_problems]}
            else:
                outcome = await run_scenario(workflow, definition, version, scenario, plan, run_id=run_id,
                                             shared_copy=shared)
            emit({"type": "scenario", "id": scenario["id"], "passed": outcome.get("passed"),
                  "problems": outcome.get("problems"), "inconclusive": outcome.get("inconclusive")})
            return outcome

    try:
        outcomes = await asyncio.gather(*(one(s) for s in chosen))
    except Exception as e:  # noqa: BLE001 — the run record says why
        await asyncio.to_thread(_store, run_id, status="error", finished_at=_now(),
                                report={"error": f"{type(e).__name__}: {e}"})
        raise
    finally:
        if shared:
            await asyncio.to_thread(environment.drop, shared)

    targets = scenarios.coverage_targets(definition)
    coverage = scenarios.covered(targets, list(outcomes))
    untrusted = [{"scenario": s["id"], **e} for s in chosen for e in scenarios.expectations(s)
                 if e["provenance"] not in scenarios.TRUSTED]
    has_code = any(e.kind == "code" for e in effects_by_step.values())
    report = {
        "run_id": run_id, "workflow": workflow, "version": version,
        "status": "passed" if outcomes and all(o.get("passed") for o in outcomes) else "failed",
        "environment": plan.to_dict(), "scenarios": list(outcomes),
        "passed": sum(1 for o in outcomes if o.get("passed")), "total": len(outcomes),
        "inconclusive": sum(1 for o in outcomes if o.get("inconclusive")),
        "coverage": {**coverage, "targets": targets}, "untrusted": untrusted,
        # E7: steps that change data and that no passing scenario reached.
        "diagnostics": [{"code": "E7", "severity": "warning", "node": t["step"],
                         "message": f"{t['step']} changes data, and no passing test scenario reached it.",
                         "fix": "Add a scenario whose input takes the branch that leads to it."}
                        for t in targets if t["kind"] == "effect" and t["id"] in coverage.get("missing", [])],
        # Model-written expectations that were not met: reported, never failing.
        "advisory": sum(len(o.get("advisory") or []) for o in outcomes),
        "isolation": isolation() if has_code else None, "has_code": has_code,
        "attributions": [a for o in outcomes for a in o.get("attributions") or []],
        "finished_at": _now().isoformat(),
    }
    await asyncio.to_thread(_store, run_id, status=report["status"], finished_at=_now(),
                            isolation=report["isolation"], report=report)
    emit({"type": "done", "run_id": run_id, "status": report["status"], "passed": report["passed"],
          "total": report["total"]})
    return report


def get_report(run_id: str) -> Optional[dict]:
    db = SessionLocal()
    try:
        row = db.get(VerificationRunRecord, run_id)
        if row is None:
            return None
        try:
            report = json.loads(row.report or "{}")
        except ValueError:
            report = {}
        return {"run_id": row.id, "workflow": row.workflow, "version": row.version, "kind": row.kind,
                "status": row.status, "isolation": row.isolation,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "finished_at": row.finished_at.isoformat() if row.finished_at else None, **report,
                "stored_status": row.status}
    finally:
        db.close()


def latest(workflow: str, version: int, *, kind: str = "verification") -> Optional[dict]:
    db = SessionLocal()
    try:
        row = (db.query(VerificationRunRecord)
               .filter(VerificationRunRecord.workflow == workflow, VerificationRunRecord.version == version,
                       VerificationRunRecord.kind == kind, VerificationRunRecord.status != "running")
               .order_by(VerificationRunRecord.started_at.desc()).first())
        return get_report(row.id) if row else None
    finally:
        db.close()


def list_runs(workflow: str, *, kind: Optional[str] = None, limit: int = 50) -> list[dict]:
    db = SessionLocal()
    try:
        q = db.query(VerificationRunRecord).filter(VerificationRunRecord.workflow == workflow)
        if kind:
            q = q.filter(VerificationRunRecord.kind == kind)
        rows = q.order_by(VerificationRunRecord.started_at.desc()).limit(limit).all()
        out = []
        for r in rows:
            try:
                report = json.loads(r.report or "{}")
            except ValueError:
                report = {}
            out.append({"run_id": r.id, "version": r.version, "kind": r.kind, "status": r.status,
                        "started_at": r.started_at.isoformat() if r.started_at else None,
                        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                        "passed": report.get("passed"), "total": report.get("total"),
                        "live_execution_id": r.live_execution_id})
        return out
    finally:
        db.close()


# ── The build's own test runs (design §11.3) ──────────────────────────────


@contextlib.asynccontextmanager
async def build_environment(workflow: str, definition, *, scenario_name: str = ""):
    """For the planner's dry runs: with ``VERIFY_ON_COPIES`` on, a verification
    context on fresh copies of the databases the workflow uses (each scenario its
    own copy, dropped afterwards), so writes really run and reads see real rows.
    Yields ``None`` when off, or when no database can be copied — the caller
    then runs a plain dry run, as before."""
    from app.config import settings

    if not getattr(settings, "VERIFY_ON_COPIES", False) or definition is None:
        yield None
        return
    plan_ = await asyncio.to_thread(environment.plan, definition, workflow)
    copy_set = None
    if plan_.copied:
        copy_set, problems = await asyncio.to_thread(environment.provision, plan_)
        if problems:
            logger.warning("Build dry run of %s without copies: %s", workflow,
                           "; ".join(f"{p['connection']}: {p['error']}" for p in problems))
            await asyncio.to_thread(environment.drop, copy_set)
            yield None
            return
    check = VerificationContext(
        run_id=f"build-{uuid.uuid4().hex[:12]}", scenario_id=scenario_name[:60] or "build", workflow=workflow,
        version=None, copy_set=copy_set, recording_set=plan_.recording_set, modes=plan_.modes,
        default_mode="simulate", as_of=_now().replace(microsecond=0).isoformat())
    try:
        yield check
    finally:
        if copy_set:
            await asyncio.to_thread(environment.drop, copy_set)
