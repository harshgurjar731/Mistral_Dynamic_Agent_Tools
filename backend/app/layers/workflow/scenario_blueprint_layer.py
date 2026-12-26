"""
ScenarioBlueprintLayer — the example runs, designed with the plan.

Before anything is built, a few complete runs of the planned workflow: the run
input and the value of every record each step produces on the way. They are
shown to the user with the plan and are then the single source of examples:

* **Activity examples** — each activity's worked examples are its slice of the
  runs (:func:`slices`): the records it reads as input, the record it writes as
  output. Two neighbouring activities therefore agree by construction — the
  record one is built to produce is the record the next is built to read —
  instead of each spec author inventing its own example data.
* **The dry run** — the approved runs become the first test scenarios
  (:func:`dry_run_scenarios`), expecting the decisions, flags and figures
  they fix.

Free text a model writes (a letter, a summary, a reason) is null: its exact
words cannot be predicted, and an example holding them would fail correct code.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from typing import Any, Optional

from app.core.context import PipelineContext
from app.core.decision import LONG_TIMEOUT_MS, fit_json
from app.layers.workflow.base import WorkflowDecisionLayer
from app.requirements.ledger import goal_text

logger = logging.getLogger(__name__)

SCENARIO_BLUEPRINT_KEY = "scenario_blueprint"
#: What stands in for model-written text in an activity's example input.
#: Generated code may not look for it (tool-service, ``policy.EXAMPLE_STAND_IN``).
TEXT_PLACEHOLDER = "(text written by an earlier step)"
#: The longest the example runs wait for the user's database.
DATABASE_READ_SECONDS = 60

SYSTEM_PROMPT = """\
You design the example runs of a planned workflow before it is built. Each run
is a complete, realistic case: the run input, and the exact value of every
record each step produces on the way, following the DATA CONTRACT. They become
the worked examples every step is built and tested against, so they must be
exactly right.

- The FIRST run is the typical case. Then one run per decision outcome the
  requirements define (approve / refer / decline…), and for each THRESHOLD one
  run on each side of it (just inside and just outside the limit).
- "records" holds every record of the run by its contract name: the run-input
  records, then the record each step the run reaches produces. A step the run
  does not reach (another branch) has no record. Every record matches its
  schema exactly: every required field, the declared types and enums.
- Numbers are the EXACT result of the rules on that input — compute them step
  by step and write the calculation in "notes". Never round "for convenience".
- A field that holds a value from the user's database (a status, a type, a code)
  uses only the values ALLOWED VALUES lists for it — never a synonym.
- Free text a model writes (letters, summaries, explanations, reasons) is null:
  its exact words cannot be predicted.
- A run-input field that names a record in the user's database (an order number,
  a shipment number) uses a value REAL RECORDS lists for it. A run that tests a
  record that is not there lists that field in "absent" ("<record>.<field path>").
- "covers": the requirement ids the run tests.

Return ONLY a JSON object:
{"scenarios": [{"name": "string", "description": "string",
                "records": {"<record name>": {}},
                "outcome": "<the final result in a few words>",
                "covers": ["req:…"],
                "absent": ["<record>.<field path> of a record the run means not to exist"],
                "notes": {"<record name>": "<how its numbers were computed>"}}],
 "reasoning": "string"}
"""

USER_PROMPT = """\
GOAL:
{goal}

STEPS, IN ORDER (what each reads and writes):
{steps}

