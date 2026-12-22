"""
Promotion (design §11.6, §12.5): draft → verified → shadow → live → retired.

**The gate.** A version becomes *verified* only when every item holds:

1. ``compiler``     — the definition validates with no errors, and no write
                      lands on a read-only connection (rule E1);
2. ``made``         — every step's operation or activity exists;
3. ``scenarios``    — its latest verification passed, idempotency re-runs included;
4. ``coverage``     — every decision table rule and every writing step was
                      reached by a passing scenario;
5. ``provenance``   — every expectation used is computed, replayed or approved;
6. ``systems``      — every connection it uses ran in copy or replay mode, or a
                      person accepted simulate-only verification for it;
7. ``isolation``    — code steps ran in docker isolation or stronger;
8. ``readiness``    — the prerequisites report is ready (credentials, connections,
                      runner, agents).

A failed gate lists every unmet item with its cause.

**Live** needs a person's promotion — or ``AUTO_PROMOTE`` for a version with
no write or outside effect — and, with ``SHADOW_BEFORE_LIVE``, a passed shadow
period when the version writes or acts on an outside system and replaces a live
version (a first version has nothing to run beside, so it goes live on its
verification and a person's promotion). The previous live version is retired; runs already started finish on
the version they started on.

**The manifest** stored with a verified version pins what it was proved
with: each step's operation and version, the fields its statements read and
write, the fingerprints of those tables, and the verification run. Runs of a
live version pass each operation's version to the gateway, which refuses an
operation that changed since (``conflict``), and drift detection compares the
fingerprints with each new discovery.
"""

from __future__ import annotations

import hashlib
import json
import logging
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Optional

from app.database import SessionLocal
from app.workflow_revisions.models import WorkflowVersionRecord

logger = logging.getLogger(__name__)

STAGES = ("draft", "verified", "shadow", "live", "retired")

#: Operation versions a pinned run must call (``{operation or saved query name: version}``).
PINS: ContextVar[dict] = ContextVar("promotion_pins", default={})


class PromotionError(Exception):
    def __init__(self, message: str, gate: Optional[dict] = None):
        super().__init__(message)
        self.gate = gate


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _loads(raw: Optional[str], default: Any) -> Any:
    try:
        value = json.loads(raw or "")
        return value if isinstance(value, type(default)) else default
    except (TypeError, ValueError):
        return default


def _row(db, workflow: str, version: int) -> Optional[WorkflowVersionRecord]:
    return (db.query(WorkflowVersionRecord)
            .filter(WorkflowVersionRecord.workflow_name == workflow,
                    WorkflowVersionRecord.version_no == int(version)).first())


def _definition(row: WorkflowVersionRecord):
    from app.services.workflow_engine.models import WorkflowDefinition

    return WorkflowDefinition(**json.loads(row.definition_json))


# ── What runs ─────────────────────────────────────────────────────────────


def pinned(workflow: str) -> Optional[dict]:
    """The live version runs execute: ``{"version", "definition", "manifest", "blocked"}``,
    or None when the workflow has never been promoted. ``blocked`` is why it may not
    start runs (drift), or None."""
    from app.config import settings

    from sqlalchemy.exc import OperationalError, ProgrammingError

    db = SessionLocal()
    try:
        try:
            row = (db.query(WorkflowVersionRecord)
                   .filter(WorkflowVersionRecord.workflow_name == workflow, WorkflowVersionRecord.stage == "live")
                   .order_by(WorkflowVersionRecord.version_no.desc()).first())
        except (OperationalError, ProgrammingError) as e:
            # The version table predates stages (not migrated yet): nothing can be live.
            logger.debug("No pinned version for %s: %s", workflow, e)
            return None
        if row is None:
            return None
        blocked = None
        if row.drift_status == "blocked" and getattr(settings, "BLOCK_ON_BREAKING_DRIFT", True):
            detail = _loads(row.drift_detail, {})
            causes = "; ".join(c.get("reason", "") for c in detail.get("changes", [])[:3]) if detail else ""
            blocked = (f"Version {row.version_no} of {workflow} is blocked: a system it uses changed in a way "
                       f"it cannot run with" + (f" ({causes})" if causes else "") + ". Repair and verify a new "
                       "version, or run the draft.")
        return {"version": row.version_no, "definition": _definition(row),
                "manifest": _loads(row.manifest_json, {}), "blocked": blocked}
    finally:
        db.close()


