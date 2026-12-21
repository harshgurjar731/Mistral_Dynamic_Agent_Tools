"""
Planner benchmark — plan reference goals end to end and score what comes out.

Run whenever a planning prompt, a layer or a model route changes:

    python -m evals.planner_benchmark                          # every goal, cleaned up afterwards
    python -m evals.planner_benchmark --set short              # the five one-paragraph goals
    python -m evals.planner_benchmark --goal sme_equipment_finance --keep
    python -m evals.planner_benchmark --out evals/results/run.json
    python -m evals.planner_benchmark --out new.json --compare evals/results/baseline.json

Each goal is planned by the real workflow pipeline on the configured models
(questions take their default — there is nobody to ask), including the Verify
stage's dry run. The Tool Service must be running (``TOOL_SERVICE_URL``).

Goal sets
---------
* ``short``     five one-paragraph goals
* ``long``      long-context goals: a real process document (and industry pack)
                pasted into the request, 25,000–55,000 characters
* ``database``  goals on the Order to Cash test database (``test_assets/o2c_postgres``);
                skipped unless ``O2C_DATABASE_URL`` is set (environment or ``.env``).
                The connection is saved as ``O2C_DB`` (read-only) if it is not there.

What a plan scores on
---------------------
* ``contract``      a data contract was decided and passes its own checks
* ``valid``         the workflow validated (after any rewinds)
* ``dry_run``       every designed scenario passed (after any repairs)
* ``ready``         the run-ready status, when the readiness gate exists
* ``activities``    activity builds: total, built on the first pass, after the
                    automatic retry, and in the end
* ``requirements``  requirement coverage, when the requirements list exists
* ``plan_review``   when the plan was shown and how many change rounds it took
* ``chain_check``   activity chain-check failures and rebuilds, when it exists
* ``self_repairs``  decisions that needed their self-check repair
* ``rewinds``       times validation sent the plan back to an earlier layer
* ``repairs``       dry-run repair rounds applied
* ``stage_seconds`` wall time of each pipeline stage
* ``decisions``     model calls made by the backend, their prompt characters and
                    time (the Tool Service's own calls are not counted)

The measures that later phases add are read when present and left out when not,
so the same file scores the code before and after a change.

Baseline on an older commit
---------------------------
Copy this file into a worktree of that commit and run it there, with the same
``.env`` and a Tool Service started from the same worktree::

    git worktree add ../mdat-baseline 46c715f
    cp backend/evals/planner_benchmark.py ../mdat-baseline/backend/evals/
    cp backend/.env ../mdat-baseline/backend/.env
    cd ../mdat-baseline/backend && python -m evals.planner_benchmark --out baseline.json

Everything a plan created (agents, activities, the workflow) is rolled back
afterwards unless ``--keep`` is given. This costs real model calls.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parents[2]

GOALS: dict[str, str] = {
    "sme_equipment_finance": (
        "Build a credit decision workflow for SME equipment finance applications: screen the "
        "application, check it is complete, require a 10% deposit, calculate the monthly instalment, "
        "DSCR and loan-to-value, screen against the internal watchlist, assess credit risk from the "
        "internal credit file, apply the lending policy to approve, refer or decline with recorded "
        "reasons, send referrals and amounts above £250,000 to an underwriter, and draft a decision "
        "letter checked by output moderation."),
    "insurance_claim_triage": (
        "Triage motor insurance claims: validate the claim form, check the policy was active on the "
        "loss date, compute the excess and the payable amount, score fraud indicators, route "
        "high-risk claims to a human investigator, and draft the settlement or rejection letter."),
    "invoice_processing": (
        "Process supplier invoices: extract the line items, match them to the purchase order within "
        "a 2% tolerance, compute VAT and totals, flag duplicates, and send mismatches for approval "
        "before producing the payment record."),
    "kyc_onboarding": (
        "Onboard a new retail banking customer: validate identity details, screen against sanctions "
        "and PEP lists, assess risk as low, medium or high from the declared occupation, country and "
        "expected activity, require enhanced due diligence review for high risk, and draft the "
        "welcome or decline message."),
    "it_incident_routing": (
        "Route IT incidents: classify the incident category and priority from the description, look "
        "up the affected service owner, compute the SLA deadline from the priority, escalate P1 "
        "incidents to on-call, and draft the acknowledgement to the reporter."),
}


# ── Long-context goals ──────────────────────────────────────────────────────


def as_document(value: Any, depth: int = 0) -> str:
    """A JSON document rendered as indented text, the way a pasted policy reads."""
    pad = "  " * depth
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            label = str(key).replace("_", " ")
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}{label}:")
                lines.append(as_document(item, depth + 1))
            elif item not in (None, "", [], {}):
                lines.append(f"{pad}{label}: {item}")
        return "\n".join(lines)
    if isinstance(value, list):
        lines = []
        for item in value:
            if isinstance(item, (dict, list)):
                body = as_document(item, depth + 1).lstrip()
                lines.append(f"{pad}- {body}")
            else:
                lines.append(f"{pad}- {item}")
        return "\n".join(lines)
    return f"{pad}{value}"


def _read_json(relative: str) -> Any:
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def long_goals() -> dict[str, str]:
    """Goals whose request carries a whole process document — what a user pastes."""
    mortgage = (
        "Build an end-to-end residential mortgage approval workflow. Follow the process document "
        "and the industry rules below exactly: every stage, decision rule, threshold, control and "
        "exception in them must be implemented.\n\n=== PROCESS DOCUMENT ===\n"
        + as_document(_read_json("backend/app/process/examples/residential_mortgage_approval.json"))
        + "\n\n=== INDUSTRY RULES ===\n"
        + as_document(_read_json("test_assets/industry_knowledge/mortgage_affordability_pack.json")))
    kyc = (
        "Build a customer onboarding (KYC) workflow for a retail bank. It must follow the process "
        "document below exactly: every stage, decision rule, threshold, control and exception in it "
        "must be implemented.\n\n=== PROCESS DOCUMENT ===\n"
        + as_document(_read_json("backend/app/process/examples/kyc_customer_onboarding.json")))
    return {"long_mortgage_approval": mortgage, "long_kyc_onboarding": kyc}


# ── Database goals ──────────────────────────────────────────────────────────

O2C_CONNECTION = "O2C_DB"

DATABASE_GOALS: dict[str, str] = {
    "o2c_order_intake": (
        "Build an order intake workflow for our manufacturing order-to-cash process, on the O2C_DB "
        "database (customer_orders, customer_order_lines, customers, customer_purchase_orders, "
        "customer_item_specifications, items, inventory_on_hand, plants, payment_terms). For one "
        "received order: check the customer purchase order is still valid on the order date, the "
        "shipping plant is active and every item's customer specification is set up; reject the "
        "order with the reason when any check fails; route an order whose specification is pending "
        "setup to sales and marketing; for an accepted order compute, per line, how much can be "
        "reserved from stock on hand and how much must be made; hold the shipment when the payment "
        "term is PREPAY until payment is received; and return the order decision with its reasons."),
}


def _dotenv_value(key: str) -> str:
    value = os.environ.get(key)
    if value is not None:
        return value.strip()
    try:
        from dotenv import dotenv_values

        return str(dotenv_values(".env").get(key) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def ensure_o2c_connection() -> Optional[str]:
    """The O2C test database's connection name, saving it once. None: not configured."""
    url = _dotenv_value("O2C_DATABASE_URL")
    if not url:
        return None
    from app.db_connections import store as databases

    if databases.find(O2C_CONNECTION) is None:
        databases.create({
            "name": O2C_CONNECTION, "label": "Order to Cash (test)", "url": url,
            "access": "read_only",
            "description": "Order to Cash demo database: orders, customers, items, stock, "
                           "plants, invoices, payments (test_assets/o2c_postgres).",
        }, actor="benchmark", origin="benchmark")
    return O2C_CONNECTION


