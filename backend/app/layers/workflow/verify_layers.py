"""
The Verify stage — a planned workflow is run before anyone relies on it.

Validation proves a workflow is well-formed; it cannot prove it works. The
recording's workflow validated and then failed its first run five times. Here,
before the user reviews it:

    ScenarioDesignLayer   the best model designs test scenarios: the designed
                          example plus cases drawn from the process's decision
                          rules, each with the outcome the rules determine
    WorkflowDryRunLayer   runs every scenario end to end (connectors and human
                          reviews stubbed — ``dry_run``), checks each step, each
                          typed output and each expected outcome, and when
                          something fails hands the failures to Refine with AI
                          (the planned fix: workflow edits and activity-code
                          rebuilds), applies the fix and runs again

Every scenario run and every repair is streamed as a sublayer of its layer.
The review's "Test" runs the same verification again (``run_verification``).

Three rules keep the repair honest (each from a deployed plan that broke one):

* **A failure has a kind** (``workflow_engine.failures``). A step the model
  service did not answer is *transient*: the scenario is run again, and if it
  still cannot complete it is reported as not completed — never repaired. All
  17 failed dry runs of one plan were one agent timing out; the repairs rewrote
  three working activities.
* **An expectation must name a field that exists.** Paths are checked against
  each step's declared output and corrected or dropped before anything runs;
  expectations on steps a failed run never reached are not counted at all.
* **A repair is kept only if it helps.** The best state seen is remembered; a
  repair that leaves the workflow invalid, or does not make more scenarios
  pass, is undone.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from typing import Any, Optional

from app.core.context import PipelineContext
from app.core.decision import LONG_TIMEOUT_MS, fit_json
from app.core.stages import emit_sublayer
from app.layers.workflow.base import WorkflowDecisionLayer, WorkflowStepLayer
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

SCENARIOS_KEY = "dry_run_scenarios"
#: What scenario design is told about the workflow's database (``db_connections.scenario_data``).
SCENARIO_DB_KEY = "dry_run_scenario_database"
RESULT_KEY = "dry_run"
#: ``async (revision, failed) -> bool`` — asked before a repair is applied. Set when the
#: user owns the design (a builder test); the planner applies its own repairs.
CONFIRM_REPAIR_KEY = "dry_run_confirm_repair"
#: Times a repair's fix is planned before the repair gives up (a model that did not answer).
PROPOSE_ATTEMPTS = 2
#: Scenarios run at once (each is a full run of the workflow).
SCENARIO_CONCURRENCY = 3
#: Seconds before a scenario the model service did not answer is run again (× the attempt).
TRANSIENT_WAIT = 4.0

SCENARIO_SYSTEM_PROMPT = """\
You design the test scenarios a newly built workflow is run on before anyone
relies on it. Each scenario is a complete run input and the outcome the
workflow's own rules determine for it.

- The FIRST scenario is the typical case — start from the designed example.
- Further scenarios exercise the decision rules and thresholds in the process
  knowledge and the goal: each outcome the workflow can reach (e.g. approve,
  refer, decline), each boundary (just below / at a threshold), each stop
  condition. Prefer one scenario per distinct outcome.
- Every input must satisfy the RUN INPUT SCHEMA exactly: every required field,
  correct types, realistic and internally consistent values (amounts add up,
  dates are ordered).
- "expect" lists only what the rules determine, read from the workflow's
  variables by FULL PATH: step_<step id>_output.<record>.<field> (see the DATA
  CONTRACT). Expect decisions, enums, flags and computed figures — never exact
  model-written prose. Operators: "equals", "in" (a list), "exists" (true),
  "min" / "max" (numbers). Each expectation says "why" — the rule behind it.
- An expected figure must be the EXACT result of the rules on that input:
  compute it step by step before writing it, and never round or simplify it
  "for convenience" — a wrong expectation fails a correct workflow. When you
  are not certain of a figure, expect the decision it leads to instead.
- When a DATABASE section is given, the workflow reads that database: every
  identifier a query looks up must be a value that exists there (pick from the
  values listed), the rest of the input must agree with the rows returned for
  it, and expectations follow from those rows. This applies to the first
  scenario too — replace any invented identifier in the designed example.

## Output
{
  "scenarios": [
    {"name": "string", "description": "string", "input": {},
     "expect": [{"path": "step_<id>_output.<record>.<field>", "equals": "<value>", "why": "string"}]}
  ],
  "reasoning": "string"
}
"""

SCENARIO_USER_PROMPT = """\
GOAL:
{goal}

STEPS:
{steps}

RUN INPUT SCHEMA:
{input_schema}

DESIGNED EXAMPLE INPUT:
{example}
{contract}
Design at most {count} scenarios.
"""


#: The connection grounded scenarios bind their rows on (None: designed as before).
GROUNDING_KEY = "dry_run_scenario_grounding"

GROUNDED_SYSTEM_PROMPT = """\
You design the test scenarios a newly built workflow is run on before anyone
relies on it. The workflow works on the user's database. Every scenario starts
from REAL ROWS of that database, found by conditions you write, and its run
input and expected outcome are built from those rows — never invented.

- The FIRST scenario is the typical case. Further scenarios exercise the
  decision rules, thresholds and exceptions in the goal: each outcome the
  workflow can reach, each stop condition. Prefer one per distinct outcome.
