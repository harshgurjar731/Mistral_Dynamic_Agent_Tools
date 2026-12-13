"""Regenerate compiled workflow modules with the current compiler (plan phase 3).

Modules written before the Workflows SDK v4 upgrade pass
``workflow_display_name=`` / ``workflow_description=`` to
``@workflow.define``, which v4 rejects, and import ``ToolCallClient``, which
v4 renamed. The worker skips a module it cannot import, so those workflows
would stop running on Mistral after the upgrade. This rewrites every module on
disk from its stored definition; the new code runs on SDK v3 and v4 alike.

Reads ``workflow_definitions`` directly (all workspaces). Only workflows that
already have a module on disk are rewritten, unless ``--all`` is given. A
module whose definition no longer compiles is reported and left as it is.
The worker reloads changed modules on its own.

Usage, from backend/:

    python scripts/recompile_workflows.py --dry-run   # report only
    python scripts/recompile_workflows.py             # rewrite existing modules
    python scripts/recompile_workflows.py --all       # also write missing ones
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text  # noqa: E402

from app.config import settings  # noqa: E402
from scripts.mistral2_inventory import _module_version, _workflows_dir  # noqa: E402


def recompile(database_url: str | None = None, *, write: bool = True, include_missing: bool = False,
              out_dir: Path | None = None) -> list[dict]:
    """Rewrite the compiled modules; returns one report row per workflow considered."""
    from app.services.mistral_workflows_compiler import compile_workflow_to_python
    from app.services.workflow_engine.models import WorkflowDefinition

    engine = create_engine(database_url or settings.DATABASE_URL)
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text("SELECT * FROM workflow_definitions"))]
    out_dir = out_dir or _workflows_dir()

    report = []
    for row in rows:
        name = row["name"]
        path = out_dir / f"workflow_{name}.py"
        exists = path.exists()
        if not exists and not include_missing:
            continue
        entry = {"workflow": name, "workspace_id": row.get("workspace_id"), "file": str(path),
                 "before": _module_version(path.read_text(encoding="utf-8")) if exists else "missing"}
        try:
            definition = WorkflowDefinition.model_validate(json.loads(row["definition_json"]))
            code = compile_workflow_to_python(definition)
        except Exception as e:  # a stored definition the compiler no longer accepts
            entry.update(action="error", error=f"{type(e).__name__}: {e}")
            report.append(entry)
            continue
        current = path.read_text(encoding="utf-8") if exists else None
        if current == code:
            entry["action"] = "unchanged"
        elif write:
            out_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(code, encoding="utf-8")
            entry["action"] = "rewritten" if exists else "written"
        else:
            entry["action"] = "would rewrite" if exists else "would write"
        entry["after"] = _module_version(code)
        report.append(entry)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="report without writing")
    parser.add_argument("--all", action="store_true", help="also write modules that do not exist yet")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args()

    report = recompile(write=not args.dry_run, include_missing=args.all)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report:
            line = f"{e['action']:<14} {e['workflow']:<40} {e['before']:>8} -> {e.get('after', '-')}"
            print(line + (f"  ({e['error']})" if "error" in e else ""))
        print(f"\n{len(report)} module(s); "
              f"{sum(1 for e in report if e['action'] == 'error')} could not be compiled.")
    return 1 if any(e["action"] == "error" for e in report) else 0


if __name__ == "__main__":
    raise SystemExit(main())