def goal_sets() -> dict[str, Callable[[], dict[str, str]]]:
    return {
        "short": lambda: dict(GOALS),
        "long": long_goals,
        "database": lambda: dict(DATABASE_GOALS),
    }


def all_goals() -> dict[str, str]:
    out: dict[str, str] = {}
    for build in goal_sets().values():
        out.update(build())
    return out


# ── Scoring ─────────────────────────────────────────────────────────────────


def stage_seconds(ctx: Any) -> dict[str, float]:
    """Wall time of each pipeline stage, from the layer events the run emitted."""
    try:
        from app.core.stages import Stage
        from app.layers import workflow_pipeline

        stages = {e.name for e in getattr(workflow_pipeline, "_entries", []) if isinstance(e, Stage)}
    except Exception:  # noqa: BLE001
        stages = set()
    out: dict[str, float] = {}
    for event in ctx.events:
        data = event.data if isinstance(event.data, dict) else {}
        if (event.event == "layer" and data.get("name") in stages
                and data.get("state") in ("completed", "failed") and data.get("ms") is not None):
            out[data["name"]] = round(out.get(data["name"], 0.0) + data["ms"] / 1000, 1)
    return out


def score(ctx: Any) -> dict:
    """The benchmark's measures for one finished plan (pure: reads the context only)."""
    from app.core.stages import REWIND_COUNT_KEY
    from app.layers.workflow.data_contract_layer import check_contract, contract_of
    from app.layers.workflow.finalize_layers import VALIDATION_FAILED_KEY

    spec = ctx.workflow_spec
    meta = ctx.metadata
    contract = contract_of(spec) if spec else None
    dry = meta.get("dry_run") or {}
    repairs = sum(1 for r in dry.get("rounds") or [] if (r.get("repair") or {}).get("applied"))
    self_repairs = [e.data for e in ctx.events if e.event == "sublayer"
                    and str((e.data or {}).get("id", "")).startswith("repair_")]
    readiness = meta.get("readiness") or {}
    result = {
        "error": ctx.error,
        "contract": bool(contract) and not check_contract(contract, spec.capabilities),
        "valid": spec is not None and spec.definition is not None and not meta.get(VALIDATION_FAILED_KEY),
        "dry_run": bool(dry.get("passed")),
        "scenarios": [{"name": o.get("name"), "passed": o.get("passed"), "problems": o.get("problems", [])[:3]}
                      for o in dry.get("scenarios") or []],
        "self_repairs": len(self_repairs),
        "unresolved_checks": meta.get("unresolved_postconditions") or {},
        "rewinds": int(meta.get(REWIND_COUNT_KEY) or 0),
        "repairs": repairs,
        "steps": len(spec.definition.steps) if spec is not None and spec.definition is not None else 0,
        "goal_chars": len(ctx.query or ""),
        "stage_seconds": stage_seconds(ctx),
    }
    # Measures that later phases add — read when present.
    for key, source in (("activities", "activity_build_stats"), ("requirements", "requirement_coverage"),
                        ("plan_review", "plan_review_stats"), ("chain_check", "chain_check")):
        if meta.get(source) is not None:
            result[key] = _summary(meta[source])
    if readiness:
        result["ready"] = readiness.get("status") == "ready"
        result["readiness"] = {k: readiness.get(k) for k in ("status", "problems") if k in readiness}
    return result