def shadow_version(workflow: str) -> Optional[int]:
    from sqlalchemy.exc import OperationalError, ProgrammingError

    db = SessionLocal()
    try:
        try:
            row = (db.query(WorkflowVersionRecord.version_no)
                   .filter(WorkflowVersionRecord.workflow_name == workflow, WorkflowVersionRecord.stage == "shadow")
                   .order_by(WorkflowVersionRecord.version_no.desc()).first())
        except (OperationalError, ProgrammingError):
            return None
        return int(row[0]) if row else None
    finally:
        db.close()


def pins_for(manifest: dict) -> dict:
    """``{saved query or operation name: version}`` from a manifest's steps."""
    out = {}
    for step in (manifest.get("steps") or {}).values():
        if step.get("name") and step.get("version") is not None and step.get("kind") in ("data", "api"):
            out[step["name"]] = int(step["version"])
    return out


def pinned_op_version(name: str) -> Optional[int]:
    pins = PINS.get() or {}
    return pins.get(str(name or "").split("@", 1)[0])


# ── The manifest ──────────────────────────────────────────────────────────


def build_manifest(workflow: str, definition, *, ir: Optional[dict] = None,
                   verification: Optional[dict] = None) -> dict:
    from app.systems import catalog
    from app.verification import effects

    found = effects.of_definition(definition)
    steps, fingerprints, connections, entities = {}, {}, {}, {}
    for sid, e in found.items():
        entry: dict = {"kind": e.kind, "effect": e.effect}
        if e.kind in ("data", "api"):
            step = next(s for s in definition.steps if s.id == sid)
            entry.update({"name": str((step.config or {}).get("tool_name") or (step.config or {}).get("operation")
                                      or "").split("@", 1)[0],
                          "operation": e.ref, "version": e.version, "connection": e.connection,
                          "reads": {t: sorted(c) for t, c in e.reads.items()},
                          "writes": {t: sorted(c) for t, c in e.writes.items()},
                          "actions": {t: sorted(a) for t, a in e.actions.items()},
                          "loose": sorted(e.loose)})
            if e.connection:
                connections[e.connection] = "write" if e.writes_data else connections.get(e.connection, "read")
                tables = set(e.reads) | set(e.writes)
                try:
                    prints = catalog.fingerprints(e.connection, sorted(tables))
                    shapes = catalog.entities(e.connection, sorted(tables))
                except Exception:  # noqa: BLE001 — a connection with no catalog yet
                    prints, shapes = {}, []
                fingerprints.update(prints)        # keyed "CONNECTION/table" already
                # The structure each named table had when the version was proved:
                # drift is the difference from this, however many discoveries later.
                for shape in shapes:
                    entities[f"{e.connection}/{shape['name']}"] = _shape(shape)
        elif e.kind == "code":
            step = next(s for s in definition.steps if s.id == sid)
            entry.update({"activity": (step.config or {}).get("tool_name"),
                          "version": (step.config or {}).get("tool_version")})
        steps[sid] = entry
    return {
        "definition_sha256": definition.semantic_hash(),
        "ir_sha256": hashlib.sha256(json.dumps(ir, sort_keys=True).encode()).hexdigest() if ir else None,
        "steps": steps, "fingerprints": fingerprints, "connections": connections, "entities": entities,
        "verification": {k: (verification or {}).get(k) for k in ("run_id", "total", "passed", "isolation")}
        if verification else None,
    }


def _shape(entity: dict) -> dict:
    keep = ("name", "type", "nullable", "max_length", "precision", "scale", "domain", "default")
    return {"name": entity.get("name"), "kind": entity.get("kind"),
            "fields": [{k: f.get(k) for k in keep if k in f} for f in entity.get("fields") or []],
            "primary_key": entity.get("primary_key") or [], "unique_keys": entity.get("unique_keys") or [],
            "relations": entity.get("relations") or []}