- "preconditions" find the rows, in order. Each is {{"entity": <a TABLE below>,
  "bind": <a new name>, "where": {{field: value | {{"op": value}}}}}}, with ops
  eq ne lt le gt ge in not_in is_null like. Use only the TABLES' fields and,
  for a field with "one of", only those values. Optional: "absent":
  [{{"entity": <table>, "on": {{<its field>: <this table's field>}}}}] (rows with no
  related row there), "all": true (bind every matching row as a list, for
  lines), "min_rows": n, "order_by": <field>. A later precondition reads an
  earlier binding: "where": {{"shipment_id": "$shipment.shipment_id"}}.
- "$name.field" is a bound value; {{"expr": "<expression>"}} is computed from the
  bindings in the expression language below (a list binding is a list:
  lines.map(l, {{'line_no': string(l.line_no), 'qty': l.qty}})).
- "run_input": {{"from": "template", "template": {{…}}}} — the run input in the
  RUN INPUT SCHEMA's exact shape, every value that exists in the database a
  "$name.field" or an expression over the bindings. A case that needs other
  values (a rejected quantity, a damaged line) computes them from the rows
  (l.qty - 1), it does not invent identifiers.
- "expect": [{{"path": "step_<id>_output.<record>.<field>", "equals": <value>,
  "why": "…"}}] read by FULL PATH (see the DATA CONTRACT). Make each expected
  value a bound value or an expression whenever the outcome follows from the
  rows (identifiers echoed, quantities, amounts, counts) — those are checked.
  A plain literal you choose (a decision word) is only a guess: it is
  reported, never fails the test. Never expect model-written prose.
- "effects": rows a writing step must leave, [{{"entity", "action": insert |
  update | delete, "count"?, "where"?: {{…}}, "values"?: {{…}}}}], values bound or
  computed. "no_effects": tables the scenario must not change.

EXPRESSION LANGUAGE:
{signatures}
## Output
{{"scenarios": [{{"name": "string", "description": "string", "preconditions": [],
   "run_input": {{"from": "template", "template": {{}}}}, "expect": [],
   "effects": [], "no_effects": []}}],
 "reasoning": "string"}}
"""


def _definition(ctx: PipelineContext):
    return getattr(ctx.workflow_spec, "definition", None)


def grounding_connection(definition) -> Optional[str]:
    """The SQL connection scenarios are grounded on: the one the workflow uses,
    with a catalog (IR_COMPILER). None designs scenarios as before."""
    from app.config import settings

    if definition is None or not getattr(settings, "IR_COMPILER", False):
        return None
    try:
        from app.gateway import connections as gw_connections
        from app.systems import catalog, discovery
        from app.verification import effects as step_effects

        sql = [name for name in step_effects.connections_used(definition)
               if (c := gw_connections.get(name)) is not None and c.adapter == "sql"]
        if len(sql) != 1:
            return None
        discovery.ensure(sql[0])
        system = catalog.system(sql[0])
        return sql[0] if system and system.get("discovery_status") == "ok" else None
    except Exception as e:  # noqa: BLE001 — scenarios are designed without it
        logger.info("Scenarios not grounded on a database: %s", e)
        return None


def _expectation_value(e: dict) -> Any:
    """A build expectation ``{path, equals | in | min | max | exists}`` as one value."""
    if "equals" in e:
        return e["equals"]
    return {k: e[k] for k in ("in", "exists", "min", "max") if k in e}


def expectation_trusted(scenario: dict, e: dict) -> bool:
    """A miss may fail the scenario: its value is read from the bound rows or
    computed from them, or a person wrote or approved the scenario."""
    from app.verification import scenarios as stored

    if not scenario.get("grounded"):
        return True     # older scenarios: their misses go to the expectation review
    if scenario.get("approved_by") or scenario.get("source") == "user":
        return True
    return stored.is_derived(_expectation_value(e))


def ground(scenario: dict, connection: Optional[str], copy_set: Optional[str],
           masked_values: Optional[set] = None) -> tuple[dict, dict]:
    """Bind a grounded scenario's preconditions on ``copy_set`` (None: the live
    system, read-only, personal data masked — ``masked_values`` collects what was
    masked) and build its run input. ``(bindings, run input)``.
    Raises ``scenarios.BindError`` / ``scenarios.ScenarioError``."""
    from app.verification import scenarios as stored

    extra = {"masked_values": masked_values} if masked_values is not None else {}
    bindings = stored.bind(scenario, copy_set=copy_set, connection=scenario.get("connection") or connection,
                           **extra)
    return bindings, stored.build_input(scenario, bindings)


def masked_paths(value: Any, masked_values: set, path: tuple = ()) -> list[tuple]:
    """Paths (keys and indexes) of the leaves of ``value`` that are masked values."""
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in masked_paths(v, masked_values, (*path, k))]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in masked_paths(v, masked_values, (*path, i))]
    hashable = isinstance(value, (str, int, float)) and not isinstance(value, bool)
    return [path] if hashable and value in masked_values else []


def _at(value: Any, path: tuple) -> Any:
    for key in path:
        if isinstance(key, int):
            if not isinstance(value, list) or key >= len(value):
                raise KeyError(key)
        elif not isinstance(value, dict) or key not in value:
            raise KeyError(key)
        value = value[key]
    return value


def unmasked_example(value: Any, example: Any, paths: list) -> tuple[bool, Any]:
    """``value`` with each masked leaf (``paths``, relative to it) put back to what
    ``example`` holds there. ``(False, None)`` when the example has nothing there:
    the field then keeps its example."""
    out = json.loads(json.dumps(value, default=str))
    for path in paths:
        try:
            original = _at(example, path)
        except KeyError:
            return False, None
        if not path:
            return True, original
        parent = _at(out, path[:-1])
        parent[path[-1]] = original
    return True, out


def resolved_expectations(scenario: dict, bindings: dict) -> list[dict]:
    """The scenario's expectations with bound values and expressions replaced."""
    from app.verification import scenarios as stored

    out = []
    for e in scenario.get("expect") or []:
        e2 = dict(e)
        for key in ("equals", "in", "min", "max"):
            if key in e2:
                e2[key] = stored.resolve(e2[key], bindings)
        e2["trusted"] = expectation_trusted(scenario, e)
        out.append(e2)
    return out


def _example(definition) -> dict:
    from app.workflow_inputs.designer import example_payload_of

    try:
        return example_payload_of(definition.input_schema) or {}
    except Exception:  # noqa: BLE001
        return {}


def _coverage_block(definition) -> str:
    """What the scenarios together should reach (design §11.1): each decision-table
    rule and each step that writes. Empty when there is nothing to cover."""
    from app.verification import scenarios as stored

    try:
        targets = stored.coverage_targets(definition)
    except Exception as e:  # noqa: BLE001 — coverage is advice to the designer, not a gate here
        logger.debug("Coverage targets unavailable: %s", e)
        return ""
    if not targets:
        return ""
    lines = []
    for t in targets[:40]:
        if t["kind"] == "decision":
            lines.append(f"- step '{t['step']}' rule {t['rule']}"
                         + (f" (then {json.dumps(t.get('then'), default=str)[:160]})" if t.get("then") else ""))
        else:
            lines.append(f"- step '{t['step']}' writes to the database: at least one scenario must reach it")
    return ("\n\nCOVERAGE — between them the scenarios should reach each of these "
            "(one scenario may reach several):\n" + "\n".join(lines) + "\n")


def _keep_scenarios(definition, designed: list[dict]) -> None:
    """Store the designed scenarios for verification (source "model", so their
    expectations count as model-made until a person approves them)."""
    import re as _re

    from app.verification import scenarios as stored

    if definition is None:
        return
    try:
        # A scenario a person wrote or approved is theirs: a rebuild never replaces it.
        kept = {s["id"] for s in stored.list_for(definition.name, include_retired=True)
                if s.get("approved_by") or s.get("source") == "user" or s.get("status") == "retired"}
    except Exception:  # noqa: BLE001
        kept = set()
    for sc in designed:
        sid = _re.sub(r"[^a-z0-9_]+", "_", str(sc.get("name") or "").lower()).strip("_")[:60] or "scenario"
        if not sid[0].isalpha():
            sid = f"s_{sid}"[:64]
        if sid in kept:
            continue
        if sc.get("grounded"):
            raw = {"id": sid, "title": sc.get("name"), "preconditions": sc.get("preconditions") or [],
                   "run_input": sc["run_input"], "setup": sc.get("setup") or [],
                   **({"connection": sc["connection"]} if sc.get("connection") else {}),
                   "expect": {"outputs": {e["path"]: _expectation_value(e) for e in sc.get("expect") or []},
                              "effects": sc.get("effects") or [], "no_effects": sc.get("no_effects") or []}}
        else:
            raw = {"id": sid, "title": sc.get("name"), "input": sc.get("input"), "expect": sc.get("expect") or []}
        try:
            stored.save(definition.name, raw, source="model")
        except Exception as e:  # noqa: BLE001 — the build's own dry run does not depend on it
            logger.debug("Scenario %s not stored: %s", sid, e)


class ScenarioDesignLayer(WorkflowDecisionLayer):
    """Test scenarios with the outcomes the process rules determine."""

    name = "scenario_design"
    requirements_view = "scenarios"
    label = "Design test scenarios"
    detail = "The typical case plus one scenario per outcome and threshold the process rules define."
    phase = "scenario design"
    process_view = "revision"
    status_message = "Designing test scenarios…"
    timeout_ms = LONG_TIMEOUT_MS
    temperature = 0.2
    max_repairs = 2

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings

        return super().should_run(ctx) and settings.WORKFLOW_DRY_RUN and _definition(ctx) is not None

    async def process(self, ctx: PipelineContext, next):  # noqa: A002 — the pipeline's name
        """Read what the database holds for the workflow's queries first (in a
        thread); after the decision, make the run form's example a scenario
        that works on that database."""
        from app.db_connections import scenario_data

        definition = _definition(ctx)
        try:
            ctx.metadata[SCENARIO_DB_KEY] = await asyncio.to_thread(scenario_data.context_for, definition)
        except Exception as e:  # noqa: BLE001 — scenarios are still designed without it
            logger.warning("Database context for scenarios unavailable: %s", e)
            ctx.metadata[SCENARIO_DB_KEY] = {}
        # Grounded on real rows when the workflow's database has a catalog.
        ctx.metadata[GROUNDING_KEY] = await asyncio.to_thread(grounding_connection, definition)

        async def then(c: PipelineContext):
            await _align_example(c, self.name)
            return await next(c)

        approved = self._approved(ctx)
        if approved and not ctx.metadata[SCENARIO_DB_KEY].get("queries") and not ctx.metadata[GROUNDING_KEY]:
            from app.config import settings
            from app.workflow_inputs import run_input

            # The user approved these runs with the plan: they are the
            # scenarios as they are, when the run form takes their input.
            count = max(1, settings.WORKFLOW_DRY_RUN_SCENARIOS)
            definition = _definition(ctx)
            if len(approved) >= count and not any(run_input.check(definition, s["input"])
                                                  for s in approved):
                ctx.metadata[SCENARIOS_KEY] = approved[:count]
                ctx.set_layer_summary(self.name, f"{len(approved[:count])} approved example run(s): "
                                      + ", ".join(s["name"] for s in approved[:count]))
                ctx.emit("test_scenarios", json.dumps(ctx.metadata[SCENARIOS_KEY], default=str))
                return await next(ctx)
        return await super().process(ctx, then)

    def _approved(self, ctx: PipelineContext) -> list[dict]:
        """The example runs approved with the plan, as dry-run scenarios."""
        from app.layers.workflow.scenario_blueprint_layer import (
            SCENARIO_BLUEPRINT_KEY, dry_run_scenarios)

        runs = ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or []
        definition = _definition(ctx)
        if not runs or definition is None:
            return []
        return dry_run_scenarios(ctx.workflow_spec, runs, {s.id for s in definition.steps})

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        from app.config import settings
        from app.db_connections import scenario_data
        from app.layers.workflow.data_contract_layer import wiring_block

        definition = _definition(ctx)
        steps = [{"id": s.id, "type": getattr(s.type, "value", s.type), "description": s.description}
                 for s in definition.steps]
        connection = ctx.metadata.get(GROUNDING_KEY)
        if connection:
            from app.expressions import SIGNATURES
            from app.systems import catalog

            return GROUNDED_SYSTEM_PROMPT.format(signatures=SIGNATURES), SCENARIO_USER_PROMPT.format(
                goal=goal_text(ctx.workflow_spec),
                steps=json.dumps(steps, indent=2),
                input_schema=fit_json(definition.input_schema, 12000),
                example=fit_json(_example(definition), 6000),
                contract=wiring_block(ctx.workflow_spec)
                         + _coverage_block(definition)
                         + f"\n\nTABLES of {connection} (the rows scenarios start from):\n"
                         + catalog.describe_for_prompt(connection, budget_chars=12000) + "\n"
                         + _approved_block(self._approved(ctx), True),
                count=max(1, settings.WORKFLOW_DRY_RUN_SCENARIOS),
            )
        return SCENARIO_SYSTEM_PROMPT, SCENARIO_USER_PROMPT.format(
            goal=goal_text(ctx.workflow_spec),
            steps=json.dumps(steps, indent=2),
            input_schema=fit_json(definition.input_schema, 12000),
            example=fit_json(_example(definition), 6000),
            contract=wiring_block(ctx.workflow_spec)
                     + _coverage_block(definition)
                     + scenario_data.block(ctx.metadata.get(SCENARIO_DB_KEY))
                     + _approved_block(self._approved(ctx), bool(
                         (ctx.metadata.get(SCENARIO_DB_KEY) or {}).get("queries"))),
            count=max(1, settings.WORKFLOW_DRY_RUN_SCENARIOS),
        )

    def apply(self, ctx: PipelineContext, data: dict) -> None:
        from app.config import settings

        if ctx.metadata.get(GROUNDING_KEY):
            scenarios = [self._grounded(raw, ctx.metadata[GROUNDING_KEY], i)
                         for i, raw in enumerate(data.get("scenarios") or []) if isinstance(raw, dict)]
            ctx.metadata[SCENARIOS_KEY] = scenarios[:max(1, settings.WORKFLOW_DRY_RUN_SCENARIOS)]
            _keep_scenarios(_definition(ctx), [s for s in ctx.metadata[SCENARIOS_KEY] if not s.get("format_error")])
            ctx.set_layer_summary(self.name, f"{len(ctx.metadata[SCENARIOS_KEY])} scenario(s) on real rows of "
                                  f"{ctx.metadata[GROUNDING_KEY]}: "
                                  + ", ".join(s["name"] for s in ctx.metadata[SCENARIOS_KEY]))
            ctx.emit("test_scenarios", json.dumps(ctx.metadata[SCENARIOS_KEY], default=str))
            return
        scenarios = []
        for raw in data.get("scenarios") or []:
            if not isinstance(raw, dict) or not isinstance(raw.get("input"), dict):
                continue
            expect = [e for e in raw.get("expect") or [] if isinstance(e, dict) and e.get("path")]
            scenarios.append({"name": str(raw.get("name") or f"Scenario {len(scenarios) + 1}")[:80],
                              "description": str(raw.get("description") or "")[:300],
                              "input": raw["input"], "expect": expect[:8]})
        ctx.metadata[SCENARIOS_KEY] = scenarios[:max(1, settings.WORKFLOW_DRY_RUN_SCENARIOS)]
        _keep_scenarios(_definition(ctx), ctx.metadata[SCENARIOS_KEY])
        ctx.set_layer_summary(self.name, f"{len(ctx.metadata[SCENARIOS_KEY])} scenario(s): "
                              + ", ".join(s["name"] for s in ctx.metadata[SCENARIOS_KEY]))
        ctx.emit("test_scenarios", json.dumps(ctx.metadata[SCENARIOS_KEY], default=str))

    def postconditions(self, ctx: PipelineContext) -> list[str]:
        from app.workflow_inputs import run_input

        definition = _definition(ctx)
        step_ids = {s.id for s in definition.steps}
        problems = []
        scenarios = ctx.metadata.get(SCENARIOS_KEY) or []
        if not scenarios:
            problems.append("no usable scenario: each needs a name and an input object")
        for sc in scenarios:
            if sc.get("format_error"):
                problems.append(f"scenario '{sc['name']}': {sc['format_error']}")
                continue
            # A grounded scenario's input exists once its rows are bound (apostconditions).
            for p in ([] if sc.get("grounded") else run_input.check(definition, sc["input"])[:4]):
                problems.append(f"scenario '{sc['name']}': input — {p}")
            for e in sc["expect"]:
                head = str(e["path"]).split(".")[0]
                if not (head.startswith("step_") and head.endswith("_output") and head[5:-7] in step_ids):
                    problems.append(f"scenario '{sc['name']}': path '{e['path']}' must start with "
                                    "step_<an existing step id>_output")
        return problems

    async def apostconditions(self, ctx: PipelineContext) -> list[str]:
        """The checks above, then: every key a single-row database read looks up
        exists (each read is tried with the scenario's values, rolled back)."""
        from app.db_connections import scenario_data

        problems = self.postconditions(ctx)
        grounded = [sc for sc in ctx.metadata.get(SCENARIOS_KEY) or []
                    if sc.get("grounded") and not sc.get("format_error")]
        if grounded:
            problems += await asyncio.to_thread(self._grounding_problems, ctx, grounded)
        rest = [sc for sc in ctx.metadata.get(SCENARIOS_KEY) or [] if not sc.get("grounded")]
        db = ctx.metadata.get(SCENARIO_DB_KEY)
        if db and db.get("queries") and rest:
            try:
                problems += await asyncio.to_thread(scenario_data.scenario_problems, rest, db)
            except Exception as e:  # noqa: BLE001 — never block scenarios on the probe
                logger.warning("Scenario database check skipped: %s", e)
        return problems

    @staticmethod
    def _grounded(raw: dict, connection: str, index: int) -> dict:
        """A designed scenario on real rows, checked for form (``scenarios.normalise``)."""
        from app.verification import scenarios as stored

        name = str(raw.get("name") or f"Scenario {index + 1}")[:80]
        expect = [e for e in raw.get("expect") or [] if isinstance(e, dict) and e.get("path")][:12]
        sc = {"name": name, "description": str(raw.get("description") or "")[:300], "grounded": True,
              "connection": connection, "source": "model", "input": {}, "expect": expect}
        try:
            norm = stored.normalise({"id": f"s{index + 1}", "preconditions": raw.get("preconditions") or [],
                                     "run_input": raw.get("run_input"), "setup": raw.get("setup") or [],
                                     "expect": {"effects": raw.get("effects") or [],
                                                "no_effects": raw.get("no_effects") or []}})
        except stored.ScenarioError as e:
            sc["format_error"] = str(e)
            return sc
        sc.update(preconditions=norm["preconditions"], run_input=norm["run_input"], setup=norm["setup"],
                  effects=norm["expect"]["effects"], no_effects=norm["expect"]["no_effects"])
        if not norm["preconditions"]:
            sc["format_error"] = "no preconditions: a scenario starts from real rows the conditions find"
        return sc

    def _grounding_problems(self, ctx: PipelineContext, scenarios: list[dict]) -> list[str]:
        """Each grounded scenario bound on the live system (read-only): its rows exist,
        its run input fits the run form and the database's values, its expectations
        resolve. The bound input becomes the scenario's preview input."""
        from app.layers.workflow.scenario_blueprint_layer import domain_problems
        from app.verification import scenarios as stored
        from app.workflow_inputs import run_input

        definition = _definition(ctx)
        problems: list[str] = []
        for sc in scenarios:
            label = f"scenario '{sc['name']}'"
            masked: set = set()
            try:
                bindings, value = ground(sc, ctx.metadata.get(GROUNDING_KEY), None, masked)
                resolved_expectations(sc, bindings)
            except stored.BindError as e:
                problems.append(f"{label}: {e} — loosen the conditions or pick values the TABLES hold")
                continue
            except stored.ScenarioError as e:
                problems.append(f"{label}: {e}")
                continue
            except Exception as e:  # noqa: BLE001 — the database could not be read
                logger.warning("Scenario '%s' not bound: %s", sc["name"], e)
                continue
            sc["input"] = value
            # Read live, personal data comes back masked: such a value must not become
            # the run form's example (_align_example). The copy the scenario runs on is
            # masked the same way, so its runs are unaffected.
            sc["masked_inputs"] = {name: [list(p) for p in masked_paths(v, masked)]
                                   for name, v in value.items() if masked_paths(v, masked)}
            problems += [f"{label}: input — {p}" for p in run_input.check(definition, value)[:4]]
            for name, v in value.items():
                problems += [f"{label}: input — {p}" for p in domain_problems(ctx, name, v)]
        return problems

    def fallback(self, ctx: PipelineContext) -> None:
        definition = _definition(ctx)
        ctx.metadata[SCENARIOS_KEY] = [{"name": "Designed example", "description": "The run form's example.",
                                        "input": _example(definition), "expect": []}]


def _approved_block(approved: list[dict], database: bool) -> str:
    """The example runs approved with the plan, for the scenario designer."""
    if not approved:
        return ""
    how = ("Keep each one's case and outcome, but replace identifiers and values with ones "
           "the DATABASE holds, and expectations with what follows from those rows."
           if database else
           "Use them as your first scenarios, input and expectations as given (adapt an input "
           "only where the RUN INPUT SCHEMA requires it); design the rest around them.")
    return ("\n\nAPPROVED EXAMPLE RUNS (the user approved these with the plan — the workflow "
            "was built against them):\n" + fit_json(approved, 12000) + "\n" + how + "\n")


async def _align_example(ctx: PipelineContext, layer_name: str) -> None:
    """On a workflow that reads a database, the run form's example becomes the
    first scenario's input — values that exist there — once the scenarios passed
    their checks. A field keeps its example when the scenario's value would be
    refused for it."""
    from app.services.workflow_engine.engine import save_workflow
    from app.workflow_inputs.designer import example_problem

    db = ctx.metadata.get(SCENARIO_DB_KEY) or {}
    scenarios = ctx.metadata.get(SCENARIOS_KEY) or []
    definition = _definition(ctx)
    if not db.get("queries") or not scenarios or definition is None \
            or (ctx.metadata.get("unresolved_postconditions") or {}).get(layer_name):
        return
    typical = scenarios[0].get("input") or {}
    masked = scenarios[0].get("masked_inputs") or {}
    changed = []
    for field in definition.input_schema or []:
        name = field.get("name") if isinstance(field, dict) else None
        if not name or name not in typical or field.get("example") == typical[name]:
            continue
        value = typical[name]
        if masked.get(name):
            # Values read from personal-data columns were masked: those keep the
            # example's own value, or the field keeps its example when it has none there.
            ok, value = unmasked_example(value, field.get("example"), [tuple(p) for p in masked[name]])
            if not ok or field.get("example") == value:
                continue
        if example_problem(field, value) is None:
            field["example"] = json.loads(json.dumps(value, default=str))
            changed.append(name)
    if not changed:
        return
    try:
        await asyncio.to_thread(save_workflow, definition)
        logger.info("Run-form example of '%s' now uses database values (%s)",
                    definition.name, ", ".join(changed))
    except Exception as e:  # noqa: BLE001 — the scenarios still run
        logger.warning("Run-form example not updated: %s", e)


# ── Running a scenario ─────────────────────────────────────────────────────


def _compare(actual: Any, expectation: dict) -> Optional[str]:

    path = expectation["path"]
    if actual is _missing() or actual is None:
        return None if expectation.get("exists") is False else f"{path} is missing"
    if "equals" in expectation:
        want = expectation["equals"]
        same = (str(actual).strip().lower() == str(want).strip().lower()
                if isinstance(want, str) or isinstance(actual, str) else actual == want)
        if not same:
            return f"{path} is {json.dumps(actual, default=str)[:120]}, expected {json.dumps(want)}"
    if "in" in expectation and isinstance(expectation["in"], list):
        options = [str(o).lower() for o in expectation["in"]]
        if str(actual).lower() not in options:
            return f"{path} is {json.dumps(actual, default=str)[:120]}, expected one of {expectation['in']}"
    for bound, cmp in (("min", lambda a, b: a >= b), ("max", lambda a, b: a <= b)):
        if bound in expectation:
            try:
                if not cmp(float(actual), float(expectation[bound])):
                    return f"{path} is {actual}, expected {bound} {expectation[bound]}"
            except (TypeError, ValueError):
                return f"{path} is {actual!r}, not a number"
    return None


def _missing():
    from app.services.workflow_engine.step_runners import _MISSING

    return _MISSING


def _live_connectors(ctx: PipelineContext) -> dict[str, list]:
    """Agents with Mistral connectors attached: those run on Mistral and a dry run cannot stub them."""
    out = {}
    for agent in getattr(ctx.workflow_spec, "provisioned_agents", None) or []:
        if isinstance(agent, dict) and agent.get("agent_id") and agent.get("connectors"):
            out[agent["agent_id"]] = list(agent["connectors"])
    return out


def expectation_step(path: str) -> str:
    """The step id an expectation path reads: ``step_<id>_output.…`` → ``<id>``."""
    head = str(path or "").split(".")[0]
    return head[5:-7] if head.startswith("step_") and head.endswith("_output") else ""


def _words(name: str) -> set[str]:
    import re

    return {t for t in re.split(r"[^a-z0-9]+", str(name).lower()) if t}


def check_expectation_paths(definition: dict, catalog: dict, scenarios: list[dict]) -> list[dict]:
    """Make every expectation name a field its step really returns. Returns one note per change.

    ``catalog``: activity name → ``{"input", "output", "version"}`` (argument_shapes).
    A path is judged only where the step's output is declared (an activity's
    output schema, an agent's typed output). A field the schema says does not
    exist is corrected when exactly one field at that level is the same name
    with more or fewer words (``outcome`` → ``outcome_code``), else the
    expectation is dropped: it could never be met, and a repair once added a
    step just to produce the name a test had invented.
    """
    from app.services.workflow_engine.argument_shapes import MISSING, _Context

    shapes = _Context(definition, catalog or {})
    notes: list[dict] = []
    for scenario in scenarios:
        kept = []
        for expectation in scenario.get("expect") or []:
            path = str(expectation.get("path") or "")
            parts = [x for x in path.split(".") if x]
            if len(parts) < 2 or shapes.reference(path) is not MISSING:
                kept.append(expectation)
                continue
            # Walk to the first part the schema does not have.
            fixed = None
            for depth in range(2, len(parts) + 1):
                if shapes.reference(".".join(parts[:depth])) is not MISSING:
                    continue
                parent = shapes.reference(".".join(parts[:depth - 1]))
                siblings = list((parent or {}).get("properties") or {}) if isinstance(parent, dict) else []
                want = _words(parts[depth - 1])
                close = [f for f in siblings if want and (want <= _words(f) or _words(f) <= want)]
                if len(close) == 1:
                    trial = ".".join([*parts[:depth - 1], close[0], *parts[depth:]])
                    if shapes.reference(trial) is not MISSING:
                        fixed = trial
                break
            if fixed:
                notes.append({"scenario": scenario.get("name"), "path": path, "now": fixed,
                              "note": f"'{path}' does not exist — the step returns '{fixed}'; corrected"})
                expectation["path"] = fixed
                kept.append(expectation)
            else:
                notes.append({"scenario": scenario.get("name"), "path": path, "now": None,
                              "note": f"'{path}' is not a field that step returns — expectation dropped"})
        scenario["expect"] = kept
    return notes


async def _live_catalog() -> dict:
    from app.services.workflow_engine.rule_validation import _activity_catalog

    try:
        return await _activity_catalog()
    except Exception as e:  # noqa: BLE001 — unknown shapes are simply not judged
        logger.debug("Activity catalog unavailable for the expectation check: %s", e)
        return {}


async def run_scenario(ctx: PipelineContext, workflow_name: str, scenario: dict) -> dict:
    """Run one scenario as a dry run and say whether it passed, and why not."""
    from app.services.workflow_engine import dry_run, engine, failures
    from app.services.workflow_engine.step_runners import _lookup, blocked_categories
    from app.services.workflow_engine.structured_output import problems as schema_problems

    _MISSING = _missing()

    definition = await asyncio.to_thread(engine.get_workflow, workflow_name)
    steps = {s.id: s for s in (definition.steps if definition else [])}
    execution_id = f"dryrun-{uuid.uuid4().hex[:12]}"
    outcome: dict = {"name": scenario["name"], "execution_id": execution_id, "passed": False,
                     "problems": [], "failed_steps": [], "warnings": []}
    connected = _live_connectors(ctx)
    from app.verification import run as verification
    from app.verification.context import enabled as verifying

    try:
        # VERIFY_ON_COPIES: the run reads and writes fresh copies of its
        # databases instead of stubbing them (design §11.3).
        async with verification.build_environment(workflow_name, definition,
                                                  scenario_name=scenario.get("name") or "") as check:
            if check is not None:
                outcome["environment"] = {"copies": bool(check.copy_set), "modes": dict(check.modes)}
            expect = scenario.get("expect") or []
            if scenario.get("grounded"):
                # Its rows, bound on this run's copy (or read from the system).
                from app.verification import scenarios as stored

                try:
                    bindings, value = await asyncio.to_thread(
                        ground, scenario, scenario.get("connection"), check.copy_set if check else None)
                    expect = resolved_expectations(scenario, bindings)
                except (stored.BindError, stored.ScenarioError) as e:
                    # The test data's fault, never the workflow's: not repaired.
                    text = f"the scenario's rows could not be bound: {e}"
                    outcome.update(problems=[text], transient_problems=[text], inconclusive=True,
                                   data_problem=True)
                    return outcome
                scenario["input"] = value
                outcome["bindings"] = {k: (v if not isinstance(v, list) else f"{len(v)} rows")
                                       for k, v in bindings.items()}
            with (verifying(check) if check is not None else dry_run.enabled()):
                # A dry run (both branches are one) runs the working definition, never a pinned version.
                run = await engine.execute_workflow(workflow_name, dict(scenario["input"]),
                                                    execution_id=execution_id, wait_for_result=True)
    except Exception as e:  # noqa: BLE001 — a crash is a failed scenario, not a failed plan
        text = f"the run crashed: {e}"
        outcome["problems"].append(text)
        if failures.is_transient(e):
            outcome["transient_problems"] = [text]
            outcome["inconclusive"] = True
        return outcome

    if isinstance(run.result, dict) and run.result.get("unbound_steps"):
        outcome["unbound_steps"] = list(run.result["unbound_steps"])
    for result in run.step_results:
        step = steps.get(result.step_id)
        agent_id = (step.config or {}).get("agent_id") if step else None
        if agent_id in connected:
            outcome["warnings"].append(
                f"step '{result.step_id}' ran with connector(s) {', '.join(map(str, connected[agent_id]))}, "
                "which run on Mistral and are not stubbed in a dry run")
        if result.status == "failed":
            outcome["failed_steps"].append(result.step_id)
            step_type = str(getattr(getattr(step, "type", ""), "value", getattr(step, "type", "")) or "")
            if failures.is_transient(result.error, step_type):
                # The service did not answer. Nothing in the workflow caused it,
                # so it is never handed to a repair (see run_verification).
                text = (f"step '{result.step_id}' could not be completed — "
                        f"{failures.describe(result.error)} ({(result.error or '')[:160]})")
                outcome["problems"].append(text)
                outcome.setdefault("transient_problems", []).append(text)
                outcome.setdefault("transient_steps", []).append(result.step_id)
                continue
            outcome["problems"].append(f"step '{result.step_id}' failed: {(result.error or '')[:400]}")
            blocked = blocked_categories(result.error or "")
            if blocked is not None and agent_id:
                outcome.setdefault("guardrail_blocks", []).append(
                    {"step_id": result.step_id, "agent_id": agent_id, "categories": blocked})
            continue
        schema = (step.config or {}).get("output_schema") if step else None
        if isinstance(schema, dict) and isinstance(result.output, (dict, list)):
            for p in schema_problems(result.output, schema, limit=3):
                outcome["problems"].append(f"step '{result.step_id}' output does not match its record: {p}")
                outcome.setdefault("off_record_steps", []).append(result.step_id)
    status = str(getattr(run.status, "value", run.status)).upper()
    if status != "COMPLETED" and not outcome["failed_steps"]:
        reason = (run.result or {}).get("error") if isinstance(run.result, dict) else None
        outcome["problems"].append(f"the run ended {status.lower()}" + (f": {reason}" if reason else ""))
    # Until here every problem is the run's own (a failed step, an output that
    # breaks its record). An unmet expectation may be the expectation's fault.
    outcome["hard_problems"] = len(outcome["problems"]) - len(outcome.get("transient_problems") or [])
    outcome["inconclusive"] = bool(outcome.get("transient_problems"))
    outcome["expectation_misses"] = []
    outcome["advisory"] = []
    scenario["_resolved_expect"] = expect
    completed = {r.step_id for r in run.step_results if r.status == "completed"}
    stopped_early = bool(outcome["failed_steps"]) or status != "COMPLETED"
    for index, expectation in enumerate(expect):
        # A run that stopped at a failed step never reached the later ones. Their
        # expectations are not separate failures — the failed step is the failure.
        if stopped_early and expectation_step(expectation["path"]) not in completed:
            outcome["unreached"] = outcome.get("unreached", 0) + 1
            continue
        actual = _lookup(str(expectation["path"]), run.variables or {})
        miss = _compare(actual, expectation)
        if miss:
            text = (f"expected outcome not met — {miss}"
                    + (f" ({expectation['why']})" if expectation.get("why") else ""))
            if not expectation.get("trusted", True):
                # A model's own guess on a grounded scenario: reported, never failing.
                outcome["advisory"].append(text)
                outcome["warnings"].append(f"model-written expectation not met (advisory): {miss}")
                continue
            outcome["problems"].append(text)
            outcome["expectation_misses"].append({
                "index": index, "path": expectation["path"], "text": text,
                "actual": None if actual is _MISSING else actual,
                **({"trusted": True} if scenario.get("grounded") else {})})
    outcome["passed"] = not outcome["problems"]
    outcome["steps_run"] = len(run.step_results)
    outcome["steps_completed"] = len(completed)
    if not outcome["passed"]:
        outcome["step_inputs"] = _activity_inputs(
            steps, run.variables or {},
            set(outcome["failed_steps"]) | set(outcome.get("off_record_steps") or [])
            | {expectation_step(m["path"]) for m in outcome["expectation_misses"]})
    return outcome


def _activity_inputs(steps: dict, variables: dict, suspects: set[str]) -> dict:
    """The arguments each suspect activity step was called with in the run —
    the input a rebuild of it must handle."""
    from app.services.workflow_engine.step_runners import _resolve_arguments

    out = {}
    for sid in suspects:
        step = steps.get(sid)
        if step is None or str(getattr(step.type, "value", step.type)) != "tool":
            continue
        try:
            arguments, missing = _resolve_arguments((step.config or {}).get("arguments") or {},
                                                    variables, {})
        except Exception:  # noqa: BLE001 — no input, no targeted rebuild
            continue
        if not missing:
            out[sid] = arguments
    return out


# ── Is it the workflow or the expectation that is wrong? ───────────────────

EXPECTATION_REVIEW_SYSTEM = """A workflow was run on a test scenario and produced a value that differs from
what the scenario expected. Decide which is right. Work only from the GOAL and
its rules and the scenario INPUT: recompute each value step by step, exactly as
the rules state (no rounding the rules do not ask for), then compare.

For each mismatch answer:
- "workflow"     the workflow's value is what the rules give; the expectation was wrong
- "expectation"  the expectation is what the rules give; the workflow is wrong
- "unclear"      the rules do not determine it

{"verdicts": [{"index": 0, "correct": "workflow|expectation|unclear",
               "computed": "<the value the rules give>", "why": "one line"}],
 "reasoning": "string"}
"""


async def review_expectations(ctx: PipelineContext, parent: str, round_no: int,
                              scenarios: list[dict], outcomes: list[dict]) -> int:
    """Correct expectations the workflow rightly did not meet. Returns how many were corrected.

    Only scenarios whose run was clean — every step completed, every typed
    output fits — and that failed on expectations alone are reviewed: a
    scenario's own note once read "example expects £98.00 for simplicity"
    against a computed £98.06, and a correct workflow was sent for repair.
    The decision is made on the reasoning tier and shown as its own step; a
    corrected expectation is rewritten to the value the workflow produced.
    """
    from app.config import settings
    from app.core.decision import decide, parse_json

    todo = [(i, o) for i, o in enumerate(outcomes)
            if not o["passed"] and not o.get("hard_problems")
            and any(not m.get("trusted") for m in o.get("expectation_misses") or [])]
    if not todo:
        return 0
    sub = f"r{round_no}:expectations"
    label = "Check the expectations that were not met"
    emit_sublayer(ctx, parent, sub, "active", label=label,
                  summary=f"{sum(len(o['expectation_misses']) for _, o in todo)} unmet expectation(s) "
                          "in runs that otherwise completed — is the workflow or the expectation wrong?")
    corrected = 0
    for i, outcome in todo:
        scenario = scenarios[i]
        # A value read from the scenario's rows is not the model's to correct.
        misses = [m for m in outcome["expectation_misses"] if not m.get("trusted")]
        try:
            data = parse_json(await decide(
                ctx.client, model=settings.MISTRAL_ORCHESTRATOR_MODEL,
                system=EXPECTATION_REVIEW_SYSTEM,
                user=fit_json({
                    "GOAL": goal_text(ctx.workflow_spec),
                    "SCENARIO": {"name": scenario["name"], "description": scenario.get("description", "")},
                    "INPUT": scenario["input"],
                    "MISMATCHES": [{"index": n, "path": m["path"],
                                    "expected": {k: v for k, v in scenario["expect"][m["index"]].items()
                                                 if k != "path"},
                                    "workflow_value": m["actual"]} for n, m in enumerate(misses)],
                }, 24_000),
                phase="expectation review", timeout_ms=LONG_TIMEOUT_MS, temperature=0.0), None)
        except Exception as e:  # noqa: BLE001 — unreviewed expectations stay failures
            logger.warning("Expectation review failed for '%s': %s", scenario["name"], e)
            continue
        verdicts = {v.get("index"): v for v in (data or {}).get("verdicts") or [] if isinstance(v, dict)}
        notes = outcome.setdefault("corrected_expectations", [])
        for n, miss in enumerate(misses):
            verdict = verdicts.get(n) or {}
            if verdict.get("correct") != "workflow" or miss["actual"] is None:
                continue
            expectation = scenario["expect"][miss["index"]]
            was = {k: v for k, v in expectation.items() if k not in ("path", "why")}
            for key in ("equals", "in", "min", "max", "exists"):
                expectation.pop(key, None)
            expectation["equals"] = miss["actual"]
            expectation["why"] = (str(verdict.get("why") or expectation.get("why") or "")[:240]
                                  + " (expectation corrected after review)").strip()
            outcome["problems"].remove(miss["text"])
            notes.append({"path": miss["path"], "was": was, "now": miss["actual"],
                          "why": str(verdict.get("why") or "")[:240]})
            corrected += 1
        outcome["expectation_misses"] = [m for m in outcome["expectation_misses"]
                                         if m["text"] in outcome["problems"]]
        outcome["passed"] = not outcome["problems"]
    emit_sublayer(ctx, parent, sub, "completed", label=label,
                  summary=(f"{corrected} expectation(s) were wrong and were corrected; the workflow's "
                           "values are what the rules give." if corrected
                           else "The expectations stand — the workflow needs fixing."))
    return corrected


# ── An agent blocked by its own guardrail ──────────────────────────────────

#: Categories that describe what an agent's input *is* (records about people,
#: money, health, law) rather than harm. Only these are ever relaxed; a block on
#: jailbreaking or a harm category is a finding, never repaired away.
RELAXABLE_CATEGORIES = frozenset({"pii", "financial", "health", "law"})


async def relax_blocking_guardrails(ctx: PipelineContext, parent: str, round_no: int,
                                    failed: list[dict]) -> list[dict]:
    """Exempt the data categories that blocked agents this plan created. Returns what changed.

    A workflow edit cannot fix this: the agent's moderation guardrail refuses
    the step's own input (an output-safety agent was blocked on `pii` by the
    customer reply it had to check). Only agents created by this plan are
    touched — their guardrail was this plan's decision — and the update goes
    through the platform's agent rules, so an admin rule that requires the
    category still wins.
    """
    from app.layers.workflow import plan_control
    from app.services import agent_service

    mine = {str(i.get("id")) for i in plan_control.created(ctx) if i.get("kind") == "agent"}
    wanted: dict[str, set[str]] = {}
    for outcome in failed:
        for block in outcome.get("guardrail_blocks") or []:
            cats = set(block.get("categories") or []) & RELAXABLE_CATEGORIES
            if cats and str(block.get("agent_id")) in mine:
                wanted.setdefault(str(block["agent_id"]), set()).update(cats)
    changed = []
    for agent_id, cats in wanted.items():
        sub = f"guardrail{round_no}:{agent_id[-8:]}"
        label = f"Repair {round_no}: the agent's guardrail"
        emit_sublayer(ctx, parent, sub, "active", label=label,
                      summary=f"Its own guardrail blocked the step on {', '.join(sorted(cats))} — "
                              "that is the data it is handed, so the category is exempted")
        try:
            agent = await agent_service.get_agent(ctx.client, agent_id)
            guardrails = [dict(g) for g in agent.get("guardrails") or [] if isinstance(g, dict)]
            touched = False
            for entry in guardrails:
                for key in ("moderation_llm_v2", "moderation_llm_v1"):
                    config = entry.get(key)
                    if not isinstance(config, dict):
                        continue
                    thresholds = dict(config.get("custom_category_thresholds") or {})
                    thresholds = {k: v for k, v in thresholds.items() if v is not None}
                    for cat in cats:
                        thresholds[cat] = 1.0
                    entry[key] = {**config, "custom_category_thresholds": thresholds}
                    touched = True
            if not touched:
                raise ValueError("the agent has no moderation guardrail to change")
            await agent_service.update_agent(ctx.client, agent_id, {"guardrails": guardrails})
        except Exception as e:  # noqa: BLE001 — reported; the failure then stands for review
            emit_sublayer(ctx, parent, sub, "failed", label=label,
                          error=f"The guardrail could not be changed: {e}")
            continue
        summary = (f"Exempted {', '.join(sorted(cats))} on agent "
                   f"{agent.get('name') or agent_id} (its own input data)")
        emit_sublayer(ctx, parent, sub, "completed", label=label, summary=summary)
        changed.append({"agent_id": agent_id, "categories": sorted(cats), "summary": summary})
    return changed


# ── Repairing from failed scenarios ────────────────────────────────────────


class _SubSink:
    """Receives a nested revision run's events and shows them as sublayers of ``parent``."""

    def __init__(self, ctx: PipelineContext, parent: str, prefix: str, label: str):
        from app.layers import revision_pipeline

        self.ctx, self.parent, self.prefix, self.label = ctx, parent, prefix, label
        self.labels = {m["name"]: m["label"] for m in revision_pipeline.flat_manifest()}

    def put_nowait(self, sse) -> None:
        data = sse.data
        if isinstance(data, str) and sse.event not in ("status",):
            try:
                data = json.loads(data)
            except ValueError:
                pass
        if sse.event == "layer" and isinstance(data, dict) and data.get("state") in (
                "active", "completed", "failed", "skipped"):
            name = data.get("name")
            emit_sublayer(self.ctx, self.parent, f"{self.prefix}:{name}", data["state"],
                          label=f"{self.label}: {self.labels.get(name, name)}",
                          summary=str(data.get("summary") or ""), ms=data.get("ms"),
                          error=str(data.get("error") or ""))
        elif sse.event == "fix_plan" and isinstance(data, dict):
            items = data.get("items") or []
            running = any(i.get("status") in ("pending", "in_progress") for i in items)
            emit_sublayer(self.ctx, self.parent, f"{self.prefix}:plan", "active" if running else "completed",
                          label=f"{self.label}: the fix plan",
                          summary="; ".join(f"{i.get('title')} — {i.get('status')}"
                                            + (f" (v{i['version']})" if i.get("version") else "")
                                            for i in items if i.get("kind") != "check"))
        elif sse.event == "status" and isinstance(data, str):
            self.ctx.emit("status", data)


def design_problems(outcome: dict) -> list[str]:
    """The problems of a scenario that a change to the workflow could fix."""
    transient = set(outcome.get("transient_problems") or [])
    return [p for p in outcome.get("problems") or [] if p not in transient]


# ── Each failure to its own fix ─────────────────────────────────────────────

#: Failure kinds, each with one remedy (RUN_READY_GATE):
#: activity — rebuild that activity with the input it failed on;
#: wiring   — an argument, template, condition or transform: the AI repair;
#: agent    — an agent's answer: the AI repair (its instructions, its output);
#: input    — the run input was refused: the AI repair (the run form);
#: other    — the AI repair.
_STEP_PROBLEM = re.compile(r"^step '([^']+)' (failed|output does not match its record)")
_WIRING = re.compile(r"unresolved|could not resolve|cannot resolve|not resolved|missing required "
                     r"argument|unexpected (keyword )?argument|argument|parameter|has not run|"
                     r"template|must be a (dictionary|dict|list|string|number)", re.I)


def classify(problem: str, step_types: dict[str, str], outcome: dict) -> tuple[str, Optional[str]]:
    """``(kind, step id)`` of one design problem of a failed scenario."""
    match = _STEP_PROBLEM.match(problem)
    step = match.group(1) if match else None
    if match is None and problem.startswith("expected outcome not met"):
        miss = next((m for m in outcome.get("expectation_misses") or [] if m.get("text") == problem), None)
        step = expectation_step(miss["path"]) if miss else None
    if step is None:
        return ("input" if problem.startswith("the run crashed") and "input" in problem.lower()
                else "other"), None
    kind = step_types.get(step, "")
    if kind == "tool":
        if match is not None and match.group(2) == "failed" and _WIRING.search(problem):
            return "wiring", step
        return "activity", step
    if kind == "agent":
        return "agent", step
    if kind in ("condition", "transform", "connector"):
        return "wiring", step
    return "other", step


def _expected_output(scenario: dict, step: str) -> Optional[dict]:
    """What the scenario fixes in ``step``'s output, as a partial output: ``{record: {field: v}}``."""
    out: dict = {}
    for e in scenario.get("_resolved_expect") or scenario.get("expect") or []:
        path = str(e.get("path") or "")
        if expectation_step(path) != step or "equals" not in e or not e.get("trusted", True):
            continue
        parts = path.split(".")[1:]
        if not parts:
            continue
        node = out
        for key in parts[:-1]:
            node = node.setdefault(key, {})
            if not isinstance(node, dict):
                break
        else:
            node[parts[-1]] = e["equals"]
    return out or None


async def rebuild_failed_activities(ctx: PipelineContext, parent: str, round_no: int,
                                    failed: list[dict], scenarios: list[dict]) -> tuple[list[dict], list[dict]]:
    """Rebuild each activity a failed scenario blames, with the input it failed on.

    Returns ``(rebuilt, rest)``: the rebuilds that took, and the failed outcomes
    with the problems those rebuilds answer taken out — for the AI repair.
    Only activities this plan built are rebuilt; a shared, reused one stays
    with the AI repair, which may change the workflow around it.
    """
    from app.layers.workflow.chain_check_layer import adopt_rebuild
    from app.layers.workflow.tool_gap_layer import ACTIVITY_BUILT_KEY, ACTIVITY_TOOL_IDS_KEY
    from app.services.code_rebuild import rebuild_from_failure

    definition = _definition(ctx)
    step_types = {s.id: str(getattr(s.type, "value", s.type)) for s in definition.steps}
    tool_names = {s.id: (s.config or {}).get("tool_name") for s in definition.steps}
    bindings = ctx.metadata.get("activity_bindings") or {}
    ours = set(ctx.metadata.get(ACTIVITY_BUILT_KEY) or [])
    tool_ids = ctx.metadata.get(ACTIVITY_TOOL_IDS_KEY) or {}
    by_name = {sc["name"]: sc for sc in scenarios}

    def cap_of(step: str) -> Optional[str]:
        if step in bindings and bindings[step] == tool_names.get(step):
            return step
        return next((c for c, n in bindings.items() if n == tool_names.get(step)), None)

    # step → the first failure of it with an input to rebuild against.
    todo: dict[str, dict] = {}
    for o in failed:
        for problem in design_problems(o):
            kind, step = classify(problem, step_types, o)
            cap = cap_of(step) if kind == "activity" and step else None
            if cap is None or cap not in ours or not tool_ids.get(cap):
                continue
            entry = todo.setdefault(step, {"cap": cap, "problems": [], "input": None, "expected": None})
            entry["problems"].append(f"run '{o['name']}': {problem}")
            if entry["input"] is None and (o.get("step_inputs") or {}).get(step) is not None:
                entry["input"] = o["step_inputs"][step]
                entry["expected"] = _expected_output(by_name.get(o["name"]) or {}, step)
    todo = {s: e for s, e in todo.items() if e["input"] is not None}
    if not todo:
        return [], failed

    rebuilt, answered = [], set()
    for step, entry in todo.items():
        prefix, label = f"rebuild{round_no}:{step}", f"Rebuild the activity of '{step}'"
        emit_sublayer(ctx, parent, prefix, "active", label=label,
                      summary="; ".join(entry["problems"])[:300])
        try:
            result = await rebuild_from_failure(
                int(tool_ids[entry["cap"]]), error=entry["problems"][0][:600],
                comment=("The workflow's dry run failed at this activity:\n- "
                         + "\n- ".join(entry["problems"][:4])
                         + "\nFix the logic for this input; keep the same input and output schema."),
                failing_input=entry["input"], expected_output=entry["expected"], update_workflows=True)
        except Exception as e:  # noqa: BLE001 — left to the AI repair
            emit_sublayer(ctx, parent, prefix, "failed", label=label, error=str(e)[:300])
            continue
        if result.get("status") != "approved":
            emit_sublayer(ctx, parent, prefix, "failed", label=label,
                          error=str(result.get("message") or "the rebuild failed")[:300])
            continue
        adopt_rebuild(ctx, entry["cap"], result)
        rebuilt.append({"step": step, "activity": result.get("tool_name"), "version": result.get("version")})
        answered |= {p.split(": ", 1)[1] for p in entry["problems"]}
        emit_sublayer(ctx, parent, prefix, "completed", label=label,
                      summary=f"Rebuilt as {result.get('tool_name')} v{result.get('version')}")
    rest = []
    for o in failed:
        left = [p for p in design_problems(o) if p not in answered]
        if left:
            rest.append({**o, "problems": left + list(o.get("transient_problems") or [])})
    return rebuilt, rest


def _instruction(failed: list[dict], routed: bool = False) -> str:
    lines = []
    for o in failed:
        lines.append(f"Scenario '{o['name']}':")
        for p in design_problems(o)[:8]:
            if routed:
                kind, step = classify(p, o.get("_step_types") or {}, o)
                lines.append(f"  - [{kind}" + (f", step {step}" if step else "") + f"] {p}")
            else:
                lines.append(f"  - {p}")
    return ("The workflow was dry-run on its test scenarios before review and these failed. Find "
            "the cause of each — wiring, a condition or transform, a template, or an activity's "
            "code — and fix it so every scenario passes. Change only what causes these failures. "
            "Do not rename fields, add steps or change working activity code merely to make a "
            "value appear where a test looks for it: if a listed expectation is itself wrong, "
            "leave the workflow as it is and say so in the summary.\n"
            + "\n".join(lines))[:3900]


async def _record_versions(ctx: PipelineContext, revision: dict) -> None:
    """Activity versions a repair built belong to the plan: a rollback removes them too."""
    from app.layers.workflow import plan_control
    from app.services.tool_resolver import tool_resolver

    for item in revision.get("plan") or []:
        if item.get("kind") != "code" or not item.get("version") or not item.get("tool_name"):
            continue
        try:
            versions = await tool_resolver.get_tool_versions(item["tool_name"])
        except Exception:  # noqa: BLE001
            continue
        match = next((v for v in versions if v.get("version_no") == item["version"]), None)
        if match and match.get("id") is not None:
            plan_control.record_created(ctx, "activity", match["id"], item["tool_name"],
                                        version=item["version"])


async def repair(ctx: PipelineContext, workflow_name: str, parent: str, round_no: int,
                 failed: list[dict]) -> dict:
    """Plan and apply a fix for the failed scenarios. Returns what happened."""
    from app.services import workflow_revision_service as revisions
    from app.services.workflow_engine.engine import get_workflow

    prefix, label = f"repair{round_no}", f"Repair {round_no}"
    emit_sublayer(ctx, parent, prefix, "active", label=label,
                  summary=f"{len(failed)} scenario(s) failed — planning the fix")
    execution_id = next((o["execution_id"] for o in failed if o["failed_steps"]), failed[0]["execution_id"])
    revision: dict = {}
    for attempt in range(1, PROPOSE_ATTEMPTS + 1):
        try:
            revision = await revisions.propose(
                ctx.client, workflow_name, instruction=_instruction(failed, routed=any("_step_types" in o for o in failed)),
                origin="planner",
                execution_id=execution_id, event_queue=_SubSink(ctx, parent, prefix, label))
        except Exception as e:  # noqa: BLE001
            if attempt == PROPOSE_ATTEMPTS:
                emit_sublayer(ctx, parent, prefix, "failed", label=label, error=str(e))
                return {"applied": False, "error": str(e)}
            revision = {"status": "failed", "error": str(e)}
        # Proposed, or a question for the user: final. A failure (the model did
        # not answer, timed out) is tried once more before the repair gives up.
        if revision.get("status") in ("proposed", "needs_clarification") or attempt == PROPOSE_ATTEMPTS:
            break
        if (revision.get("problem") or {}).get("retry") is False:
            break           # asking again gets the same answer (a refused key, nothing to change)
        emit_sublayer(ctx, parent, prefix, "active", label=label,
                      summary=f"Planning the fix failed ({revision.get('error') or 'no answer'}) — trying again")
    if revision.get("status") != "proposed":
        emit_sublayer(ctx, parent, prefix, "failed", label=label,
                      error=revision.get("error") or revision.get("clarification") or "No fix could be made.")
        return {"applied": False, "revision_id": revision.get("id"), "error": revision.get("error")}
    confirm = ctx.metadata.get(CONFIRM_REPAIR_KEY)
    if confirm is not None:
        emit_sublayer(ctx, parent, prefix, "active", label=label,
                      summary="Fix planned — waiting for you to apply or skip it")
        if not await confirm(revision, failed):
            try:
                await revisions.discard(workflow_name, revision["id"])
            except Exception:  # noqa: BLE001 — an undiscarded proposal changes nothing
                pass
            emit_sublayer(ctx, parent, prefix, "skipped", label=label,
                          summary="You chose not to apply this fix; the workflow is unchanged.")
            return {"applied": False, "declined": True, "revision_id": revision["id"],
                    "summary": revision.get("summary")}
    try:
        await revisions.apply(workflow_name, revision["id"])
    except revisions.RevisionError as e:
        emit_sublayer(ctx, parent, prefix, "failed", label=label, error=f"The fix was not applied: {e}")
        return {"applied": False, "revision_id": revision["id"], "error": str(e)}
    await _record_versions(ctx, revision)
    ctx.workflow_spec.definition = await asyncio.to_thread(get_workflow, workflow_name)
    emit_sublayer(ctx, parent, prefix, "completed", label=label,
                  summary=revision.get("summary") or "Fix applied.")
    return {"applied": True, "revision_id": revision["id"], "summary": revision.get("summary"),
            "code_fixes": [i for i in revision.get("plan") or [] if i.get("kind") == "code"]}


def _score(outcomes: list[dict]) -> tuple[int, int, int, int]:
    """Higher is better.

    Scenarios passing; then fewer scenarios with a fault of the workflow's own;
    then how far the runs got (a repair that fixes step 3 and so exposes a
    fault in step 5 is progress, though no more scenarios pass yet); then fewer
    such faults in all.
    """
    return (sum(1 for o in outcomes if o["passed"]),
            -sum(1 for o in outcomes if not o["passed"] and design_problems(o)),
            sum(int(o.get("steps_completed") or 0) for o in outcomes),
            -sum(len(design_problems(o)) for o in outcomes))


async def _blocking_issues(ctx: PipelineContext, definition) -> list[str]:
    """Validation errors of ``definition`` (rules and argument shapes included)."""
    from app.services.workflow_engine.rule_validation import validate_with_rules

    try:
        result = await validate_with_rules(definition, client=ctx.client)
    except Exception as e:  # noqa: BLE001 — an unavailable check does not undo a repair
        logger.warning("Validation after repair skipped: %s", e)
        return []
    return [i.message for i in result.issues if i.severity == "error"]


async def _restore(ctx: PipelineContext, workflow_name: str, snapshot: dict, label: str) -> None:
    from app.services import workflow_revision_service as revisions
    from app.services.workflow_engine.engine import get_workflow

    await revisions.restore_definition(workflow_name, snapshot, label)
    ctx.workflow_spec.definition = await asyncio.to_thread(get_workflow, workflow_name)


async def run_verification(ctx: PipelineContext, parent: str) -> dict:
    """Run every scenario; repair and re-run what fails, up to the configured rounds.

    Transient failures are retried, never repaired. A repair is kept only when
    the workflow still validates and more scenarios pass than before; otherwise
    the best state seen is restored and the remaining failures are reported.
    """
    from app.config import settings
    from app.services.workflow_engine.engine import get_workflow

    spec = ctx.workflow_spec
    workflow_name = spec.workflow_name or getattr(spec.definition, "name", None)
    scenarios = ctx.metadata.get(SCENARIOS_KEY) or [
        {"name": "Designed example", "input": _example(spec.definition), "expect": []}]
    # Each failure to its own fix, over more rounds (RUN_READY_GATE).
    routed = bool(getattr(settings, "RUN_READY_GATE", True))
    rounds = max(0, int(settings.RUN_READY_REPAIR_ROUNDS) if routed else settings.WORKFLOW_DRY_RUN_REPAIRS)
    retries = max(0, int(getattr(settings, "WORKFLOW_DRY_RUN_TRANSIENT_RETRIES", 2)))
    history: list[dict] = []
    outcomes: list[dict] = []
    gate = asyncio.Semaphore(SCENARIO_CONCURRENCY)
    path_notes: list[dict] = []

    async def _check_paths() -> None:
        definition = await asyncio.to_thread(get_workflow, workflow_name)
        if definition is None:
            return
        found = check_expectation_paths(definition.model_dump(mode="json"), await _live_catalog(), scenarios)
        if found:
            path_notes.extend(found)
            emit_sublayer(ctx, parent, f"paths{len(path_notes)}", "completed",
                          label="Check the expectations against the steps' outputs",
                          summary="; ".join(n["note"] for n in found)[:600])

    def _report(round_no: int, i: int, scenario: dict, outcome: dict) -> None:
        if outcome["passed"]:
            summary = "Passed — every step completed and every expected outcome held."
        elif outcome.get("inconclusive") and not design_problems(outcome):
            summary = ("Not completed — " + "; ".join(outcome["transient_problems"][:2])
                       + ". This is not a fault of the workflow.")
        else:
            summary = "; ".join(outcome["problems"][:3])
        if outcome.get("unreached"):
            summary += f" ({outcome['unreached']} expectation(s) on later steps were not reached.)"
        if outcome.get("corrected_expectations"):
            summary += f" ({len(outcome['corrected_expectations'])} expectation(s) corrected after review.)"
        if outcome.get("warnings"):
            summary += " Note: " + outcome["warnings"][0]
        emit_sublayer(ctx, parent, f"r{round_no}:s{i}", "completed" if outcome["passed"] else "failed",
                      label=f"{'Re-run' if round_no else 'Run'} '{scenario['name']}'", summary=summary)

    best: Optional[dict] = None
    rolled_back = False
    for round_no in range(rounds + 1):
        await _check_paths()

        async def _one(i: int, scenario: dict, _round: int = round_no) -> dict:
            async with gate:
                label = f"{'Re-run' if _round else 'Run'} '{scenario['name']}'"
                emit_sublayer(ctx, parent, f"r{_round}:s{i}", "active", label=label,
                              detail=scenario.get("description", ""))
                outcome = await run_scenario(ctx, workflow_name, scenario)
                for attempt in range(1, retries + 1):
                    if not outcome.get("inconclusive") or outcome.get("data_problem"):
                        break
                    # The model service did not answer: that says nothing about
                    # the workflow. Wait a little and run the scenario again.
                    emit_sublayer(ctx, parent, f"r{_round}:s{i}", "active", label=label,
                                  summary=f"{outcome['transient_problems'][0]} — running it again "
                                          f"({attempt}/{retries})")
                    await asyncio.sleep(min(20.0, TRANSIENT_WAIT * attempt))
                    outcome = await run_scenario(ctx, workflow_name, scenario)
                    outcome["retries"] = attempt
                _report(_round, i, scenario, outcome)
                return outcome

        # Scenarios are independent runs: together, not one after another.
        outcomes = list(await asyncio.gather(*(_one(i, sc) for i, sc in enumerate(scenarios))))
        # A clean run that only missed an expectation: check which is wrong
        # before anything is "repaired".
        if await review_expectations(ctx, parent, round_no, scenarios, outcomes):
            for i, (scenario, outcome) in enumerate(zip(scenarios, outcomes)):
                if outcome.get("corrected_expectations"):
                    _report(round_no, i, scenario, outcome)
        failed = [o for o in outcomes if not o["passed"]]
        to_fix = [o for o in failed if design_problems(o)]
        entry = {"round": round_no, "passed": len(outcomes) - len(failed), "failed": len(failed),
                 "not_completed": sum(1 for o in failed if o.get("inconclusive") and not design_problems(o))}
        history.append(entry)

        # Keep the best state seen; undo a repair that did not help.
        score = _score(outcomes)
        definition = await asyncio.to_thread(get_workflow, workflow_name)
        snapshot = definition.model_dump(mode="json") if definition is not None else None
        if best is None or score > best["score"]:
            best = {"score": score, "snapshot": snapshot, "outcomes": outcomes, "round": round_no}
        elif round_no > 0 and best["snapshot"] is not None:
            was, now = best["score"][0], score[0]
            label = f"Repair {round_no}: undone"
            emit_sublayer(ctx, parent, f"undo{round_no}", "active", label=label)
            try:
                await _restore(ctx, workflow_name, best["snapshot"],
                               f"Repair {round_no} undone — it did not improve the test results")
                history[-1]["undone"] = True
                history[-2].setdefault("repair", {})["undone"] = True
                emit_sublayer(ctx, parent, f"undo{round_no}", "completed", label=label,
                              summary=f"The repair did not help ({was} scenario(s) passed before it, "
                                      f"{now} after) — the workflow is back as it was before the repair.")
                outcomes, rolled_back = best["outcomes"], True
            except Exception as e:  # noqa: BLE001 — reported; the repaired state then stands
                emit_sublayer(ctx, parent, f"undo{round_no}", "failed", label=label,
                              error=f"The repair could not be undone: {e}")
            break

        if not failed or round_no == rounds:
            break
        if not to_fix:
            # Everything that failed is the model service not answering. There
            # is nothing in the workflow to repair.
            entry["note"] = ("Not repaired: the remaining scenario(s) could not be completed because "
                             "the model service did not answer — not a fault of the workflow.")
            break
        unbound = sorted({s for o in failed for s in o.get("unbound_steps") or []})
        if unbound:
            # Only a person (or the agent build) can supply an agent; editing the
            # rest of the workflow would change steps that are not at fault.
            entry["note"] = ("Not repaired: no agent is assigned to " + ", ".join(unbound)
                             + ". Choose or create one in the builder.")
            break
        relaxed = await relax_blocking_guardrails(ctx, parent, round_no + 1, to_fix)
        if relaxed:
            # The cause was an agent's own guardrail, not the workflow: run again.
            history[-1]["repair"] = {"applied": True, "guardrails": relaxed,
                                     "summary": "; ".join(r["summary"] for r in relaxed)}
            continue
        errors_before = set(await _blocking_issues(ctx, definition)) if definition is not None else set()
        rebuilt, rest = [], to_fix
        if routed:
            # A wrong activity result: that activity is rebuilt with the input it
            # failed on. What is left goes to the AI repair, each problem labelled.
            rebuilt, rest = await rebuild_failed_activities(ctx, parent, round_no + 1, to_fix, scenarios)
            types = {s.id: str(getattr(s.type, "value", s.type)) for s in _definition(ctx).steps}
            rest = [{**o, "_step_types": types} for o in rest]
        fixed = await repair(ctx, workflow_name, parent, round_no + 1, rest) if rest else {"applied": False}
        if rebuilt:
            ctx.workflow_spec.definition = await asyncio.to_thread(get_workflow, workflow_name)
            done = "rebuilt " + ", ".join(f"{r['activity']} v{r['version']}" for r in rebuilt)
            fixed = {**fixed, "applied": True, "rebuilt": rebuilt,
                     "summary": "; ".join(s for s in (done, fixed.get("summary")) if s)}
        history[-1]["repair"] = fixed
        if not fixed.get("applied"):
            break
        # A repair that adds validation errors is not a repair.
        problems = [m for m in await _blocking_issues(ctx, ctx.workflow_spec.definition)
                    if m not in errors_before]
        if problems and snapshot is not None:
            label = f"Repair {round_no + 1}: undone"
            try:
                await _restore(ctx, workflow_name, snapshot,
                               f"Repair {round_no + 1} undone — it left validation errors")
                fixed["undone"] = True
                rolled_back = True
                emit_sublayer(ctx, parent, f"undo{round_no + 1}", "completed", label=label,
                              summary="The repair left the workflow with validation errors and was "
                                      "undone: " + "; ".join(problems[:2])[:400])
            except Exception as e:  # noqa: BLE001
                emit_sublayer(ctx, parent, f"undo{round_no + 1}", "failed", label=label,
                              error=f"The repair could not be undone: {e}")
            break
    passed = bool(outcomes) and all(o["passed"] for o in outcomes)
    not_completed = [o for o in outcomes if not o["passed"] and o.get("inconclusive")
                     and not design_problems(o)]
    result = {"passed": passed, "scenarios": outcomes, "rounds": history,
              "inconclusive": len(not_completed), "rolled_back": rolled_back,
              "expectation_notes": path_notes}
    ctx.metadata[RESULT_KEY] = result
    shown = {**result, "scenarios": [{k: v for k, v in o.items() if k not in ("step_inputs", "_step_types")}
                                     for o in outcomes]}
    ctx.emit("dry_run", json.dumps(shown, default=str))
    return result


class WorkflowDryRunLayer(WorkflowStepLayer):
    """Run the scenarios end to end; repair and re-run what fails."""

    name = "workflow_dry_run"
    label = "Dry-run and repair"
    detail = ("Runs every scenario with connectors and reviews stubbed, checks each step and outcome, "
              "and fixes what fails — workflow edits and activity code — before your review.")

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings

        return super().should_run(ctx) and settings.WORKFLOW_DRY_RUN and _definition(ctx) is not None

    async def process(self, ctx: PipelineContext, next):
        ctx.emit("status", "Dry-running the workflow on its scenarios…")
        result = await run_verification(ctx, self.name)
        good = sum(1 for o in result["scenarios"] if o["passed"])
        repairs = sum(1 for r in result["rounds"]
                      if (r.get("repair") or {}).get("applied") and not (r.get("repair") or {}).get("undone"))
        undone = sum(1 for r in result["rounds"] if (r.get("repair") or {}).get("undone"))
        ctx.set_layer_summary(
            self.name,
            f"{good} of {len(result['scenarios'])} scenario(s) pass"
            + (f" after {repairs} repair(s)" if repairs else "")
            + (f"; {undone} repair(s) did not help and were undone" if undone else "")
            + (f"; {result['inconclusive']} could not be completed (the model service did not answer)"
               if result.get("inconclusive") else "")
            + ("" if result["passed"] else " — the rest are listed for your review"))
        return await next(ctx)