def _summary(value: Any) -> Any:
    """Counts and short lists only — the report stays readable."""
    if isinstance(value, dict):
        return {k: (v[:10] if isinstance(v, list) else v) for k, v in value.items()
                if not isinstance(v, dict) or len(json.dumps(v, default=str)) < 2000}
    return value


@contextlib.contextmanager
def _track_calls():
    """The decision-call tally, on code that has it (an older commit may not)."""
    try:
        from app.core.decision import track_calls
    except ImportError:
        yield None
        return
    with track_calls() as stats:
        yield stats


async def plan(goal: str, keep: bool) -> dict:
    from app.core.context import PipelineContext
    from app.dependencies import get_mistral_client
    from app.layers import workflow_pipeline
    from app.layers.workflow import plan_control

    ctx = PipelineContext(query=goal, client=get_mistral_client())
    started = time.monotonic()
    with _track_calls() as stats:
        await workflow_pipeline.execute(ctx)
    result = {**score(ctx), "seconds": round(time.monotonic() - started)}
    try:
        from app.core.decision import ACCESS_DENIED_KEY
    except ImportError:  # an older commit stops on it differently, or not at all
        ACCESS_DENIED_KEY = None
    if ACCESS_DENIED_KEY and ctx.metadata.get(ACCESS_DENIED_KEY):
        result["access_denied"] = ctx.metadata[ACCESS_DENIED_KEY]
    if stats is not None:
        result["decisions"] = {"calls": stats["calls"], "chars_in": stats["chars_in"],
                               "seconds": stats["seconds"],
                               "by_phase": dict(sorted(stats["by_phase"].items(),
                                                       key=lambda kv: -kv[1]["seconds"]))}
    if not keep:
        try:
            await plan_control.roll_back_plan(ctx, "benchmark clean-up")
        except Exception as e:  # noqa: BLE001
            result["cleanup_error"] = str(e)
    return result


# ── Comparison ──────────────────────────────────────────────────────────────

