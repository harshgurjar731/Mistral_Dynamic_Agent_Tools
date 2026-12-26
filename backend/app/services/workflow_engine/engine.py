"""
Workflow Engine — DAG executor for multi-step agent pipelines.
Follows Mistral Beta Workflows API patterns.
Uses SQLite for workflow definition persistence.
Supports both sequential steps and parallel groups (asyncio.gather).
"""

import json
import uuid
import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Column, String, Text, DateTime, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from app.config import settings
from app.services.workflow_engine.models import (
    WorkflowDefinition, WorkflowRun, WorkflowStatus, StepResult, StepType,
)
from app.services.workflow_engine.step_runners import run_step
from app.services.workflow_engine import execution_logs

logger = logging.getLogger(__name__)

# ── SQLite persistence for workflow definitions ────────────────────────────

_Base = declarative_base()

from app.db_tuning import engine_kwargs, tune  # noqa: E402

_engine = create_engine(settings.DATABASE_URL, **engine_kwargs(settings.DATABASE_URL))
tune(_engine)
_Session = sessionmaker(bind=_engine, autocommit=False, autoflush=False)


class _WorkflowRecord(_Base):
    __tablename__ = "workflow_definitions"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)
    name = Column(String, primary_key=True, index=True)
    definition_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class _DeletedWorkflowRecord(_Base):
    """Names of workflows deleted here that may still exist on the Mistral server.

    A Mistral-hosted workflow is archived there rather than destroyed, and the
    workflow list merges in remote workflows it has no local record for — so
    without this, a deleted workflow would reappear as a remote-only entry.
    """
    __tablename__ = "deleted_workflows"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)
    name = Column(String, primary_key=True)
    deleted_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


# Create table if it doesn't exist
try:
    _Base.metadata.create_all(bind=_engine)
    logger.info("Workflow definitions table ready.")
except Exception as e:
    logger.error("Failed to create workflow_definitions table: %s", e)


# ── In-memory execution store (fast, ephemeral) ───────────────────────────
_execution_store: dict[str, WorkflowRun] = {}

# Stop requests for in-flight local runs, keyed by execution id.
# The value is the terminal status to settle on, which is what distinguishes a
# graceful cancel from a hard terminate: both stop the DAG walk at the next step
# boundary, but they are reported differently and a cancelled run keeps whatever
# partial output it had produced.
_stop_requests: dict[str, WorkflowStatus] = {}


def request_stop(execution_id: str, terminate: bool = False) -> bool:
    """Ask an in-flight local run to stop at the next step boundary.

    Returns False when there is nothing to stop. Steps are not interrupted
    mid-flight — an agent call already in progress runs to completion — because
    the step runners own external calls whose cancellation semantics we do not
    control.
    """
    run = _execution_store.get(execution_id)
    if not run or run.status not in (WorkflowStatus.PENDING, WorkflowStatus.RUNNING):
        return False
    _stop_requests[execution_id] = (
        WorkflowStatus.TERMINATED if terminate else WorkflowStatus.CANCELLED
    )
    logger.info(
        "Stop requested for local execution %s (%s)",
        execution_id, "terminate" if terminate else "cancel",
    )
    return True


def _consume_stop_request(execution_id: str) -> Optional[WorkflowStatus]:
    return _stop_requests.pop(execution_id, None)


def _running_result(step_id: str) -> StepResult:
    """A placeholder row published the moment a step starts.

    Overwritten in place by the real result when the step settles, so the list
    stays one row per step while still showing what is in flight.
    """
    return StepResult(
        step_id=step_id,
        status="running",
        started_at_ms=datetime.now(timezone.utc).timestamp() * 1000,
    )


# ── CRUD helpers ──────────────────────────────────────────────────────────

_RECORD_ONLY = {"created_at", "updated_at"}


def _utc_iso(value) -> Optional[str]:
    """A stored (naive, UTC) datetime as ISO 8601 with an explicit Z."""
    if not value:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat() + "Z"


def _from_record(record) -> WorkflowDefinition:
    definition = WorkflowDefinition(**json.loads(record.definition_json))
    definition.created_at = _utc_iso(record.created_at)
    definition.updated_at = _utc_iso(record.updated_at)
    return definition