# ── The gate ──────────────────────────────────────────────────────────────


def _item(key: str, title: str, ok: bool, detail: str = "", **extra) -> dict:
    return {"id": key, "title": title, "ok": bool(ok), "detail": detail, **extra}


async def gate(workflow: str, version: int, *, client: Any = None) -> dict:
    """Every gate item for ``version`` with its cause: ``{"ok", "items": [...], "report"}``."""
    import asyncio

    from app.gateway import connections as gw_connections
    from app.services.workflow_engine.validation import validate_workflow
    from app.verification import effects
    from app.verification import run as verification_run

    db = SessionLocal()
    try:
        row = _row(db, workflow, version)
        if row is None:
            raise PromotionError(f"{workflow} has no version {version}.")
        definition = _definition(row)
        manifest = _loads(row.manifest_json, {})
    finally:
        db.close()
    items: list[dict] = []

    # 1. Compiler.
    validation = validate_workflow(definition)
    errors = [i for i in validation.issues if i.severity == "error"]
    found = await asyncio.to_thread(effects.of_definition, definition)
    read_only = []
    for sid, e in found.items():
        if e.writes_data and e.kind == "data" and e.connection:
            conn = gw_connections.get(e.connection)
            if conn is not None and conn.access != "read_write":
                read_only.append(f"{sid} writes {e.connection}, which is read-only (E1)")
    items.append(_item("compiler", "The workflow compiles", not errors and not read_only,
                       "; ".join([f"{i.step_id or 'workflow'}: {i.message}" for i in errors[:5]] + read_only)))

    # 2. Every step made.
    missing = [f"{sid}: {e.ref or 'its operation'} does not exist" for sid, e in found.items()
               if e.kind in ("data", "api") and e.effect == "unknown"]
    items.append(_item("made", "Every step is made", not missing, "; ".join(missing)))

    # 3–7 from the latest verification of this version.
    report = await asyncio.to_thread(verification_run.latest, workflow, version)
    if report is None:
        for key, title in (("scenarios", "Every scenario passes"), ("coverage", "Scenarios cover every rule "
                           "and write"), ("provenance", "Expectations are trusted"),
                           ("systems", "Systems verified on copies or recordings")):
            items.append(_item(key, title, False, "Not verified yet: run a verification of this version."))
    else:
        failed = [s for s in report.get("scenarios") or [] if not s.get("passed")]
        items.append(_item("scenarios", "Every scenario passes", report.get("status") == "passed" and not failed,
                           "; ".join(f"{s['id']}: {(s.get('problems') or ['failed'])[0]}" for s in failed[:6]),
                           run_id=report.get("run_id")))
        missing_cov = (report.get("coverage") or {}).get("missing") or []
        items.append(_item("coverage", "Scenarios cover every rule and write", not missing_cov,
                           ("Not reached by a passing scenario: " + ", ".join(missing_cov[:12])) if missing_cov
                           else ""))
        untrusted = report.get("untrusted") or []
        items.append(_item("provenance", "Expectations are trusted", not untrusted,
                           ("Drafted and not approved: " + ", ".join(
                               f"{u['scenario']} ({u['kind']} {u['what']})" for u in untrusted[:8]))
                           if untrusted else ""))
        accepted = set((manifest.get("accepted_simulate") or []))
        weak = [c for c in (report.get("environment") or {}).get("connections") or []
                if c.get("mode") not in ("copy", "replay") and c["connection"] not in accepted]
        items.append(_item("systems", "Systems verified on copies or recordings", not weak,
                           "; ".join(f"{c['connection']}: {c.get('mode')} — {c.get('reason')}" for c in weak)))
        if report.get("has_code"):
            iso = str(report.get("isolation") or "unknown")
            items.append(_item("isolation", "Code ran isolated", iso in ("docker", "gvisor", "firecracker"),
                               "" if iso in ("docker", "gvisor", "firecracker") else
                               f"Code steps ran with {iso} isolation; promotion needs docker, gvisor or "
                               "firecracker (set RUNNER_URL to the runner service)."))

    # 8. Readiness.
    try:
        from app.services.workflow_engine.prerequisites import check_prerequisites

        if client is None:
            try:
                from app.dependencies import get_mistral_client

                client = get_mistral_client()
            except Exception:  # noqa: BLE001 — agents' checks report it
                client = None
        prereq = await check_prerequisites(definition, client)
        blocking = [i for i in prereq.get("items") or [] if i.get("blocking")]
        items.append(_item("readiness", "Ready to run", not blocking,
                           "; ".join(f"{i['title']}: {i.get('detail') or i['status']}" for i in blocking[:6])))
    except Exception as e:  # noqa: BLE001
        items.append(_item("readiness", "Ready to run", False, f"could not be checked: {type(e).__name__}: {e}"))

    return {"workflow": workflow, "version": version, "ok": all(i["ok"] for i in items), "items": items,
            "report_run_id": (report or {}).get("run_id")}