_COMPARED = ("valid", "dry_run", "ready", "seconds", "rewinds", "repairs", "self_repairs")


def compare(old: dict, new: dict) -> list[str]:
    """One line per goal and measure that both reports have, old → new."""
    lines = []
    for goal in sorted(set(old) & set(new)):
        a, b = old[goal], new[goal]
        cells = []
        for key in _COMPARED:
            if key in a or key in b:
                cells.append(f"{key} {a.get(key)}→{b.get(key)}")
        for key in ("calls", "chars_in"):
            x, y = (a.get("decisions") or {}).get(key), (b.get("decisions") or {}).get(key)
            if x is not None or y is not None:
                cells.append(f"{key} {x}→{y}")
        x, y = (a.get("activities") or {}), (b.get("activities") or {})
        if x or y:
            cells.append(f"activities first-pass {x.get('first_pass')}/{x.get('total')}"
                         f"→{y.get('first_pass')}/{y.get('total')}")
        lines.append(f"{goal}: " + ", ".join(cells))
    return lines


# ── Entry point ─────────────────────────────────────────────────────────────


def _load_env_into_process() -> None:
    """Put ``.env`` into the environment for keys not already set.

    Older commits read model-route overrides (``ROUTE_*``) only from the process
    environment; loading them here makes a baseline run use the same models as
    the current code does.
    """
    try:
        from dotenv import load_dotenv

        load_dotenv(".env", override=False)
    except Exception:  # noqa: BLE001
        pass


async def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--set", choices=["all", *goal_sets()], default="all",
                    help="which goals to plan (default: all)")
    ap.add_argument("--goal", action="append", help="plan only this goal (repeatable)")
    ap.add_argument("--keep", action="store_true", help="keep what each plan created")
    ap.add_argument("--out", help="write the full report as JSON")
    ap.add_argument("--compare", help="a previous report to compare against")
    args = ap.parse_args(argv)

    _load_env_into_process()
    from app.db_setup import prepare_database

    prepare_database(seed_rules=False)
    # What the app's startup does before any request: the planner reads the
    # shared client, and blocking SDK calls run on the sized thread pool.
    from app.core.runtime import configure_threads
    from app.dependencies import init_mistral_client

    configure_threads()
    init_mistral_client()
    goals = all_goals() if args.set == "all" else goal_sets()[args.set]()
    if args.goal:
        known = all_goals()
        unknown = [g for g in args.goal if g not in known]
        if unknown:
            ap.error(f"unknown goal(s): {', '.join(unknown)} — choose from {', '.join(sorted(known))}")
        goals = {g: known[g] for g in args.goal}
    if any(g in DATABASE_GOALS for g in goals):
        try:
            connection = ensure_o2c_connection()
        except Exception as e:  # noqa: BLE001
            connection = None
            print(f"O2C database unavailable ({type(e).__name__}: {e})", flush=True)
        if connection is None:
            skipped = [g for g in goals if g in DATABASE_GOALS]
            print(f"Skipping {', '.join(skipped)}: O2C_DATABASE_URL is not set or not reachable.", flush=True)
            goals = {g: t for g, t in goals.items() if g not in DATABASE_GOALS}

    report = {}
    for key, text in goals.items():
        print(f"── {key} ({len(text):,} characters)", flush=True)
        try:
            report[key] = await plan(text, args.keep)
        except Exception as e:  # noqa: BLE001 — one goal failing does not stop the benchmark
            report[key] = {"error": f"{type(e).__name__}: {e}"}
        r = report[key]
        print(f"   contract={r.get('contract')} valid={r.get('valid')} dry_run={r.get('dry_run')} "
              f"ready={r.get('ready')} rewinds={r.get('rewinds')} repairs={r.get('repairs')} "
              f"seconds={r.get('seconds')} calls={(r.get('decisions') or {}).get('calls')}"
              + (f" error={r['error']}" if r.get("error") else ""), flush=True)
        if r.get("access_denied"):
            # Every later goal would be refused the same way.
            print(f"Stopped: {r['access_denied']}", flush=True)
            break
    passed = sum(1 for r in report.values() if r.get("valid") and r.get("dry_run"))
    print(f"\n{passed} of {len(report)} goal(s) planned valid and passed their dry run.")
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, default=str)
    if args.compare:
        with open(args.compare, encoding="utf-8") as fh:
            print("\nCompared with " + args.compare + ":")
            for line in compare(json.load(fh), report):
                print("  " + line)
    return 0 if passed == len(report) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
