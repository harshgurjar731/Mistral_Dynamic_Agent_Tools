"""Upload the Tool Service's built-in synthesis prompts to Mistral's prompts registry.

Each registry-backed prompt (``app/prompt_registry.py``) becomes a registry
prompt named ``tool-service.<key>``: created when the workspace has none of
that name, otherwise given a new version. The new versions get the alias
passed (``staging`` by default), so nothing changes for the Tool Service until
``PROMPT_REGISTRY_ALIAS`` names that alias. Moving ``production`` is a
separate, deliberate step: run again with ``--alias production``.

Without ``--write`` it only lists what it would upload. The key used is
``MISTRAL_API_KEY`` (the workspace the prompts are created in).

Usage, from tool-service/:

    python scripts/publish_prompts.py                     # list only
    python scripts/publish_prompts.py --write             # alias staging
    python scripts/publish_prompts.py --write --alias production
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--alias", default="staging", help="alias for the new versions (default staging)")
    parser.add_argument("--write", action="store_true", help="upload; without it, only list")
    parser.add_argument("--only", action="append", default=[], help="a prompt key to upload (repeatable)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    from app import prompt_registry

    prompts = prompt_registry.builtin_prompts()
    unknown = [k for k in args.only if k not in prompts]
    if unknown:
        parser.error(f"unknown prompt key(s): {', '.join(unknown)} (known: {', '.join(prompts)})")
    keys = args.only or list(prompts)

    report = []
    for key in keys:
        entry = {"key": key, "name": prompt_registry.registry_name(key), "alias": args.alias,
                 "chars": len(prompts[key])}
        if args.write:
            try:
                entry.update(prompt_registry.publish(key, prompts[key], args.alias))
            except Exception as e:  # noqa: BLE001 — report every prompt, then fail
                entry["error"] = f"{type(e).__name__}: {e}"
        report.append(entry)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report:
            outcome = e.get("error") or e.get("action") or "would upload"
            print(f"{e['name']} ({e['chars']} chars) @{e['alias']}: {outcome}")
    return 1 if any("error" in e for e in report) else 0


if __name__ == "__main__":
    raise SystemExit(main())