def save_workflow(definition: WorkflowDefinition) -> str:
    """Upsert a workflow definition to SQLite. Returns workflow name."""
    forget_deleted_workflow(definition.name)
    try:
        # The run form is built from input_schema: keep it accurate whatever
        # edited the workflow (app.workflow_inputs.designer).
        from app.workflow_inputs.designer import finalise_definition

        finalise_definition(definition)
    except Exception as e:  # noqa: BLE001 — never block a save over the run form
        logger.warning("Input schema check skipped for '%s': %s", definition.name, e)
    payload = definition.model_dump_json(exclude=_RECORD_ONLY)
    with _Session() as db:
        record = db.get(_WorkflowRecord, definition.name)
        if record:
            record.definition_json = payload
            record.updated_at = datetime.now(timezone.utc)
        else:
            record = _WorkflowRecord(
                name=definition.name,
                definition_json=payload,
            )
            db.add(record)
        db.commit()
    logger.info("Workflow '%s' saved to SQLite (%d steps)", definition.name, len(definition.steps))

    _annotate_workflow(definition)
    return definition.name


def _annotate_workflow(definition: WorkflowDefinition) -> None:
    """Classify the workflow against the ontology. Best effort.

    Done on save rather than publish so a draft is findable in the graph while
    it is still being built — and re-run on every save, because the steps are
    what the classification reads and those are exactly what editing changes.
    """
    try:
        from app.catalog import tagging

        # Step ids and their agent/tool references say what a workflow actually
        # does; its name is frequently generic ("demo1") and its description
        # optional.
        step_text = " ".join(
            " ".join(filter(None, [
                step.id.replace("_", " "),
                step.description or "",
                str(step.config.get("agent_id", "")),
                str(step.config.get("tool_name", "")),
                str(step.config.get("query_template", ""))[:200],
            ]))
            for step in definition.steps
        )
        tagging.annotate_workflow(
            definition.name,
            description=definition.description or "",
            step_text=step_text,
        )
    except Exception as e:
        logger.debug("Workflow annotation skipped for '%s': %s", definition.name, e)


def get_workflow(name: str) -> Optional[WorkflowDefinition]:
    """Fetch a workflow definition from SQLite by name."""
    with _Session() as db:
        record = db.get(_WorkflowRecord, name)
        if not record:
            return None
        try:
            return _from_record(record)
        except Exception as e:
            logger.error("Failed to deserialise workflow '%s': %s", name, e)
            return None


def list_workflows() -> list[WorkflowDefinition]:
    """List all workflow definitions from SQLite."""
    with _Session() as db:
        records = db.query(_WorkflowRecord).all()
        workflows = []
        for r in records:
            try:
                workflows.append(_from_record(r))
            except Exception as e:
                logger.warning("Skipping malformed workflow record '%s': %s", r.name, e)
        return workflows


def delete_workflow(name: str) -> bool:
    """Delete a workflow definition from SQLite and remember that it was deleted."""
    with _Session() as db:
        record = db.get(_WorkflowRecord, name)
        if record:
            db.delete(record)
        if not db.get(_DeletedWorkflowRecord, name):
            db.add(_DeletedWorkflowRecord(name=name))
        db.commit()
        return record is not None


def deleted_workflow_names() -> set[str]:
    with _Session() as db:
        return {r.name for r in db.query(_DeletedWorkflowRecord).all()}


def forget_deleted_workflow(name: str) -> None:
    """A workflow of this name was created again; stop hiding it."""
    with _Session() as db:
        record = db.get(_DeletedWorkflowRecord, name)
        if record:
            db.delete(record)
            db.commit()


def _visible_names() -> Optional[set[str]]:
    """Workflow names the caller's workspace owns; None outside a workspace.

    The execution store is in memory, so the database's workspace filter does
    not reach it: a run is visible when its workflow is.
    """
    from app.auth.context import current_workspace_id

    if not current_workspace_id():
        return None
    with _Session() as db:
        return {row[0] for row in db.query(_WorkflowRecord.name).all()}


def _with_history(live: list[WorkflowRun], stored: list[WorkflowRun]) -> list[WorkflowRun]:
    """Live runs, plus recorded ones no longer in memory (earlier processes)."""
    seen = {r.execution_id for r in live}
    return live + [r for r in stored if r.execution_id not in seen]