# ── Stages ────────────────────────────────────────────────────────────────


def _writes(definition) -> bool:
    from app.verification import effects

    return any(e.writes_data or e.effect == "unknown" and e.kind in ("agent", "code")
               for e in effects.of_definition(definition).values())


def shadow_required(workflow: str, version: int, definition) -> bool:
    """Whether ``version`` must pass a shadow period before it goes live: with
    ``SHADOW_BEFORE_LIVE``, a version that writes or acts outside and replaces
    another live version. A first version, or one with no effects, has nothing a
    shadow period would prove, and would otherwise wait for runs that never come."""
    from app.config import settings

    if not getattr(settings, "SHADOW_BEFORE_LIVE", False) or not _writes(definition):
        return False
    live = pinned(workflow)
    return bool(live) and live.get("version") != version


def _set_stage(workflow: str, version: int, stage: str, actor: Optional[str], *, manifest: Optional[dict] = None,
               retire_live: bool = False) -> dict:
    from app.workflow_revisions import store

    db = SessionLocal()
    try:
        row = _row(db, workflow, version)
        if row is None:
            raise PromotionError(f"{workflow} has no version {version}.")
        if retire_live:
            for other in (db.query(WorkflowVersionRecord)
                          .filter(WorkflowVersionRecord.workflow_name == workflow,
                                  WorkflowVersionRecord.stage == "live",
                                  WorkflowVersionRecord.version_no != int(version)).all()):
                other.stage, other.stage_changed_at = "retired", _now()
        if stage == "shadow":
            for other in (db.query(WorkflowVersionRecord)
                          .filter(WorkflowVersionRecord.workflow_name == workflow,
                                  WorkflowVersionRecord.stage == "shadow",
                                  WorkflowVersionRecord.version_no != int(version)).all()):
                other.stage, other.stage_changed_at = "verified", _now()
        row.stage, row.stage_changed_at = stage, _now()
        if actor:
            row.promoted_by = actor
        if manifest is not None:
            row.manifest_json = json.dumps(manifest, default=str)
        if stage in ("verified", "live"):
            row.drift_status, row.drift_detail = "ok", None
        db.commit()
    finally:
        db.close()
    return store.get_version(workflow, version) or {}


def set_ir(workflow: str, version: int, ir: Optional[dict]) -> None:
    db = SessionLocal()
    try:
        row = _row(db, workflow, version)
        if row is not None:
            row.ir_json = json.dumps(ir) if ir else None
            db.commit()
    finally:
        db.close()


