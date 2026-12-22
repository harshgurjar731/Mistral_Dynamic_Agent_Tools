"""
Tables for workflow revisions and versions.

``workflow_revisions`` holds one row per proposed change — what was asked, how
it was interpreted, what it would produce and what became of it.
``workflow_versions`` holds saved states of a workflow's definition, so any
change can be undone.

Additive tables, created by ``Base.metadata.create_all()`` at startup.
"""

from sqlalchemy import Column, DateTime, Index, Integer, String, Text
from sqlalchemy.sql import func

from app.database import Base

#: Revision lifecycle.
#:   proposed            — waiting for the user to apply or discard it
#:   needs_clarification — the instruction was ambiguous; the row carries the question
#:   applied             — saved onto the workflow
#:   discarded           — the user rejected it
#:   superseded          — another revision was applied first; this one's base is gone
#:   failed              — the pipeline could not produce a proposal
REVISION_STATUSES = (
    "proposed", "needs_clarification", "applied", "discarded", "superseded", "failed",
)
OPEN_STATUSES = frozenset({"proposed"})


class WorkflowRevisionRecord(Base):
    __tablename__ = "workflow_revisions"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(String, primary_key=True)                     # uuid hex
    workflow_name = Column(String, nullable=False, index=True)
    status = Column(String, nullable=False, default="proposed", index=True)
    #: planner — made while the plan was under review; editor — on a saved workflow.
    origin = Column(String, nullable=False, default="editor")

    instruction = Column(Text, nullable=False, default="")
    focus_step_ids = Column(Text, nullable=False, default="[]")   # JSON list
    #: Semantic hash of the definition the proposal was computed against.
    base_hash = Column(String, nullable=True)

    summary = Column(Text, nullable=True)
    clarification = Column(Text, nullable=True)
    reasoning = Column(Text, nullable=True)
    operations = Column(Text, nullable=False, default="[]")       # JSON list
    notes = Column(Text, nullable=False, default="[]")            # JSON list — apply-time notes
    diff = Column(Text, nullable=True)                            # JSON object
    validation = Column(Text, nullable=True)                      # JSON object
    proposed_definition = Column(Text, nullable=True)             # JSON object
    trace = Column(Text, nullable=False, default="[]")            # JSON list — layer outcomes
    #: The fix plan and how each item ended (Refine with AI); JSON list.
    plan = Column(Text, nullable=True)
    error = Column(Text, nullable=True)

    #: The version recorded when this revision was applied.
    applied_version = Column(Integer, nullable=True)

    created_at = Column(DateTime, server_default=func.now())
    resolved_at = Column(DateTime, nullable=True)


class WorkflowVersionRecord(Base):
    __tablename__ = "workflow_versions"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(Integer, primary_key=True, autoincrement=True)
    workflow_name = Column(String, nullable=False)
    version_no = Column(Integer, nullable=False)
    definition_json = Column(Text, nullable=False)
    semantic_hash = Column(String, nullable=False)
    #: baseline | revision | builder | restore
    source = Column(String, nullable=False, default="revision")
    label = Column(Text, nullable=False, default="")
    revision_id = Column(String, nullable=True)
    step_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, server_default=func.now())

    # Promotion (design §11.6, §12.5): draft → verified → shadow → live → retired.
    #: A version that has never been promoted is a draft; drafts are pruned, the rest kept.
    stage = Column(String, nullable=True, default="draft")
    stage_changed_at = Column(DateTime, nullable=True)
    promoted_by = Column(String, nullable=True)
    #: What the version was verified and promoted with: operations, fingerprints of the
    #: tables its statements name, the verification run (§12.5).
    manifest_json = Column(Text, nullable=True)
    #: The typed graph the version was compiled from (§8.5), when the build made one.
    ir_json = Column(Text, nullable=True)
    #: Drift (§13.2): ok | at_risk | blocked, with the changes that caused it.
    drift_status = Column(String, nullable=True)
    drift_detail = Column(Text, nullable=True)

    __table_args__ = (
        Index("ix_workflow_versions_name_no", "workflow_name", "version_no", unique=True),
    )


#: Columns added to workflow_versions after it first shipped (create_all never alters a table).
_VERSION_COLUMNS = {
    "stage": "VARCHAR", "stage_changed_at": "TIMESTAMP", "promoted_by": "VARCHAR",
    "manifest_json": "TEXT", "ir_json": "TEXT", "drift_status": "VARCHAR", "drift_detail": "TEXT",
}


def ensure_schema() -> None:
    """Add columns introduced after ``workflow_revisions`` was first created."""
    from sqlalchemy import text

    from app.database import SessionLocal

    if SessionLocal is None:
        return
    _add_version_columns()
    db = SessionLocal()
    try:
        existing = {row[1] for row in db.execute(text("PRAGMA table_info(workflow_revisions)"))}
        if existing and "plan" not in existing:
            db.execute(text("ALTER TABLE workflow_revisions ADD COLUMN plan TEXT"))
            db.commit()
    except Exception as e:  # noqa: BLE001 — a missing column only hides the plan
        import logging

        logging.getLogger(__name__).warning("Could not migrate workflow_revisions: %s", e)
    finally:
        db.close()


def _add_version_columns() -> None:
    """The promotion and drift columns, on any database engine."""
    import logging

    from sqlalchemy import inspect, text

    from app.database import engine

    if engine is None:
        return
    try:
        if "workflow_versions" not in inspect(engine).get_table_names():
            return
        with engine.begin() as conn:
            have = {c["name"] for c in inspect(conn).get_columns("workflow_versions")}
            for column, ddl in _VERSION_COLUMNS.items():
                if column not in have:
                    conn.execute(text(f'ALTER TABLE workflow_versions ADD COLUMN {column} {ddl}'))
    except Exception as e:  # noqa: BLE001 — promotion is unavailable, nothing else is
        logging.getLogger(__name__).warning("Could not add the promotion columns: %s", e)