def get_execution(execution_id: str) -> Optional[WorkflowRun]:
    """An execution by id: the live run, else its record (workspace-scoped)."""
    run = _execution_store.get(execution_id)
    if run is not None:
        names = _visible_names()
        if names is not None and run.workflow_name not in names:
            return None
        return run
    from app.services.workflow_engine import run_history

    return run_history.load(execution_id)


def list_executions() -> list[WorkflowRun]:
    """The workflow executions the caller may see, live and recorded."""
    from app.services.workflow_engine import run_history

    names = _visible_names()
    runs = list(_execution_store.values())
    live = runs if names is None else [r for r in runs if r.workflow_name in names]
    return _with_history(live, run_history.recent())


def list_executions_for_workflow(workflow_name: str) -> list[WorkflowRun]:
    """List executions for a specific workflow, sorted by start_time descending."""
    from app.services.workflow_engine import run_history

    names = _visible_names()
    if names is not None and workflow_name not in names:
        return []
    executions = _with_history(
        [r for r in _execution_store.values() if r.workflow_name == workflow_name],
        run_history.recent(workflow_name),
    )
    return sorted(executions, key=lambda x: x.start_time or datetime.min.replace(tzinfo=timezone.utc), reverse=True)


# ── DAG Execution (hybrid sequential + parallel) ─────────────────────────

class VersionBlocked(RuntimeError):
    """The workflow's live version may not start runs (design §13.2, BLOCK_ON_BREAKING_DRIFT)."""


