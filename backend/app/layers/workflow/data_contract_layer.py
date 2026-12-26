"""
DataContractLayer — decide, once, every record the workflow passes between its steps.

Before this layer, field names were never decided: decomposition wrote loose
input and output names, each activity was specified from those names on its
own, agents described their output in prose, and wiring came last. Every layer
re-inferred the shapes, and the SME equipment finance run needed five hand
revisions to make `annual_turnover` and `annual_turnover_gbp` meet.

Here the large model writes the workflow's data dictionary: each **record**
(the application, the credit file, the affordability result, the decision…)
as a JSON Schema with typed, described fields, where it comes from (a run
input or the one capability that produces it), and which records each
capability consumes. The layers after it build to it instead of guessing:

* an activity's input and output schemas *are* its records (enforced on its
  specification, ``app.layers.codegen.profiles``);
* an agent's output schema is the record it produces (enforced at run time,
  ``app.services.workflow_engine.structured_output``);
* every activity argument is wired from the contract, and every run-input
  record becomes a run input with its full nested schema (``DataFlowLayer``).

The decision checks itself: every consumed record exists and is produced
upstream, every record has a typed schema, every capability produces at most
one record. A missing ordering edge (consuming a record whose producer is not
upstream) is added to ``depends_on`` rather than failed, unless it would make
a cycle.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from typing import Any, Optional

from app.core.context import PipelineContext
from app.core.decision import LONG_TIMEOUT_MS, fit_json
from app.layers.workflow import approvals, run_inputs
from app.layers.workflow.base import WorkflowDecisionLayer
from app.requirements.ledger import goal_text
from app.workflow_inputs.listed import listed_inputs

logger = logging.getLogger(__name__)

RUN_INPUT = "run_input"
_NAME = re.compile(r"^[a-z][a-z0-9_]{1,60}$")
_TYPES = {"string", "number", "integer", "boolean", "object", "array", "null"}

DATA_CONTRACT_SYSTEM_PROMPT = """\
You are the data architect of an automated workflow. The work has been split
into capabilities (steps); you decide the DATA CONTRACT every step will be
built to: the records passed between steps, their exact fields, and which
step produces and consumes each one. Code is generated from your schemas and
agents are held to them, so they must be precise.

## Records
A record is one named JSON object passed between steps, e.g. `application`,
`credit_file`, `affordability_result`, `decision_record`, `decision_letter`.
- name: snake_case, a noun for what the data IS (not the step that made it).
- origin: "run_input" when the person running the workflow supplies it, or the
  id of the ONE capability that produces it.