DATA CONTRACT (records, who produces each, and their schemas):
{records}
{allowed}{real}
Design {count} example runs.
"""


# ── Records ─────────────────────────────────────────────────────────────────

#: The allowed values of the records' database fields, computed once per build.
_DOMAINS_KEY = "_example_domains"


def example_domains(ctx: PipelineContext) -> dict:
    """``{record: {path: (catalog ref, allowed values)}}`` — the record fields that are
    database fields with a fixed set of values (IR_COMPILER and a catalog; else {})."""
    from app.config import settings

    if not getattr(settings, "IR_COMPILER", False):
        return {}
    if _DOMAINS_KEY not in ctx.metadata:
        try:
            from app.systems import example_values

            ctx.metadata[_DOMAINS_KEY] = example_values.for_context(ctx)
        except Exception as e:  # noqa: BLE001 — the schema checks still apply
            logger.info("Example values not checked against the database: %s", e)
            ctx.metadata[_DOMAINS_KEY] = {}
    return ctx.metadata[_DOMAINS_KEY]


def allowed_block(ctx: PipelineContext, limit: int = 4000) -> str:
    """The allowed values of the records' database fields, for the prompt."""
    lines = [f"- {rec}.{path}: {', '.join(repr(v) for v in allowed[:20])} ({ref})"
             for rec, paths in example_domains(ctx).items() for path, (ref, allowed) in paths.items()]
    if not lines:
        return ""
    text = "\n".join(lines)
    return "\nALLOWED VALUES (the database accepts only these):\n" + text[:limit] + "\n"


_KEYS_KEY = "_example_keys"


def example_keys(ctx: PipelineContext) -> tuple[dict, dict]:
    """``(key map, samples)``: the run-input fields that name a database record and
    real values for each (IR_COMPILER and a catalog; else empty)."""
    from app.config import settings

    if not getattr(settings, "IR_COMPILER", False):
        return {}, {}
    if _KEYS_KEY not in ctx.metadata:
        try:
            from app.build_prereqs.apply import DATABASE_TABLES_KEY
            from app.layers.workflow.data_contract_layer import RUN_INPUT, contract_of
            from app.layers.workflow.database_contract_layer import SOURCES_KEY, targets
            from app.systems import example_values

            records = (contract_of(ctx.workflow_spec) or {}).get("records") or {}
            inputs = {n for n, r in records.items() if r.get("origin") == RUN_INPUT}
            keys = example_values.key_map(records, targets(ctx), inputs,
                                          sources=ctx.metadata.get(SOURCES_KEY),
                                          tables=ctx.metadata.get(DATABASE_TABLES_KEY))
            ctx.metadata[_KEYS_KEY] = (keys, example_values.key_samples(keys) if keys else {})
        except Exception as e:  # noqa: BLE001 — the examples are still checked against their schemas
            logger.info("Example keys not read from the database: %s", e)
            ctx.metadata[_KEYS_KEY] = ({}, {})
    return ctx.metadata[_KEYS_KEY]


def real_block(ctx: PipelineContext) -> str:
    keys, samples = example_keys(ctx)
    lines = []
    for rec, paths in keys.items():
        for path, (_, table, column) in paths.items():
            values = (samples.get(rec) or {}).get(path) or []
            if values:
                lines.append(f"- {rec}.{path} ({table}.{column}): {', '.join(repr(v) for v in values)}")
    if not lines:
        return ""
    return "\nREAL RECORDS (run-input keys that exist in the database):\n" + "\n".join(lines) + "\n"


def key_problems(ctx: PipelineContext, name: str, value: Any, absent: Optional[list] = None) -> list[str]:
    """Run-input key values that name no record (and are not listed in ``absent``)."""
    keys, samples = example_keys(ctx)
    if not keys.get(name):
        return []
    from app.systems import example_values

    cache = ctx.metadata.setdefault("_example_key_cache", {})
    return example_values.missing_keys(name, value, keys, set(absent or []), example_values.live_exists(cache),
                                       samples)


def domain_problems(ctx: PipelineContext, name: str, value: Any) -> list[str]:
    """Values in example record ``name`` its database field does not allow."""
    domains = example_domains(ctx)
    if not domains:
        return []
    from app.systems import example_values

    return example_values.problems(name, value, domains)


def _types(schema: dict) -> set[str]:
    t = schema.get("type")
    return set(t) if isinstance(t, list) else {t} if t else set()