async def execute_workflow(
    workflow_name: str,
    input_vars: dict,
    execution_id: Optional[str] = None,
    wait_for_result: bool = False,
    *,
    definition: Optional[WorkflowDefinition] = None,
    version: Optional[int] = None,
    use_draft: bool = False,
    resume=None,
) -> WorkflowRun:
    """Execute a workflow, traced on Mistral as one trace per execution.

    The trace id is derived from the execution id (see
    ``app.observability.tracing``), and every step, rule verdict, tool call and
    model call of the run nests under this root span.

    Which definition runs (design §12.5): ``definition`` when given (a
    verification of one version); else the workflow's **live** version when it
    has one — a promoted workflow always runs the version that passed its gate —
    unless ``use_draft`` (a person's test run) or a dry run; else the working
    definition, as for a workflow never promoted. A live version blocked by
    drift raises :class:`VersionBlocked` before anything runs.

    ``resume`` (a ``resume.ResumePlan``) carries on from the step an earlier run
    stopped at; ``input_vars`` are then that run's variables.
    """
    from app.observability import GEN_AI_WORKFLOW_NAME, tracing
    from app.services.workflow_engine import dry_run

    exec_id = execution_id or str(uuid.uuid4())
    shadow_version = None
    pins: dict = {}
    if definition is None and not use_draft and not dry_run.active():
        from app.verification import promotion

        pinned = await asyncio.to_thread(promotion.pinned, workflow_name)
        if pinned is not None:
            if pinned["blocked"]:
                raise VersionBlocked(pinned["blocked"])
            definition, version = pinned["definition"], pinned["version"]
            # Each operation at the version the promotion verified (§12.5).
            pins = promotion.pins_for(pinned["manifest"])
        if resume is None:       # a shadow run starts at the first step, on the run's inputs
            shadow_version = await asyncio.to_thread(promotion.shadow_version, workflow_name)
    workflow = definition or get_workflow(workflow_name)
    attrs = {
        GEN_AI_WORKFLOW_NAME: workflow_name,
        "app.workflow.name": workflow_name,
        "app.workflow.description": workflow.description if workflow else None,
        "app.workflow.step_count": len(workflow.steps) if workflow else None,
        "app.workflow.entry_step": workflow.entry_step if workflow else None,
        "app.workflow.rules": [r.rule_id for r in workflow.rules] if workflow else None,
        "app.execution.id": exec_id,
        "app.execution.source": "local",
        "app.workflow.input": input_vars,
    }
    from app.services.workflow_engine import run_history

    # Recorded before it starts, so a run is never lost to a restart: the next
    # start-up finds it open and closes it as interrupted (run_history).
    started = _execution_store.get(exec_id) or WorkflowRun(
        execution_id=exec_id, workflow_name=workflow_name, status=WorkflowStatus.RUNNING,
        start_time=datetime.now(timezone.utc), variables=dict(input_vars or {}), version=version,
    )
    await run_history.record(started)
    with tracing.span(
        f"workflow {workflow_name}", kind="workflow", attrs=attrs, root=True,
        link_current=True, forced_ids=tracing.workflow_root_ids(exec_id),
    ) as wf_span, tracing.rule_tally() as tally:
        if shadow_version is not None:
            # The shadow version runs beside this one on the same input, every write
            # and outside effect simulated (design §11.7). Never awaited here.
            from app.verification import shadow

            shadow.start(workflow_name, shadow_version, dict(input_vars or {}), exec_id)
        from app.verification import promotion as _promotion

        pins_token = _promotion.PINS.set(pins)
        try:
            run = await _execute_workflow(workflow_name, input_vars, exec_id, wait_for_result,
                                          definition=workflow if definition is not None else None,
                                          version=version, resume=resume)
        except BaseException as e:
            # Cancelled (the server shutting down) or crashed: close the record
            # rather than leave it open, then let the exception go on.
            failed = _execution_store.get(exec_id) or started
            failed.status = (WorkflowStatus.TERMINATED if isinstance(e, asyncio.CancelledError)
                             else WorkflowStatus.FAILED)
            failed.end_time = failed.end_time or datetime.now(timezone.utc)
            base = failed.result if isinstance(failed.result, dict) else {}
            failed.result = {**base, "error": str(e) or e.__class__.__name__}
            try:
                await asyncio.shield(run_history.record(failed))
            except BaseException:  # noqa: BLE001 — never mask the original error
                run_history.save(failed)
            raise
        finally:
            _promotion.PINS.reset(pins_token)
        await run_history.record(run)

        status = run.status.value if hasattr(run.status, "value") else str(run.status)
        result = run.result if isinstance(run.result, dict) else {}
        tracing.set_attrs(wf_span, {
            "app.execution.status": status,
            "app.workflow.output": run.result,
            "app.workflow.steps_run": [r.step_id for r in run.step_results],
            "app.workflow.failed_step": result.get("failed_step") or result.get("stopped_at"),
            "app.workflow.blocked_by_rule": bool(result.get("blocked_by_rule")),
            **tracing.tally_attrs(tally),
        })
        if run.status == WorkflowStatus.FAILED:
            tracing.mark_error(wf_span, result.get("error") or "Workflow failed", error_type="workflow_failed")
            if version is not None:
                # A promoted version failing on a table or column the database no
                # longer has: read the systems again now (design §13.1).
                from app.systems import drift

                errors = " ".join(str(r.error or "") for r in run.step_results if r.status == "failed")
                drift.after_failure(workflow_name, version, errors or str(result.get("error") or ""))
    # A finished run is what someone opens the Logs page to look at: send it now
    # rather than on the exporter's next batch. Off the loop: a flush is HTTP.
    await asyncio.to_thread(tracing.flush)
    return run


