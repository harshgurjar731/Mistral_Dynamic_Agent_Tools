"""Inventory of stored workflows for the Mistral 2.0 upgrade (plan phase 0).

Reads every row of ``workflow_definitions`` directly (all workspaces, no
scoping) and reports what the Workflows SDK v4 migration has to regenerate:
step types, connector steps, parallel groups, human reviews, agent steps and
which compiled module each workflow has on disk.

Read-only. Usage, from backend/:

    python scripts/mistral2_inventory.py            # table
    python scripts/mistral2_inventory.py --json     # machine-readable
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text  # noqa: E402

from app.config import settings  # noqa: E402


def _workflows_dir() -> Path:
    raw = os.environ.get("MISTRAL_WORKFLOWS_DIR") or getattr(settings, "MISTRAL_WORKFLOWS_DIR", "") or "../mistral_workflows"
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    return path.resolve()


def _module_version(source: str) -> str:
    """Which Workflows SDK majors the compiled module loads on.

    ``v3`` — written before the upgrade: display name and description in
    ``@workflow.define`` and a bare ``ToolCallClient`` import, both of which v4
    rejects. ``v3+v4`` — the current compiler's output, which loads on both.
    """
    if "workflow_display_name=" in source or (
        "ToolCallClient" in source and "ConnectorClient" not in source
    ):
        return "v3"
    if "@workflows.workflow.define(" in source:
        return "v3+v4"
    return "unknown"


def collect(database_url: str | None = None) -> list[dict]:
    engine = create_engine(database_url or settings.DATABASE_URL)
    with engine.connect() as conn:
        # workspace_id is added by app.auth.scoping on the app's first start;
        # a database the app has not opened since then has no such column.
        rows = [dict(r._mapping) for r in conn.execute(text("SELECT * FROM workflow_definitions"))]
    out_dir = _workflows_dir()
    report = []
    for row in rows:
        workspace_id, name = row.get("workspace_id"), row["name"]
        definition_json, updated_at = row["definition_json"], row.get("updated_at")
        try:
            definition = json.loads(definition_json)
        except ValueError:
            report.append({"workspace_id": workspace_id, "name": name, "error": "definition is not JSON"})
            continue
        steps = definition.get("steps") or []
        types = Counter(str(s.get("type", "?")) for s in steps)
        groups = {s.get("parallel_group") for s in steps if s.get("parallel_group")}
        connectors = sorted({str((s.get("config") or {}).get("connector_id") or (s.get("config") or {}).get("connector") or "?")
                             for s in steps if s.get("type") == "connector"})
        agent_ids = sorted({str((s.get("config") or {}).get("agent_id")) for s in steps
                            if s.get("type") == "agent" and (s.get("config") or {}).get("agent_id")})
        module = out_dir / f"workflow_{name}.py"
        report.append({
            "workspace_id": workspace_id,
            "name": name,
            "updated_at": str(updated_at) if updated_at else None,
            "steps": len(steps),
            "step_types": dict(types),
            "parallel_groups": len(groups),
            "human_reviews": types.get("human_review", 0),
            "connectors": connectors,
            "agents": agent_ids,
            "compiled_module": module.name if module.exists() else None,
            "module_sdk": _module_version(module.read_text(encoding="utf-8")) if module.exists() else None,
        })
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    parser.add_argument("--database-url", help="defaults to settings.DATABASE_URL")
    args = parser.parse_args()
    report = collect(args.database_url)
    if args.json:
        print(json.dumps(report, indent=2))
        return
    print(f"{len(report)} stored workflow(s)\n")
    print(f"{'workspace':<14} {'workflow':<48} {'steps':>5} {'par':>4} {'rev':>4} {'conn':>4} {'module':<8}")
    for r in sorted(report, key=lambda r: (str(r.get('workspace_id')), r['name'])):
        if "error" in r:
            print(f"{str(r['workspace_id'])[:14]:<14} {r['name'][:48]:<48} ERROR {r['error']}")
            continue
        print(f"{str(r['workspace_id'] or 'default')[:14]:<14} {r['name'][:48]:<48} {r['steps']:>5} "
              f"{r['parallel_groups']:>4} {r['human_reviews']:>4} {len(r['connectors']):>4} "
              f"{r['module_sdk'] or '-':<8}")
    totals = Counter()
    for r in report:
        totals.update(r.get("step_types") or {})
    print("\nstep types:", dict(totals))
    print("with connectors:", sum(1 for r in report if r.get("connectors")),
          "| with human review:", sum(1 for r in report if r.get("human_reviews")),
          "| with parallel groups:", sum(1 for r in report if r.get("parallel_groups")),
          "| compiled modules on disk:", sum(1 for r in report if r.get("compiled_module")))


if __name__ == "__main__":
    main()