- schema: a JSON Schema object: "type": "object", "properties" with EVERY
  field, each with a "type" and a "description" stating its meaning and unit
  (e.g. "Loan-to-value as a percentage, 85 means 85%", "Monthly instalment in
  GBP, 2 decimals", "Risk score 0-100, higher is riskier — NOT the credit
  score"), "enum" for fixed sets, nested objects and arrays fully specified,
  and "required" listing the fields always present.
- A field that has no value in some cases — a reason code when nothing failed,
  a claim amount when nothing was damaged, a note nobody wrote — is either left
  out of "required" or typed with null allowed ("type": ["string", "null"]).
  Never required with a single type: every step built to it must then invent a
  value for the empty case.
- Keep one type for one fact across records: an identifier that arrives as text
  in the run input (e.g. a line number "1") stays text in every record, unless a
  step's job is to convert it.
- Rows are lists of objects with EVERY field named and typed: never JSON written
  as text, never a list of untyped objects. A step that reads a document or a
  file returns its rows under these field names, not under the headings printed
  in it; put the printed heading in the field's description when you know it
  ("HSN code as text, leading zeros kept; heading: HSN code").
- A column the source has and a later step or table needs is in the record of
  the step that reads the source, and in every record after it.
- A file's or document's text is passed on whole: no length limit, no preview.
- A date with a time is "format": "date-time"; a date alone is "format": "date".
- Use ONE name for one fact everywhere: a field means the same thing, with the
  same name and unit, in every record that carries it.

## Capabilities
For each capability: "consumes" — the records it needs (by name) — and
"produces" — the ONE record it outputs (by name), or null for a capability
whose only effect is outside the workflow.
- A capability consumes only records that are run inputs or produced by a
  capability that runs before it.
- Give the produced record every field a later step will read, including
  reasons and identifiers a final letter or report needs.
- A screening or validation step produces a verdict record (e.g.
  `screening_result`), not a copy of what it checked; later steps keep
  consuming the original record.
- A step that checks data before it is written FAILS when a check fails; that
  stops the run. Do not give its record a list of failures for a later step to
  ignore. Only when the request wants the good rows written anyway does the
  record list the rejected ones, with "does not stop the run" in the field's
  description. When the request wants a failed check to end the run with a result
  (the reason returned, nothing written) or every check recorded, the step returns
  its checks and an overall status field instead, and a branch after it decides.
- What the workflow needs from the person running it is a run-input record —
  usually one: the application, the claim, the request — with every field any
  step reads, nested where the data is nested.

## Run inputs
- When the request lists its inputs, the run-input records are exactly those, with
  those names. Never add another.
- A document the person uploads is its own record with "input": {"type": "file",
  "accept": ["pdf", "image", …], "multiple": true|false} and "schema": {"type":
  "string"}: a step reading it gets the full text. A step that needs the files'
  names or the text of each file separately also consumes "run_documents", which the
  platform provides: run_documents.<input>.file_name and
  run_documents.<input>.files[] (file_name, mime, text). Do not define that record.
- A single date, number or text is its own record too, with a plain schema.
- A person never types what the workflow can look up: existing records, watchlists,
  price lists, the highest number used so far. The step that reads the database
  returns them. A new number or key is worked out by a step from what was read.

## Approvals and branches
- A capability of kind "human_review" is a person's decision. It consumes what the
  reviewer must see and produces one record whose fields are fixed by the platform:
  decision (approved | rejected), approved (true/false), edited (true/false),
  approver_user, approved_at, reasons. Name the record; leave its schema empty.
  Every step that needs who decided, when or why consumes that record.
- A step that also runs when an earlier branch was skipped (a final report after a
  duplicate or a rejection) consumes the records of both branches; those of the
  branch not taken are absent.

## Output
{
  "records": [
    {"name": "string", "description": "string", "origin": "run_input | <capability id>",
     "input": {"type": "file|object|array|string|number|integer|boolean", "required": true} (run inputs only),
     "schema": {"type": "object", "properties": {}, "required": []}}
  ],
  "capabilities": [
    {"id": "<capability id>", "consumes": ["<record>"], "produces": "<record> | null"}
  ],
  "column_sources": {"<table>.<column>": "<record>.<field path> | fixed: … | computed: … | database: …"},
  "reasoning": "string"
}
"""

DATA_CONTRACT_USER_PROMPT = """\
GOAL:
{goal}

CAPABILITIES (in dependency order):
{capabilities}

Define the data contract.
"""

#: Records whose fields are decided at the same time, when the contract is made in parts.
PARTS_AT_ONCE = 4

PART_ONE = """

## ANSWER IN PARTS — PART 1
The whole contract is too long for one answer. Return the same JSON object, but give every
record "fields" — the names of its fields, nested ones as "parent.child", list items as
"rows[].field" — instead of "schema". Use one name for one fact in every record.
"""

PART_TWO = """

## ANSWER IN PARTS — PART 2
These records and their readers are decided:
{outline}

Return only {{"schema": <the full JSON Schema of the record '{name}'>}}, following every rule
above. Use the field names listed for it, and give a field that another record also has the
same meaning, type and unit.
"""


def _clean_schema(schema: Any) -> Optional[dict]:
    from app.workflow_inputs.designer import clean_schema

    cleaned = clean_schema(schema) if isinstance(schema, dict) else None
    if cleaned and "properties" in cleaned:
        cleaned["type"] = "object"
    return cleaned


def _schema_problems(record: str, schema: Any, path: str = "") -> list[str]:
    where = f"{record}{'.' + path if path else ''}"
    if not isinstance(schema, dict):
        return [f"record '{where}' has no schema"]
    problems = []
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    if t not in _TYPES:
        problems.append(f"'{where}' has no valid type")
    if t == "object":
        props = schema.get("properties")
        if not isinstance(props, dict) or not props:
            problems.append(f"'{where}' is an object with no properties — list its fields")
            return problems
        for name, sub in props.items():
            sub_path = f"{path}.{name}" if path else name
            if not isinstance(sub, dict) or not str(sub.get("description") or "").strip():
                problems.append(f"field '{record}.{sub_path}' has no description (meaning and unit)")
            problems += _schema_problems(record, sub, sub_path) if isinstance(sub, dict) else []
        missing = [r for r in schema.get("required") or [] if r not in props]
        if missing:
            problems.append(f"'{where}' requires {', '.join(missing)}, which are not among its properties")
    if t == "array" and not isinstance(schema.get("items"), dict):
        problems.append(f"'{where}' is a list without an item schema")
    return problems


def _ancestors(capabilities: list) -> dict[str, set[str]]:
    by_id = {c.id: c for c in capabilities}
    memo: dict[str, set[str]] = {}

    def walk(cid: str, seen: frozenset) -> set[str]:
        if cid in memo:
            return memo[cid]
        found: set[str] = set()
        for dep in getattr(by_id.get(cid), "depends_on", None) or []:
            if dep in by_id and dep not in seen:
                found |= {dep} | walk(dep, seen | {dep})
        memo[cid] = found
        return found

    return {c.id: walk(c.id, frozenset({c.id})) for c in capabilities}


def check_contract(contract: Optional[dict], capabilities: list) -> list[str]:
    """Every reason the contract cannot be built to; [] when it is sound."""
    if not contract or not contract.get("records"):
        return ["the contract defines no records"]
    records: dict = contract["records"]
    bindings: dict = contract.get("bindings") or {}
    cap_ids = {c.id for c in capabilities}
    problems: list[str] = []

    for name, rec in records.items():
        if not _NAME.match(name):
            problems.append(f"record name '{name}' must be snake_case")
        origin = rec.get("origin")
        if origin != RUN_INPUT and origin not in cap_ids:
            problems.append(f"record '{name}' comes from '{origin}', which is neither run_input nor a capability")
        problems += _schema_problems(name, rec.get("schema"))

    producers: dict[str, str] = {}
    for cap in capabilities:
        b = bindings.get(cap.id)
        if b is None:
            problems.append(f"capability '{cap.id}' has no consumes/produces entry")
            continue
        produced = b.get("produces")
        if produced:
            if produced not in records:
                problems.append(f"'{cap.id}' produces '{produced}', which is not a defined record")
            elif records[produced].get("origin") != cap.id:
                problems.append(f"'{cap.id}' produces '{produced}', but that record's origin is "
                                f"'{records[produced].get('origin')}'")
            elif produced in producers:
                problems.append(f"'{produced}' is produced by both '{producers[produced]}' and '{cap.id}'")
            else:
                producers[produced] = cap.id
        elif cap.kind in ("agent", "activity", approvals.KIND):
            problems.append(f"'{cap.id}' ({cap.kind}) produces no record — every agent and activity "
                            "returns one")
        for consumed in b.get("consumes") or []:
            if consumed not in records:
                problems.append(f"'{cap.id}' consumes '{consumed}', which is not a defined record")
            elif consumed == produced:
                problems.append(f"'{cap.id}' consumes the record it produces ('{consumed}')")
    for name, rec in records.items():
        if rec.get("origin") in cap_ids and name not in producers:
            problems.append(f"record '{name}' names '{rec['origin']}' as its origin, but that "
                            "capability does not produce it")
    ancestors = _ancestors(capabilities)
    for cap in capabilities:
        for consumed in (bindings.get(cap.id) or {}).get("consumes") or []:
            producer = producers.get(consumed)
            if producer and producer != cap.id and cap.id in ancestors.get(producer, set()):
                problems.append(f"'{cap.id}' consumes '{consumed}' from '{producer}', which runs after it")
    return problems


def _fold_extra_records(capabilities: list, contract: dict) -> list[str]:
    """One record per step: the other records a step is named as the origin of
    become fields of the one it produces. Returns notes.

    A model often splits a step's output into one record per figure (the
    instalment, DSCR and LTV of a metrics step) and leaves the step producing
    none, or adds a side record (the decision's reasons) next to the one it
    produces. Both break "every step returns one record", and two repairs did
    not fix it. The step's fields are the same either way; readers of the
    folded records read the step's record instead.
    """
    records, bindings = contract["records"], contract["bindings"]
    notes: list[str] = []
    for cap in capabilities:
        b = bindings.get(cap.id)
        if b is None or cap.kind not in ("agent", "activity"):
            continue
        claimed = [n for n, r in records.items() if r.get("origin") == cap.id]
        produced = b.get("produces")
        if not produced and len(claimed) == 1:
            b["produces"] = claimed[0]
            notes.append(f"'{cap.id}' produces '{claimed[0]}', the record naming it as its origin")
            continue
        if not produced and len(claimed) > 1:
            produced = f"{cap.id}_result"
            if produced in records:
                continue
            records[produced] = {"description": f"What '{cap.name}' returns.", "origin": cap.id,
                                 "schema": {"type": "object", "properties": {}, "required": []}}
            b["produces"] = produced
        extras = [n for n in claimed if n != produced]
        target = (records.get(produced) or {}).get("schema")
        if not extras or not isinstance(target, dict) or target.get("type") != "object":
            continue
        props = target.setdefault("properties", {})
        required = target.setdefault("required", [])
        for name in extras:
            if name in props:
                continue
            field = dict(records[name].get("schema") or {"type": "string"})
            field.setdefault("description", records[name].get("description") or name)
            props[name] = field
            required.append(name)
            del records[name]
            for other in bindings.values():
                if name in (other.get("consumes") or []):
                    renamed = (produced if r == name else r for r in other["consumes"])
                    other["consumes"] = [r for r in dict.fromkeys(renamed) if r != other.get("produces")]
        notes.append(f"'{cap.id}' returns one record, '{produced}'; "
                     f"{', '.join(extras)} became its field(s)")
    return notes


def _link_order(capabilities: list, contract: dict) -> list[str]:
    """Add the dependency edge a consumer needs on its producer. Returns notes."""
    producers = {b.get("produces"): cid for cid, b in (contract.get("bindings") or {}).items()
                 if b.get("produces")}
    by_id = {c.id: c for c in capabilities}
    notes = []
    for cap in capabilities:
        ancestors = _ancestors(capabilities)
        for consumed in (contract["bindings"].get(cap.id) or {}).get("consumes") or []:
            producer = producers.get(consumed)
            if not producer or producer == cap.id or producer in ancestors.get(cap.id, set()):
                continue
            if cap.id in ancestors.get(producer, set()):
                continue  # would make a cycle — reported by check_contract
            by_id[cap.id].depends_on = [*cap.depends_on, producer]
            notes.append(f"'{cap.id}' now runs after '{producer}' (it reads '{consumed}')")
    return notes


class DataContractLayer(WorkflowDecisionLayer):
    """The workflow's data dictionary: records, their schemas, producers and consumers."""

    #: Side-effect free: a plan-review change may send the run back here.
    rewindable = True
    name = "data_contract"
    requirements_view = "data"
    label = "Define the data contract"
    detail = ("Decides every record passed between steps — fields, types, units — once, "
              "for every activity, agent and input to be built to.")
    phase = "data contract"
    process_view = "data_flow"
    status_message = "Defining the data every step passes on…"
    timeout_ms = LONG_TIMEOUT_MS
    temperature = 0.1
    max_repairs = 2

    def should_run(self, ctx: PipelineContext) -> bool:
        return super().should_run(ctx) and bool(ctx.workflow_spec.capabilities)

    async def process(self, ctx: PipelineContext, next):  # noqa: A002 — the pipeline's name
        from app.layers.workflow import written_tables

        # Off the event loop: a slow platform database must not stop the server.
        ctx.metadata[written_tables.NAMED_TABLES_KEY] = await asyncio.to_thread(
            written_tables.find_named_tables, ctx.workflow_spec.goal)
        return await super().process(ctx, next)

    def build_prompt(self, ctx: PipelineContext) -> tuple[str, str]:
        from app.layers.workflow.written_tables import NAMED_TABLES_KEY, tables_block

        spec = ctx.workflow_spec
        caps = [{"id": c.id, "name": c.name, "purpose": c.purpose, "kind": c.kind,
                 "needs": c.inputs, "gives": c.outputs, "depends_on": c.depends_on}
                for c in spec.capabilities]
        return (DATA_CONTRACT_SYSTEM_PROMPT,
                DATA_CONTRACT_USER_PROMPT.format(goal=goal_text(spec), capabilities=json.dumps(caps, indent=2))
                + tables_block(ctx.metadata.get(NAMED_TABLES_KEY) or {}))

    def apply(self, ctx: PipelineContext, data: dict) -> None:
        spec = ctx.workflow_spec
        cap_ids = {c.id for c in spec.capabilities}
        records: dict[str, dict] = {}
        for raw in data.get("records") or []:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name") or "").strip()
            if not name:
                continue
            origin = str(raw.get("origin") or "").strip()
            records[name] = {
                "description": str(raw.get("description") or "").strip()[:500],
                "origin": origin,
                "schema": _clean_schema(raw.get("schema")) or raw.get("schema"),
            }
            if origin == RUN_INPUT and isinstance(raw.get("input"), dict):
                records[name]["input"] = raw["input"]
        bindings: dict[str, dict] = {}
        for raw in data.get("capabilities") or []:
            if not isinstance(raw, dict) or raw.get("id") not in cap_ids:
                continue
            produced = raw.get("produces")
            bindings[raw["id"]] = {
                "consumes": [str(r) for r in raw.get("consumes") or [] if str(r).strip()],
                "produces": str(produced).strip() if produced and str(produced).lower() != "null" else None,
            }
        run_inputs.settle(records, listed_inputs(spec.goal))
        run_inputs.add_documents(records, bindings)
        _settle_approvals(spec.capabilities, records, bindings)
        spec.data_contract = {"records": records, "bindings": bindings}
        sources = data.get("column_sources")
        if isinstance(sources, dict) and sources:
            spec.data_contract["column_sources"] = {str(k): str(v) for k, v in sources.items() if v}
        notes = _fold_extra_records(spec.capabilities, spec.data_contract)
        notes += _link_order(spec.capabilities, spec.data_contract)
        # The capabilities' loose names become the contract's records.
        for cap in spec.capabilities:
            b = bindings.get(cap.id)
            if b:
                cap.inputs = list(b["consumes"])
                cap.outputs = [b["produces"]] if b["produces"] else []
        spec.rationale["data_contract"] = str(data.get("reasoning") or "")
        ctx.emit("data_contract", json.dumps({
            "records": [{"name": n, "origin": r["origin"], "description": r["description"],
                         "fields": sorted(((r.get("schema") or {}).get("properties") or {}).keys())}
                        for n, r in records.items()],
            "bindings": bindings,
            "ordering": notes,
            "reasoning": spec.rationale["data_contract"],
        }, default=str))
        ctx.set_layer_summary(
            self.name,
            f"{len(records)} record(s): " + ", ".join(sorted(records))[:300]
            + (f". {len(notes)} ordering edge(s) added." if notes else ""))

    def postconditions(self, ctx: PipelineContext) -> list[str]:
        from app.layers.workflow.written_tables import NAMED_TABLES_KEY, column_problems, row_problems

        spec = ctx.workflow_spec
        contract = spec.data_contract or {}
        return (check_contract(spec.data_contract, spec.capabilities)
                + run_inputs.problems(contract, listed_inputs(spec.goal),
                                      ctx.metadata.get(NAMED_TABLES_KEY) or {}, spec.goal)
                + row_problems(contract, spec.capabilities)
                + column_problems(contract, spec.capabilities, ctx.metadata.get(NAMED_TABLES_KEY) or {}))

    def fallback(self, ctx: PipelineContext) -> None:
        # ``_decide_once`` goes on from here: the contract before a repair, or in parts.
        ctx.workflow_spec.data_contract = None

    async def _decide_once(self, ctx: PipelineContext) -> str:
        """The decision; in parts when one answer cannot carry it; never without a result.

        o2c_customer_onboarding has some fourteen steps and twenty-five tables. Its
        contract was one very long answer that could not be used, and planning went on
        without one: every later step was built from guessed names, and three of them
        refused their own input. A large contract is now decided in parts, and a plan
        with none is stopped.
        """
        spec = ctx.workflow_spec
        before = copy.deepcopy(spec.data_contract)
        loose = {c.id: (list(c.inputs), list(c.outputs), list(c.depends_on)) for c in spec.capabilities}
        outcome = await super()._decide_once(ctx)
        if outcome == "fallback":
            for cap in spec.capabilities:
                cap.inputs, cap.outputs, cap.depends_on = (list(x) for x in loose[cap.id])
            if _holds_records(before):
                # Sent back by a later check: the contract it had is better than none.
                spec.data_contract = before
                ctx.set_layer_summary(self.name, "Could not be changed — the earlier data contract is kept.")
                return "ok"
            outcome = await self._decide_in_parts(ctx)
        if outcome == "ok":
            extra = run_inputs.unlisted(spec.data_contract, listed_inputs(spec.goal))
            if extra:
                return self._stop(ctx, "The plan would ask the person running the workflow for "
                                  f"{', '.join(extra)}, which your request does not list as inputs. Say in the "
                                  "request which step reads or creates them, then plan it again.")
        return outcome

    def _stop(self, ctx: PipelineContext, message: str) -> str:
        logger.error("Data contract: %s", message)
        ctx.set_layer_summary(self.name, message)
        ctx.emit("fatal_error", json.dumps({"error": message, "reason": "no_data_contract"}))
        ctx.set_error(message)
        return "stopped"

    async def _decide_in_parts(self, ctx: PipelineContext) -> str:
        """First which records exist and who reads them, then each record's fields."""
        from app.core import decision

        spec = ctx.workflow_spec
        ctx.emit("status", "The data contract is large — defining it record by record…")
        system, user = self.build_prompt(ctx)
        user += (self.process_block(ctx) + self.guidance_block(ctx) + self.industry_block(ctx)
                 + self.requirements_block(ctx))
        gate = asyncio.Semaphore(PARTS_AT_ONCE)

        async def ask(prompt: str) -> dict:
            async with gate:
                for attempt in range(2):
                    try:
                        raw = await decision.decide(
                            ctx.client, model=self.model_for(ctx), route=self.route, system=system, user=prompt,
                            phase=self.phase, timeout_ms=self.timeout_ms, temperature=self.temperature,
                            tier=self.tier)
                        data = decision.parse_json(raw, None)
                        if isinstance(data, dict):
                            return data
                        problem: Exception = ValueError("the answer was not one JSON object")
                    except (decision.DecisionAccessDenied, asyncio.CancelledError):
                        raise
                    except Exception as e:  # noqa: BLE001 — asked once more
                        if decision.server_unreachable(e):
                            raise
                        problem = e
                    logger.warning("Data contract, one part (attempt %d): %s", attempt + 1, problem)
                raise problem

        async def fields_of(rec: dict, outline: dict, issues: Optional[list[str]] = None) -> dict:
            answer = await ask(
                user + PART_TWO.format(outline=json.dumps(outline, indent=1), name=rec["name"])
                + (("\n\nYour previous schema:\n" + json.dumps(rec.get("schema")) + "\nFix these problems:\n- "
                    + "\n- ".join(issues)) if issues else ""))
            schema = answer.get("schema") if isinstance(answer.get("schema"), dict) else answer
            return {**rec, "schema": schema}

        try:
            outline = await ask(user + PART_ONE)
            issues = self._outline_problems(ctx, outline)
            if issues:
                outline = await ask(user + PART_ONE + "\n\nYour previous answer:\n" + json.dumps(outline)
                                    + "\nFix these problems:\n- " + "\n- ".join(issues))
                issues = self._outline_problems(ctx, outline)
                if issues:
                    raise ValueError("; ".join(issues[:4]))
            records = [r for r in outline.get("records") or [] if isinstance(r, dict) and r.get("name")]
            fixed = {c.id for c in spec.capabilities if c.kind == approvals.KIND}
            listed = listed_inputs(spec.goal)

            def given(rec: dict) -> bool:
                """Its schema is not the model's to write."""
                kind = (listed.get(rec["name"]) or rec.get("input") or {}).get("type")
                return rec.get("origin") in fixed or (rec.get("origin") == RUN_INPUT and kind not in
                                                      (None, "object", "array"))

            records = list(await asyncio.gather(*[
                _same(r) if given(r) else fields_of(r, outline) for r in records]))
            self.apply(ctx, {**outline, "records": copy.deepcopy(records)})
            issues = await self.apostconditions(ctx)
            wrong = {r["name"]: [i for i in issues if re.search(rf"'{re.escape(r['name'])}[.']", i)]
                     for r in records if not given(r)}
            if any(wrong.values()):
                records = list(await asyncio.gather(*[
                    fields_of(r, outline, wrong[r["name"]]) if wrong.get(r["name"]) else _same(r)
                    for r in records]))
                self.apply(ctx, {**outline, "records": copy.deepcopy(records)})
                issues = await self.apostconditions(ctx)
            if issues:
                ctx.metadata.setdefault("unresolved_postconditions", {})[self.name] = issues
                logger.warning("Data contract in parts still fails %d check(s): %s", len(issues), issues[:5])
            return "ok"
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            spec.data_contract = None
            unreachable = decision.server_unreachable(e)
            if unreachable:
                ctx.metadata["_unreachable_reason"] = unreachable
                return "unreachable"
            logger.error("Data contract in parts failed: %s", e, exc_info=True)
            return self._stop(ctx, "The data passed between the steps could not be defined "
                              f"({str(e)[:300] or type(e).__name__}). The plan was stopped, because steps built "
                              "without it do not fit together. Plan it again, or split the request into smaller "
                              "workflows.")

    def _outline_problems(self, ctx: PipelineContext, outline: dict) -> list[str]:
        """What is wrong with the names, origins and readers, before any field is written."""
        spec = ctx.workflow_spec
        listed = listed_inputs(spec.goal)
        records = {}
        for raw in outline.get("records") or []:
            if isinstance(raw, dict) and raw.get("name"):
                records[str(raw["name"])] = {
                    "origin": raw.get("origin"), "description": raw.get("description") or "", "input": raw.get("input"),
                    "schema": {"type": (listed.get(raw["name"]) or {}).get("type") or "object",
                               "items": {"type": "object"},
                               "properties": {"x": {"type": "string", "description": "x"}}}}
        bindings = {c["id"]: {"consumes": list(c.get("consumes") or []), "produces": c.get("produces")}
                    for c in outline.get("capabilities") or [] if isinstance(c, dict) and c.get("id")}
        run_inputs.settle(records, listed)
        run_inputs.add_documents(records, bindings)
        _settle_approvals(spec.capabilities, records, bindings)
        contract = {"records": records, "bindings": bindings}
        _fold_extra_records(spec.capabilities, contract)
        return check_contract(contract, spec.capabilities) + run_inputs.problems(contract, listed, {}, spec.goal)


async def _same(value: Any) -> Any:
    return value


def _holds_records(contract: Any) -> bool:
    return isinstance(contract, dict) and bool(contract.get("records"))


def _settle_approvals(capabilities: list, records: dict, bindings: dict) -> None:
    """Every approval produces one record, of the platform's fixed shape."""
    for cap in capabilities:
        if cap.kind != approvals.KIND or cap.id not in bindings:
            continue
        b = bindings[cap.id]
        name = b.get("produces")
        if not name:
            claimed = [n for n, r in records.items() if r.get("origin") == cap.id]
            name = claimed[0] if claimed else f"{cap.id}_decision"
            b["produces"] = name
        rec = records.setdefault(name, {"description": "", "origin": cap.id})
        if rec.get("origin") == cap.id:
            rec["schema"] = approvals.record_schema()
            rec["description"] = rec.get("description") or f"The reviewer's decision at '{cap.name}'"


def mark_optional(spec, steps: list[dict], entry: Optional[str]) -> dict[str, list[str]]:
    """Which consumed records a step may have to do without, from the planned graph.

    A record is optional for a step when the run can reach the step without its
    producer having run (another branch was taken), or when the run input need not be
    given. Kept in the contract, where the step's parameters are read from.
    """
    contract = contract_of(spec)
    if not contract:
        return {}
    by_id = {s["id"]: s for s in steps}

    def reached_without(step_id: str) -> set[str]:
        group = by_id[step_id].get("parallel_group")
        gone = {s["id"] for s in steps if group and s.get("parallel_group") == group} | {step_id}
        seen: set[str] = set()
        todo = [entry]
        while todo:
            current = todo.pop()
            if current in seen or current in gone or current not in by_id:
                continue
            seen.add(current)
            step = by_id[current]
            config = step.get("config") or {}
            todo += [*(step.get("next_steps") or []), config.get("true_step"), config.get("false_step")]
            if step.get("parallel_group"):
                todo += [s["id"] for s in steps if s.get("parallel_group") == step["parallel_group"]]
        return seen

    skipped = {s["id"]: reached_without(s["id"]) for s in steps}
    found: dict[str, list[str]] = {}
    for cap_id, binding in contract["bindings"].items():
        binding.pop("optional", None)
        if cap_id not in by_id:
            continue
        optional = []
        for name in binding.get("consumes") or []:
            rec = contract["records"].get(name) or {}
            origin = rec.get("origin")
            if origin == RUN_INPUT:
                if (rec.get("input") or {}).get("required", True) is False:
                    optional.append(name)
            elif origin in by_id and cap_id in skipped[origin]:
                optional.append(name)
        if optional:
            binding["optional"] = found[cap_id] = optional
    return found


# ── What the later layers read ─────────────────────────────────────────────


def contract_of(spec) -> Optional[dict]:
    c = getattr(spec, "data_contract", None)
    return c if isinstance(c, dict) and c.get("records") else None


def record_schema(spec, name: str) -> Optional[dict]:
    c = contract_of(spec)
    rec = (c or {}).get("records", {}).get(name)
    return rec.get("schema") if isinstance(rec, dict) and isinstance(rec.get("schema"), dict) else None


def record_ref(spec, name: str) -> Optional[str]:
    """The ``{{…}}`` reference a step uses to read record ``name``."""
    c = contract_of(spec)
    rec = (c or {}).get("records", {}).get(name)
    if not rec:
        return None
    if rec.get("origin") == RUN_INPUT:
        return f"{{{{{name}}}}}"
    return f"{{{{step_{rec['origin']}_output.{name}}}}}"


def output_schema_for(spec, cap_id: str) -> Optional[dict]:
    """The output a capability's step must return: ``{"<record>": <schema>}``."""
    c = contract_of(spec)
    produced = ((c or {}).get("bindings", {}).get(cap_id) or {}).get("produces")
    schema = record_schema(spec, produced) if produced else None
    if not schema:
        return None
    return {"type": "object", "properties": {produced: schema}, "required": [produced],
            "description": f"An object holding the '{produced}' record."}


def input_schema_for(spec, cap_id: str) -> Optional[dict]:
    """The parameters an activity for this capability takes: one per consumed record."""
    c = contract_of(spec)
    consumed = ((c or {}).get("bindings", {}).get(cap_id) or {}).get("consumes") or []
    optional = optional_records(spec, cap_id)
    props = {}
    for name in consumed:
        schema = record_schema(spec, name)
        if schema:
            props[name] = {**schema, "description": (c["records"][name].get("description")
                                                     or schema.get("description") or name)}
            if name in optional:
                props[name]["description"] += (". Absent when the run did not make it (another branch was "
                                               "taken, or it was not given): handle that case")
    if not props:
        return None
    return {"type": "object", "properties": props, "required": [n for n in props if n not in optional]}


def optional_records(spec, cap_id: str) -> list[str]:
    """The records this step may have to do without (``mark_optional``)."""
    return list((((contract_of(spec) or {}).get("bindings") or {}).get(cap_id) or {}).get("optional") or [])


def run_input_fields(spec) -> list[dict]:
    """The run-input records, as workflow input fields with their full nested schema."""
    c = contract_of(spec)
    out = []
    for name, rec in ((c or {}).get("records") or {}).items():
        if rec.get("origin") == RUN_INPUT and isinstance(rec.get("schema"), dict) and name != run_inputs.DOCUMENTS:
            out.append(run_inputs.form_field(name, rec))
    return out


def design_block(spec, cap) -> str:
    """For an agent's design: the records it reads and the exact record it must return."""
    c = contract_of(spec)
    if not c:
        return ""
    b = c.get("bindings", {}).get(cap.id) or {}
    consumed = {n: c["records"][n] for n in b.get("consumes") or [] if n in c["records"]}
    produced = b.get("produces")
    out = output_schema_for(spec, cap.id)
    parts = ["\n\n## DATA CONTRACT (mandatory)"]
    if consumed:
        parts.append("This agent is given these records:\n" + fit_json(
            {n: {"description": r.get("description"), "schema": r.get("schema")} for n, r in consumed.items()},
            20000))
    if out:
        parts.append(f"It must answer with exactly this JSON object (the '{produced}' record):\n"
                     + fit_json(out, 40000)
                     + "\nWrite into agent_instructions that the final answer is this JSON object, "
                       "field for field, and set output_contract_detail to the same structure.")
    return "\n".join(parts)


def _has_rows(schema) -> bool:
    """Whether a record holds a list of objects anywhere."""
    if not isinstance(schema, dict):
        return False
    items = schema.get("items")
    return ((isinstance(items, dict) and isinstance(items.get("properties"), dict)) or _has_rows(items)
            or any(_has_rows(v) for v in (schema.get("properties") or {}).values()))


#: Added to the instructions of an agent that returns rows. The o2c reader left out
#: whole sheets and named the fields after the printed headings.
ROW_RULES = """

## Rows
- Read every page, sheet and table you are given, to its end. Return every row, in order. Never \
shorten, sample or summarise a list, and never write "..." for the rest.
- Name each field as the answer's schema names it, not as the document's heading does.
- Copy values exactly, codes and leading zeros included. Use null for a value you cannot read; never \
guess one.
- Before answering, count the rows of each table in the source and in your answer. They must match."""


def row_rules(spec, cap_id: str) -> str:
    """Rules for an agent whose record holds rows; "" for any other agent."""
    return ROW_RULES if _has_rows(output_schema_for(spec, cap_id)) else ""


def wiring_block(spec) -> str:
    """For the data-flow decision: how every record is read, step by step."""
    c = contract_of(spec)
    if not c:
        return ""
    rows = {}
    for cap_id, b in c.get("bindings", {}).items():
        rows[cap_id] = {
            "reads": {n: record_ref(spec, n) for n in b.get("consumes") or []},
            "returns": b.get("produces"),
        }
    return ("\n\nDATA CONTRACT — every step reads and returns exactly these records. Use these "
            "references verbatim in templates and arguments; a field inside a record is read as "
            "<reference without braces>.<field>:\n" + fit_json(rows, 8000))