async def promote(workflow: str, version: int, target: str, *, actor: Optional[str],
                  accept_simulate: Optional[list] = None, client: Any = None) -> dict:
    """Move ``version`` to ``target`` (verified | shadow | live | retired). Raises
    :class:`PromotionError` with the gate when an item is unmet."""
    import asyncio

    from app.config import settings
    from app.verification import run as verification_run

    if target not in ("verified", "shadow", "live", "retired"):
        raise PromotionError(f"Unknown stage {target!r}.")
    db = SessionLocal()
    try:
        row = _row(db, workflow, version)
        if row is None:
            raise PromotionError(f"{workflow} has no version {version}.")
        stage = row.stage or "draft"
        definition = _definition(row)
        manifest = _loads(row.manifest_json, {})
        ir = _loads(row.ir_json, {}) or None
    finally:
        db.close()
    if target == "retired":
        return _set_stage(workflow, version, "retired", actor)

    if accept_simulate:
        manifest["accepted_simulate"] = sorted(set(manifest.get("accepted_simulate") or []) | set(accept_simulate))
        manifest["accepted_by"] = actor
        db = SessionLocal()
        try:
            row = _row(db, workflow, version)
            row.manifest_json = json.dumps(manifest, default=str)
            db.commit()
        finally:
            db.close()

    if stage in ("draft", "retired") or target == "verified":
        # Before a promotion the systems it uses are read again (design §13.1): a
        # change since the verification shows here, not in the first live run.
        from app.systems import drift

        await asyncio.to_thread(drift.refresh_for_definition, definition)
        result = await gate(workflow, version, client=client)
        if not result["ok"]:
            raise PromotionError(f"Version {version} does not pass the promotion gate.", result)
        report = await asyncio.to_thread(verification_run.latest, workflow, version)
        built = await asyncio.to_thread(build_manifest, workflow, definition, ir=ir, verification=report)
        built["accepted_simulate"] = manifest.get("accepted_simulate") or []
        built["verified_by"], built["verified_at"] = actor, _now().isoformat()
        manifest = built
        _set_stage(workflow, version, "verified", actor, manifest=manifest)
        stage = "verified"
        if target == "verified":
            if getattr(settings, "AUTO_PROMOTE", False) and not _writes(definition) \
                    and not shadow_required(workflow, version, definition):
                return await promote(workflow, version, "live", actor="auto-promote", client=client)
            return _version(workflow, version)

    if target == "shadow":
        if stage not in ("verified", "shadow"):
            raise PromotionError("Only a verified version can run in shadow.")
        return _set_stage(workflow, version, "shadow", actor)

    # target == "live"
    if stage not in ("verified", "shadow"):
        raise PromotionError("Only a verified version can go live.")
    person = bool(actor) and str(actor).startswith(("user:", "admin:"))   # a signed-in person
    if not person and not (getattr(settings, "AUTO_PROMOTE", False) and not _writes(definition)):
        raise PromotionError("A version that writes or acts on outside systems goes live only when a person "
                             "promotes it.")
    if shadow_required(workflow, version, definition):
        from app.verification import shadow

        shadow_report = await asyncio.to_thread(shadow.report, workflow, version)
        if not shadow_report["passed"]:
            raise PromotionError(f"The shadow period has not passed: {shadow_report['reason']}",
                                 {"ok": False, "items": [{"id": "shadow", "title": "Shadow period", "ok": False,
                                                          "detail": shadow_report["reason"]}]})
    manifest["promoted_by"], manifest["promoted_at"] = actor, _now().isoformat()
    return _set_stage(workflow, version, "live", actor, manifest=manifest, retire_live=True)


def _version(workflow: str, version: int) -> dict:
    from app.workflow_revisions import store

    return store.get_version(workflow, version) or {}


def manifest_of(workflow: str, version: int) -> Optional[dict]:
    db = SessionLocal()
    try:
        row = _row(db, workflow, version)
        return _loads(row.manifest_json, {}) if row is not None else None
    finally:
        db.close()


def staged_versions(*, stages: tuple = ("verified", "shadow", "live")) -> list[dict]:
    """Every version in ``stages`` with its manifest (all workflows of the workspace)."""
    db = SessionLocal()
    try:
        rows = db.query(WorkflowVersionRecord).filter(WorkflowVersionRecord.stage.in_(list(stages))).all()
        return [{"workflow": r.workflow_name, "version": r.version_no, "stage": r.stage,
                 "manifest": _loads(r.manifest_json, {}), "drift_status": r.drift_status} for r in rows]
    finally:
        db.close()


def set_drift(workflow: str, version: int, status: str, detail: Optional[dict]) -> None:
    db = SessionLocal()
    try:
        row = _row(db, workflow, version)
        if row is not None:
            row.drift_status = status
            row.drift_detail = json.dumps(detail, default=str) if detail else None
            db.commit()
    finally:
        db.close()