def fill_text(value: Any, schema: Optional[dict]) -> Any:
    """``value`` with null free-text fields replaced by a placeholder string.

    A field with fixed choices (``enum``) is not free text: the placeholder is
    not one of them, so a null there stays null and is reported as such.
    """
    schema = schema if isinstance(schema, dict) else {}
    if value is None:
        return TEXT_PLACEHOLDER if "string" in _types(schema) and "enum" not in schema else None
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        out = {k: fill_text(v, props.get(k)) for k, v in value.items()}
        # A required free-text field left out is the same as one left null: text
        # an agent writes (a letter's recipient line), not a value the run fixes.
        for name in schema.get("required") or []:
            sub = props.get(name)
            if name not in out and isinstance(sub, dict) and "string" in _types(sub) and "enum" not in sub:
                out[name] = TEXT_PLACEHOLDER
        return out
    if isinstance(value, list):
        return [fill_text(v, schema.get("items")) for v in value]
    return value


def strip_nulls(value: Any) -> Any:
    """``value`` without null fields — what an example may expect exactly."""
    if isinstance(value, dict):
        return {k: strip_nulls(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [strip_nulls(v) for v in value]
    return value


def record_problems(spec: Any, name: str, value: Any) -> list[str]:
    """Why ``value`` is not a valid ``name`` record (null free text allowed)."""
    import jsonschema

    from app.layers.workflow.data_contract_layer import record_schema

    schema = record_schema(spec, name)
    if not schema:
        return []
    validator = jsonschema.Draft7Validator(schema)
    filled = _drop_optional_nulls(fill_text(value, schema), schema)
    errors = sorted(validator.iter_errors(filled), key=lambda e: list(e.path))
    found = dict.fromkeys(f"{name}{''.join(f'.{p}' for p in e.path)}: {_message(e)}" for e in errors)
    return list(found)[:3]


def _drop_optional_nulls(value: Any, schema: Optional[dict]) -> Any:
    """``value`` without null fields its schema does not require: null there means absent."""
    schema = schema if isinstance(schema, dict) else {}
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        return {k: _drop_optional_nulls(v, props.get(k)) for k, v in value.items()
                if v is not None or k in required}
    if isinstance(value, list):
        return [_drop_optional_nulls(v, schema.get("items")) for v in value]
    return value


def _message(error: Any) -> str:
    """A schema error worded so the author can act on it."""
    if error.instance is None:
        choices = (error.schema or {}).get("enum") if isinstance(error.schema, dict) else None
        return ("is empty: give one of " + ", ".join(map(str, choices)) if choices
                else "is empty: the record must give it")[:160]
    return error.message[:160]


def _bindings(spec: Any) -> dict:
    from app.layers.workflow.data_contract_layer import contract_of

    return (contract_of(spec) or {}).get("bindings") or {}


def _needed_inputs(records: dict) -> list[str]:
    """The run inputs every example run gives (one that may be left out is not needed)."""
    return [n for n, r in records.items() if r.get("origin") == "run_input"
            and (r.get("input") or {}).get("required", True) is not False]


def _describe_documents(contract_records: dict, values: dict) -> None:
    """``run_documents`` of an example run, made from its documents' text as a run makes it."""
    schema = (contract_records.get("run_documents") or {}).get("schema")
    if not schema:
        return
    given = {}
    for name in schema.get("properties") or {}:
        text = values.get(name)
        if isinstance(text, str):
            file_name = f"{name}.txt"
            given[name] = {"file_name": file_name,
                           "files": [{"file_name": file_name, "mime": "text/plain", "text": text}]}
    values["run_documents"] = given


def slices(spec: Any, cap_id: str, scenarios: list[dict], dedupe: bool = True) -> list[dict]:
    """The worked examples of capability ``cap_id``: its part of each example run.

    Input: the records it consumes (one parameter per record, as the contract
    makes its input schema); output: ``{produced: record}`` without free text.
    A run that does not reach the step, or lacks one of its records, gives none.
    """
    from app.layers.workflow.data_contract_layer import record_schema

    binding = _bindings(spec).get(cap_id) or {}
    produced, consumed = binding.get("produces"), binding.get("consumes") or []
    if not produced:
        return []
    out, seen = [], set()
    for sc in scenarios:
        records = sc.get("records") or {}
        # A record of a branch this run did not take is absent, as it is in a real run.
        if produced not in records or any(r not in records for r in consumed
                                          if r not in (binding.get("optional") or [])):
            continue
        example = {"input": {r: fill_text(copy.deepcopy(records[r]), record_schema(spec, r))
                             for r in consumed if r in records},
                   "output": {produced: strip_nulls(copy.deepcopy(records[produced]))},
                   "note": f"From the approved example run '{sc.get('name')}'."}
        key = json.dumps(example["input"], sort_keys=True, default=str)
        if key not in seen or not dedupe:
            seen.add(key)
            out.append(example)
    return out


#: Schema keys a record's values are checked against; the rest (descriptions,
#: titles) only explain them.
_CHECKED_KEYS = ("type", "properties", "required", "items", "enum", "const", "format", "minimum",
                 "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
                 "minItems", "maxItems", "pattern", "anyOf", "oneOf", "allOf", "additionalProperties")


def compact_schema(schema: Any) -> Any:
    """``schema`` with only what a value is checked against: every field, type, choice and
    requirement, without the descriptions that are most of its size."""
    if isinstance(schema, list):
        return [compact_schema(s) for s in schema]
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key in _CHECKED_KEYS:
        if key not in schema:
            continue
        value = schema[key]
        if key == "properties" and isinstance(value, dict):
            out[key] = {name: compact_schema(sub) for name, sub in value.items()}
        elif key in ("items", "anyOf", "oneOf", "allOf", "additionalProperties"):
            out[key] = compact_schema(value)
        else:
            out[key] = value
    return out


def records_block(records: dict, limit: int = 60000) -> str:
    """The records for the run designer, whole.

    Shortened, a schema lost the last of its properties while its ``required``
    still named them: all three runs on a credit goal left out a required
    'equipment_details' the model was never shown, through two repairs.
    """
    text = json.dumps(records, separators=(",", ":"), default=str)
    return text if len(text) <= limit else fit_json(records, limit, indent=None)


def corrections_from(spec: Any, cap_id: str, scenarios: list[dict], examples: list) -> list[dict]:
    """Where the step's fixed examples, as built, now differ from the runs.

    ``examples``: its fixed examples after the build (a reference check may have
    corrected them, ``keep_corrections``). Each difference is a correction to the
    run's record: ``{"scenario", "record", "value"}``.
    """
    produced = (_bindings(spec).get(cap_id) or {}).get("produces")
    built = {json.dumps(e.get("input"), sort_keys=True, default=str): e.get("output")
             for e in examples or [] if isinstance(e, dict) and isinstance(e.get("output"), dict)}
    if not produced or not built:
        return []
    out = []
    for sc, example in zip(_reaching(spec, cap_id, scenarios), slices(spec, cap_id, scenarios, dedupe=False)):
        now = built.get(json.dumps(example["input"], sort_keys=True, default=str))
        if now is not None and produced in now and now[produced] != example["output"].get(produced):
            out.append({"scenario": sc.get("name"), "record": produced, "value": now[produced]})
    return out


def _reaching(spec: Any, cap_id: str, scenarios: list[dict]) -> list[dict]:
    """The runs that reach the step with every record it reads and makes."""
    binding = _bindings(spec).get(cap_id) or {}
    produced, consumed = binding.get("produces"), binding.get("consumes") or []
    return [sc for sc in scenarios
            if produced in (sc.get("records") or {})
            and all(r in (sc.get("records") or {}) for r in consumed)]


def agent_block(spec: Any, cap_id: str, scenarios: list[dict], limit: int = 3) -> str:
    """For an agent's design: what it is given and returns in the approved example runs."""
    examples = slices(spec, cap_id, scenarios)[:limit]
    if not examples:
        return ""
    return ("\n\n## THE APPROVED EXAMPLE RUNS (this step's part)\n"
            "The user approved these runs with the plan. For each input the agent is given, the "
            "record it returns must carry these decisions and values; fields left out are its "
            "own wording. Write agent_instructions so it reaches them by the same rules.\n"
            + "\n".join(f"Run {i}: " + fit_json({"given": e["input"], "returns": e["output"]}, 4000)
                        for i, e in enumerate(examples, 1)))


def _expectations(path: str, value: Any, schema: Optional[dict], exact: bool,
                  limit: int) -> list[dict]:
    """Expectations on the fields of a record the rules fix.

    ``exact``: every number, flag and short code (a code step computes them).
    Otherwise only flags and enum values — the decisions an agent reaches —
    since a figure an agent judges (a score, an estimate) varies run to run.
    """
    schema = schema if isinstance(schema, dict) else {}
    out: list[dict] = []
    if isinstance(value, dict):
        props = schema.get("properties") or {}
        for k, v in value.items():
            if len(out) >= limit:
                break
            out += _expectations(f"{path}.{k}", v, props.get(k), exact, limit - len(out))
        return out
    why = "from the approved example run"
    if isinstance(value, bool):
        out.append({"path": path, "equals": value, "why": why})
    elif isinstance(value, str) and schema.get("enum"):
        out.append({"path": path, "equals": value, "why": why})
    elif exact and isinstance(value, (int, float)):
        out.append({"path": path, "equals": value, "why": why})
    elif exact and isinstance(value, str) and value and len(value) <= 40 and "\n" not in value:
        out.append({"path": path, "equals": value, "why": why})
    return out


def dry_run_scenarios(spec: Any, scenarios: list[dict], step_ids: set[str],
                      limit: int = 8) -> list[dict]:
    """The approved example runs as dry-run scenarios: their run input, and what they
    fix in the records of the last steps they reach (those carry the decisions)."""
    from app.layers.workflow.data_contract_layer import RUN_INPUT, contract_of

    records = (contract_of(spec) or {}).get("records") or {}
    caps = {c.id: c for c in getattr(spec, "capabilities", None) or []}
    order = list(caps)
    out = []
    for sc in scenarios:
        values = sc.get("records") or {}
        run_input = {n: fill_text(copy.deepcopy(v), (records.get(n) or {}).get("schema"))
                     for n, v in values.items() if (records.get(n) or {}).get("origin") == RUN_INPUT
                     and n != "run_documents"}      # made from the documents when the run starts
        # A record computed from one the chain check corrected is not expected by value.
        stale = set(sc.get("stale") or [])
        produced = [(n, (records.get(n) or {}).get("origin")) for n in values
                    if (records.get(n) or {}).get("origin") in step_ids and n not in stale]
        produced.sort(key=lambda p: -order.index(p[1]) if p[1] in order else 0)
        expect: list[dict] = []
        for name, step in produced:
            if len(expect) >= limit:
                break
            exact = getattr(caps.get(step), "kind", "") == "activity"
            expect += _expectations(f"step_{step}_output.{name}", values[name],
                                    (records.get(name) or {}).get("schema"), exact, limit - len(expect))
        if run_input:
            out.append({"name": str(sc.get("name") or "Example run")[:80],
                        "description": str(sc.get("description") or "")[:300],
                        "input": run_input, "expect": expect, "approved": True})
    return out


# ── The layer ───────────────────────────────────────────────────────────────


class ScenarioBlueprintLayer(WorkflowDecisionLayer):
    """The example runs of the planned workflow, every record's value in each."""

    #: Side-effect free: a plan change may send the run back here.
    rewindable = True
    name = "scenario_blueprint"
    requirements_view = "scenarios"
    process_view = "revision"
    label = "Design the example runs"
    detail = ("Complete example runs of the plan — every record's value — that each activity is "
              "built against and the finished workflow is tested on.")
    phase = "scenario blueprint"
    status_message = "Designing the example runs…"
    timeout_ms = LONG_TIMEOUT_MS
    temperature = 0.2

    def should_run(self, ctx: PipelineContext) -> bool:
        from app.config import settings
        from app.layers.workflow.data_contract_layer import contract_of

        return (super().should_run(ctx) and bool(getattr(settings, "SCENARIO_FIRST", True))
                and contract_of(ctx.workflow_spec) is not None)

    async def process(self, ctx: PipelineContext, next):  # noqa: A002 — the pipeline's name
        # The contract may have changed since.
        for key in (_DOMAINS_KEY, _KEYS_KEY, "_example_key_cache"):
            ctx.metadata.pop(key, None)
        await self._read_database(ctx)

        async def then(c: PipelineContext):
            self._keep_valid(c)
            return await next(c)

        return await super().process(ctx, then)

    async def _read_database(self, ctx: PipelineContext) -> None:
        """The allowed values and sample keys, read in a thread and within a limit.

        Read on the event loop, one slow connection stopped the whole server for
        more than eleven minutes with nothing in the log. Without them the runs
        are designed as they are for a workflow with no database.
        """
        view = copy.copy(ctx)
        view.metadata = dict(ctx.metadata)
        started = time.monotonic()
        logger.info("Example runs: reading allowed values and sample records from the database")
        try:
            await asyncio.wait_for(asyncio.to_thread(lambda: (example_domains(view), example_keys(view))),
                                   DATABASE_READ_SECONDS)
        except asyncio.TimeoutError:
            self._without_database(ctx)
            return
        for key in (_DOMAINS_KEY, _KEYS_KEY):
            if key in view.metadata:
                ctx.metadata[key] = view.metadata[key]
        logger.info("Example runs: database read in %.1f s", time.monotonic() - started)

    @staticmethod
    def _without_database(ctx: PipelineContext) -> None:
        ctx.metadata[_DOMAINS_KEY], ctx.metadata[_KEYS_KEY] = {}, ({}, {})
        logger.warning("Example runs: the database did not answer within %d s; designed without its values",
                       DATABASE_READ_SECONDS)
        ctx.emit("status", "The database is slow to answer; the example runs are designed without its values.")

    async def apostconditions(self, ctx: PipelineContext) -> list[str]:
        # Looks each run-input key up in the database: not on the event loop either.
        try:
            return await asyncio.wait_for(asyncio.to_thread(self.postconditions, ctx), DATABASE_READ_SECONDS)
        except asyncio.TimeoutError:
            self._without_database(ctx)
            return self.postconditions(ctx)

    def _keep_valid(self, ctx: PipelineContext) -> None:
        """Only records that pass every check become examples: a fixed example the
        spec author cannot change must not be wrong.

        A run whose run input is missing or invalid has nothing to start from and
        is dropped. Any other invalid record is dropped on its own: the steps that
        read or make it get no example from that run, and the rest of the run
        still counts. (Dropping whole runs lost all three on a goal whose deeply
        nested records each had one mistake left after the repairs.)
        """
        from app.layers.workflow.data_contract_layer import RUN_INPUT, contract_of

        scenarios = ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or []
        if not scenarios:
            return
        spec = ctx.workflow_spec
        contract = (contract_of(spec) or {}).get("records") or {}
        inputs = _needed_inputs(contract)
        kept, dropped_runs = [], []
        for sc in scenarios:
            bad = [n for n, v in sc["records"].items()
                   if record_problems(spec, n, v) or domain_problems(ctx, n, v)]
            if any(n in bad or n not in sc["records"] for n in inputs) or any(
                    key_problems(ctx, n, sc["records"][n], sc.get("absent")) for n in inputs):
                # No run input, an invalid one, or one naming a record that is not there.
                dropped_runs.append(sc["name"])
                continue
            for name in bad + list(sc.get("unknown_records") or []):
                sc["records"].pop(name, None)
            if bad:
                sc["dropped_records"] = sorted(bad)
            sc["unknown_records"] = []
            kept.append(sc)
        if dropped_runs or any(sc.get("dropped_records") for sc in kept):
            logger.warning("Example runs dropped: %s; records dropped: %s", dropped_runs,
                           {sc["name"]: sc["dropped_records"] for sc in kept if sc.get("dropped_records")})
        ctx.metadata[SCENARIO_BLUEPRINT_KEY] = kept
        partial = sum(1 for sc in kept if sc.get("dropped_records"))
        ctx.set_layer_summary(self.name, f"{len(kept)} example run(s): "
                              + ", ".join(f"{s['name']} → {s['outcome']}" for s in kept)
                              + (f" ({len(dropped_runs)} dropped: run input not valid)" if dropped_runs else "")
                              + (f"; {partial} kept without their invalid record(s)" if partial else ""))

    def _count(self) -> int:
        from app.config import settings

        return max(1, int(getattr(settings, "SCENARIO_FIRST_COUNT", 3) or 3))

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        from app.layers.workflow.data_contract_layer import contract_of

        spec = ctx.workflow_spec
        bindings = _bindings(spec)
        steps = [{"id": c.id, "name": c.name, "purpose": c.purpose[:300],
                  "reads": (bindings.get(c.id) or {}).get("consumes") or [],
                  "writes": (bindings.get(c.id) or {}).get("produces")}
                 for c in spec.capabilities if not c.expanded_from]
        records = {n: {"produced_by": r.get("origin"), "description": r.get("description"),
                       "schema": compact_schema(r.get("schema"))}
                   for n, r in (contract_of(spec) or {}).get("records", {}).items()}
        return SYSTEM_PROMPT, USER_PROMPT.format(
            goal=goal_text(spec), steps=json.dumps(steps, indent=1),
            records=records_block(records), count=self._count(), allowed=allowed_block(ctx),
            real=real_block(ctx))

    def apply(self, ctx: PipelineContext, data: dict) -> None:
        from app.layers.workflow.data_contract_layer import contract_of
        from app.requirements import ledger

        known = set((contract_of(ctx.workflow_spec) or {}).get("records") or {})
        scenarios = []
        for raw in data.get("scenarios") or []:
            if not isinstance(raw, dict) or not isinstance(raw.get("records"), dict):
                continue
            scenarios.append({
                "name": str(raw.get("name") or f"Example run {len(scenarios) + 1}")[:80],
                "description": str(raw.get("description") or "")[:300],
                "records": {k: v for k, v in raw["records"].items() if k in known},
                "unknown_records": [k for k in raw["records"] if k not in known],
                "outcome": str(raw.get("outcome") or "")[:200],
                "covers": ledger.known_refs(ctx.workflow_spec, raw.get("covers")),
                "absent": [str(a) for a in raw.get("absent") or [] if isinstance(raw.get("absent"), list)],
                "notes": {k: str(v)[:400] for k, v in (raw.get("notes") or {}).items()
                          if isinstance(raw.get("notes"), dict)},
            })
        for sc in scenarios:
            _describe_documents((contract_of(ctx.workflow_spec) or {}).get("records") or {}, sc["records"])
        ctx.metadata[SCENARIO_BLUEPRINT_KEY] = scenarios[:self._count() + 2]
        ctx.emit("scenario_blueprint", json.dumps(ctx.metadata[SCENARIO_BLUEPRINT_KEY], default=str))

    def postconditions(self, ctx: PipelineContext) -> list[str]:
        from app.layers.workflow.data_contract_layer import RUN_INPUT, contract_of
        from app.requirements import ledger

        spec = ctx.workflow_spec
        scenarios = ctx.metadata.get(SCENARIO_BLUEPRINT_KEY) or []
        if not scenarios:
            return ["no usable example run: each needs a name and a \"records\" object"]
        records = (contract_of(spec) or {}).get("records") or {}
        inputs = _needed_inputs(records)
        problems = []
        for sc in scenarios:
            label = f"run '{sc['name']}'"
            if sc["unknown_records"]:
                problems.append(f"{label}: {', '.join(sc['unknown_records'])} are not records of the "
                                "DATA CONTRACT — use the contract's record names")
            missing = [n for n in inputs if n not in sc["records"]]
            if missing:
                problems.append(f"{label}: the run-input record(s) {', '.join(missing)} are missing")
            for name, value in sc["records"].items():
                problems += [f"{label}: {p}" for p in record_problems(spec, name, value)]
                problems += [f"{label}: {p}" for p in domain_problems(ctx, name, value)]
                if name in inputs:
                    problems += [f"{label}: {p}" for p in key_problems(ctx, name, value, sc.get("absent"))]
        if len(scenarios) >= 2:
            for item in ledger.in_scope(spec):
                n = sum(1 for sc in scenarios if item["id"] in sc["covers"])
                if item["type"] == "threshold" and n < 2:
                    problems.append(f"threshold {item['id']} (\"{item['text'][:120]}\") needs a run "
                                    f"on each side of it; {n} run(s) cover it")
        return problems[:20]

    def fallback(self, ctx: PipelineContext) -> None:
        # Without example runs each activity writes its own, as before.
        ctx.metadata.pop(SCENARIO_BLUEPRINT_KEY, None)