async def _execute_workflow(
    workflow_name: str,
    input_vars: dict,
    execution_id: Optional[str] = None,
    wait_for_result: bool = False,
    *,
    definition: Optional[WorkflowDefinition] = None,
    version: Optional[int] = None,
    resume=None,
) -> WorkflowRun:
    """
    Execute a workflow by processing its DAG.
    Supports both sequential steps and parallel groups (asyncio.gather).

    Parallel groups: steps sharing the same `parallel_group` value are
    executed concurrently. Each parallel branch receives a snapshot copy
    of variables to prevent race conditions. After all branches complete,
    their outputs are merged back into the shared variable store.
    """
    workflow = definition or get_workflow(workflow_name)
    if not workflow:
        raise ValueError(f"Workflow '{workflow_name}' not found")

    exec_id = execution_id or str(uuid.uuid4())

    run = WorkflowRun(
        execution_id=exec_id,
        workflow_name=workflow_name,
        status=WorkflowStatus.RUNNING,
        start_time=datetime.now(timezone.utc),
        variables={**workflow.variables, **input_vars},
        version=version,
    )
    from app.services.workflow_engine import resume as resuming, run_history

    # Before the run adds to the steps (output contracts, below).
    run.step_index = resuming.step_index(workflow)
    if resume is not None:
        run.resumed_from = resume.from_execution_id
        run.root_execution_id = resume.root_execution_id
        run.step_results = resuming.reused_results(resume)
    # The run's "now" (design §11.2 step 4): frozen at the scenario's as_of in a
    # verification, else the start time — UTC, without a zone, like the
    # databases' TIMESTAMP columns. Steps read it as {{_as_of}}.
    if "_as_of" not in run.variables:
        from app.verification import context as verification

        check = verification.current()
        run.variables["_as_of"] = (check.as_of if check is not None and check.as_of else
                                   datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat())
    _execution_store[exec_id] = run
    # Clear any stop request left over from a previous run under this id, so a
    # replay is never killed by a stale flag.
    _stop_requests.pop(exec_id, None)

    # Everything logged from here on — including from the step runners and the
    # worker threads they offload to — is attributed to this execution and
    # tailed by the UI. The token is reset in the finally block below.
    execution_logs.install()
    exec_token = execution_logs.CURRENT_EXECUTION.set(exec_id)
    workflow_token = execution_logs.CURRENT_WORKFLOW.set(workflow_name)

    logger.info("Starting workflow '%s' (execution_id=%s)", workflow_name, exec_id)

    # Tell each agent step which of its output fields later steps read.
    from app.services.workflow_engine.output_contracts import attach_output_contracts

    attach_output_contracts(workflow.steps)
    step_map = {step.id: step for step in workflow.steps}

    # Pre-compute parallel groups: {group_id: [step, step, ...]}
    parallel_groups: dict[str, list] = {}
    for step in workflow.steps:
        if step.parallel_group:
            parallel_groups.setdefault(step.parallel_group, []).append(step)

    current_step_id = workflow.entry_step
    visited: set[str] = set()
    group_done: dict = {}
    if resume is not None:
        current_step_id = resume.step_id
        visited.update(resume.completed)
        group_done = dict(resume.group_done)
        logger.info("Resuming run %s at step '%s'; %d step(s) that passed are not run again",
                    resume.from_execution_id, resume.step_id, len(resume.completed))

    # Workflow rules: always-on plus those selected for this workflow. Held in
    # a context var so the step runners — and the tool router beneath them —
    # see them without every signature having to carry them.
    from app.rules import engine as rules_engine, runtime as rules_runtime, store as rules_store

    wf_rules = rules_store.effective_rules(
        "workflow", [r.rule_id for r in workflow.rules], subject_id=workflow.name
    )
    wf_ctx, wf_token = rules_runtime.activate_workflow(wf_rules, workflow_name)
    # 50 is the engine's own safety cap; a step-limit rule can only lower it.
    max_steps = rules_engine.step_limit(wf_rules, 50)

    try:
        # A resumed run's inputs were checked when the first run started; its
        # variables now also hold step outputs, which input rules are not about.
        outcomes, refusal = (([], None) if resume is not None else
                             rules_engine.check_workflow_input(input_vars, wf_rules))
        rules_runtime.record(outcomes, scope="workflow", subject_id=workflow_name, ctx=wf_ctx)
        if refusal:
            run.status = WorkflowStatus.FAILED
            run.result = {"error": refusal, "blocked_by_rule": True}
            run.end_time = datetime.now(timezone.utc)
            _execution_store[exec_id] = run
            logger.info("Workflow '%s' refused before its first step: %s", workflow_name, refusal)
            return run

        # An agent step with no agent cannot do its work. Said before the first
        # step, so nothing has been read, written or paid for. Runs started from
        # the run page are refused earlier still (prerequisites); this also
        # covers the builder's test runs and every other caller.
        from app.services.workflow_engine.validation import lacks_agent, missing_agent_message

        unbound = [s.id for s in workflow.steps if lacks_agent(s)]
        if unbound:
            message = missing_agent_message(unbound)
            now = datetime.now(timezone.utc)
            run.step_results = [
                StepResult(step_id=s, status="failed", error=missing_agent_message([s]),
                           duration_ms=0.0, started_at_ms=now.timestamp() * 1000)
                for s in unbound
            ]
            run.status = WorkflowStatus.FAILED
            run.result = {"error": message, "failed_step": unbound[0], "unbound_steps": unbound}
            run.end_time = now
            _execution_store[exec_id] = run
            logger.error("Workflow '%s' stopped before its first step: %s", workflow_name, message)
            return run

        while current_step_id and len(visited) < max_steps:
            # Honour a cancel/terminate between steps. Checked here rather than
            # inside run_step so a stop can never leave a half-applied step.
            stop_status = _consume_stop_request(exec_id)
            if stop_status:
                run.status = stop_status
                run.end_time = datetime.now(timezone.utc)
                run.result = {
                    "stopped_at": current_step_id,
                    "reason": (
                        "Terminated by user"
                        if stop_status is WorkflowStatus.TERMINATED
                        else "Cancelled by user"
                    ),
                    "completed_steps": [r.step_id for r in run.step_results],
                }
                _execution_store[exec_id] = run
                logger.info(
                    "Workflow '%s' %s at step '%s' (execution_id=%s)",
                    workflow_name, stop_status.value.lower(), current_step_id, exec_id,
                )
                return run

            if current_step_id in visited:
                logger.warning("Cycle detected at step '%s', breaking", current_step_id)
                break

            step = step_map.get(current_step_id)
            if not step:
                raise ValueError(f"Step '{current_step_id}' not found in workflow")

            # ── Check if this step belongs to a parallel group ────────────
            if step.parallel_group and step.parallel_group in parallel_groups:
                group_id = step.parallel_group
                group_steps = parallel_groups[group_id]

                # Skip if we already executed this parallel group
                if all(s.id in visited for s in group_steps):
                    if group_steps[0].next_steps:
                        current_step_id = group_steps[0].next_steps[0]
                    else:
                        current_step_id = None
                    continue

                logger.info(
                    "Executing parallel group '%s' — %d steps: %s",
                    group_id, len(group_steps),
                    [s.id for s in group_steps],
                )

                # Publish a running marker for every branch up front so the UI
                # shows the whole group as in-flight, not a gap until the first
                # branch returns.
                slots: dict[str, int] = {}
                # In a resumed run, the branches that passed keep their output.
                to_run = [s for s in group_steps if s.id not in group_done]
                for s in to_run:
                    slots[s.id] = len(run.step_results)
                    run.step_results.append(_running_result(s.id))

                # Each parallel branch gets a snapshot copy of variables
                # to prevent race conditions between concurrent steps
                async def _run_parallel_step(s, vars_snapshot):
                    # Each gather task gets its own context copy, so tagging the
                    # step here keeps concurrent branches' logs distinguishable.
                    execution_logs.CURRENT_STEP.set(s.id)
                    return s, await run_step(s, vars_snapshot)

                tasks = [
                    _run_parallel_step(s, dict(run.variables))
                    for s in to_run
                ]

                results = await asyncio.gather(*tasks, return_exceptions=True)

                # Record every branch, also after one failed: a branch that passed
                # is not run again when the run is resumed.
                outputs = dict(group_done)
                failed_branch: Optional[StepResult] = None
                for s, item in zip(to_run, results):
                    if isinstance(item, asyncio.CancelledError):
                        raise item
                    if isinstance(item, BaseException):
                        result = StepResult(step_id=s.id, status="failed",
                                            error=str(item) or item.__class__.__name__)
                    else:
                        _, result = item
                    # Overwrite the running marker published before the gather,
                    # so the step keeps one row for its whole lifecycle.
                    result.started_at_ms = run.step_results[slots[s.id]].started_at_ms
                    run.step_results[slots[s.id]] = result
                    visited.add(s.id)

                    if result.status == "failed":
                        logger.error(
                            "Workflow '%s' failed at parallel step '%s': %s",
                            workflow_name, s.id, result.error,
                        )
                        failed_branch = failed_branch or result
                    else:
                        outputs[s.id] = result.output

                if failed_branch is not None:
                    run.status = WorkflowStatus.FAILED
                    run.result = {"error": failed_branch.error, "failed_step": failed_branch.step_id}
                    run.end_time = datetime.now(timezone.utc)
                    _execution_store[exec_id] = run
                    return run

                # Store the outputs, in the group's own order whichever ran here.
                for s in group_steps:
                    output = outputs.get(s.id)
                    if output is not None:
                        # The object itself (design §8.9): a whole-value
                        # reference passes a dict, not JSON text to re-parse.
                        run.variables[f"step_{s.id}_output"] = output
                        if isinstance(output, dict):
                            run.variables.update(output)
                await run_history.record(run)

                # Advance to the shared join step (all parallel steps share next_steps)
                if group_steps[0].next_steps:
                    current_step_id = group_steps[0].next_steps[0]
                else:
                    current_step_id = None

                logger.info(
                    "Parallel group '%s' completed — advancing to '%s'",
                    group_id, current_step_id,
                )

            else:
                # ── Sequential execution (unchanged from original) ────────
                visited.add(current_step_id)
                logger.info("Executing step '%s' (type=%s)", step.id, step.type)

                slot = len(run.step_results)
                run.step_results.append(_running_result(step.id))

                step_token = execution_logs.CURRENT_STEP.set(step.id)
                try:
                    result = await run_step(step, run.variables)
                finally:
                    execution_logs.CURRENT_STEP.reset(step_token)

                result.started_at_ms = run.step_results[slot].started_at_ms
                run.step_results[slot] = result

                if result.status == "failed":
                    run.status = WorkflowStatus.FAILED
                    run.result = {"error": result.error, "failed_step": step.id}
                    run.end_time = datetime.now(timezone.utc)
                    _execution_store[exec_id] = run
                    logger.error("Workflow '%s' failed at step '%s': %s", workflow_name, step.id, result.error)
                    return run

                if result.output is not None:
                    # Always store under the canonical step output key
                    # The object itself (design §8.9); string interpolation
                    # still writes JSON text (substitute_double_brackets).
                    run.variables[f"step_{step.id}_output"] = result.output
                    # Also spread dict keys for direct variable access
                    if isinstance(result.output, dict):
                        run.variables.update(result.output)
                # Saved after every step, so a run the process does not survive
                # can be resumed from here.
                await run_history.record(run)

                if step.type == StepType.CONDITION and isinstance(result.output, dict):
                    current_step_id = result.output.get("next_step")
                elif step.next_steps:
                    current_step_id = step.next_steps[0]
                else:
                    current_step_id = None

        # Stopped by a step-limit rule rather than by reaching the end. Without
        # such a rule, hitting the engine's own cap keeps its old behaviour.
        limit_rules = [r for r in wf_rules if r["type"] == "step_limit"]
        if current_step_id and len(visited) >= max_steps and limit_rules:
            message = f"Blocked by rule '{limit_rules[0]['name']}': stopped after {max_steps} steps."
            rules_runtime.record(
                [
                    {"rule_id": r["id"], "rule_name": r["name"], "checkpoint": "run_start",
                     "outcome": "blocked", "message": f"Stopped after {max_steps} steps.", "detail": None}
                    for r in limit_rules
                ],
                scope="workflow", subject_id=workflow_name, ctx=wf_ctx,
            )
            run.status = WorkflowStatus.FAILED
            run.result = {"error": message, "stopped_at": current_step_id, "blocked_by_rule": True}
            run.end_time = datetime.now(timezone.utc)
            _execution_store[exec_id] = run
            logger.warning("Workflow '%s' %s", workflow_name, message)
            return run

        run.status = WorkflowStatus.COMPLETED
        run.end_time = datetime.now(timezone.utc)

        if run.step_results:
            run.result = run.step_results[-1].output

        _execution_store[exec_id] = run
        logger.info("Workflow '%s' completed (execution_id=%s)", workflow_name, exec_id)

    except Exception as e:
        run.status = WorkflowStatus.FAILED
        run.result = {"error": str(e)}
        run.end_time = datetime.now(timezone.utc)
        _execution_store[exec_id] = run
        logger.error("Workflow '%s' failed: %s", workflow_name, e)

    finally:
        # Stop attributing this task's logging to the run. Without the reset a
        # long-lived task could keep writing into a finished execution's buffer.
        execution_logs.CURRENT_WORKFLOW.reset(workflow_token)
        execution_logs.CURRENT_EXECUTION.reset(exec_token)
        rules_runtime.reset_workflow(wf_token)

    return run
