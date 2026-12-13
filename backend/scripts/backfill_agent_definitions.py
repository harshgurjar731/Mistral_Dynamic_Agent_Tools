"""Record every existing Mistral agent in ``agent_definitions`` (plan phase 4, task 4.4).

Agents created before the table existed have no row. Without one they run on
``AGENT_RUNTIME_DEFAULT`` like any agent, so this is not needed for them to
keep working; it is what lets a person see them and move one to another
runtime or provider. Every row is written with ``runtime=beta_api`` and
``provider=mistral``, exactly how the agent runs today; an existing row keeps
its runtime and provider and only has its definition refreshed.

Lists each enabled workspace's agents with that workspace's key (read-only
on Mistral). ``--platform`` also records the agents of the platform key
(``MISTRAL_API_KEY``) as rows with no workspace.

Usage, from backend/:

    python scripts/backfill_agent_definitions.py --dry-run
    python scripts/backfill_agent_definitions.py [--platform]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _spec(raw: dict) -> dict:
    return {k: raw.get(k) for k in ("instructions", "tools", "completion_args", "guardrails", "handoffs")}


def backfill_current(*, write: bool) -> list[dict]:
    """Rows for the agents of the current key (the workspace in context)."""
    from app.agents_runtime import definitions
    from app.services import agent_listing

    report = []
    for raw in agent_listing.all_raw(use_cache=False):
        agent_id, name = raw.get("id"), raw.get("name") or raw.get("id")
        if not agent_id:
            continue
        existing = definitions.get(agent_id)
        entry = {"agent_id": agent_id, "name": name, "model": raw.get("model"),
                 "action": "refresh" if existing else "add"}
        if write:
            definitions.record(agent_id, name, model=raw.get("model") or "", spec=_spec(raw),
                               version=raw.get("version"), origin="backfill")
        report.append(entry)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="list what would be recorded, write nothing")
    parser.add_argument("--platform", action="store_true", help="also record the platform key's agents")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    from app.auth import store
    from app.auth.context import unscoped, use_workspace
    from app.db_setup import prepare_database

    prepare_database(seed_rules=False)
    with unscoped():
        workspaces = [w for w in store.list_workspaces() if not w.get("disabled")]

    results: dict[str, list[dict] | str] = {}
    scopes = [(w["id"], w.get("name") or w["id"]) for w in workspaces]
    if args.platform:
        scopes.append((None, "(platform)"))
    for ws_id, label in scopes:
        with use_workspace(ws_id):
            try:
                results[label] = backfill_current(write=not args.dry_run)
            except Exception as e:  # one workspace's bad key must not stop the rest
                results[label] = f"error: {type(e).__name__}: {e}"

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for label, rows in results.items():
            if isinstance(rows, str):
                print(f"{label}: {rows}")
                continue
            added = sum(1 for r in rows if r["action"] == "add")
            print(f"{label}: {len(rows)} agent(s), {added} new, {len(rows) - added} already recorded"
                  + (" (dry run)" if args.dry_run else ""))
    return 1 if any(isinstance(r, str) for r in results.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
