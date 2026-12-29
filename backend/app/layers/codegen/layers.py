"""
The code-requirement layers, R1–R8.

    R1 NeedNormalisation   free text → a structured need (skipped when the
                           caller already has structure)
    R2 PolicyGate          review rules and the safety blocklist
    R3 ReuseResolution     an existing tool/activity of the same purpose?
    R4 SpecAuthoring       author the SynthesisSpec v2              ┐
    R5 ContractBinding     does it fit its neighbours?              │ loop, with
    R6 SpecPreflight       schemas, examples, names                 │ bounded
    R4b CredentialCheck    is every credential it names available?  │
    R7 SubmitAndTrack      build it on the tool service             │ re-authoring
    R7b SmokeTest          run it for real; roll back a broken build┘
    R8 BindAndRefresh      make it visible to the rest of the platform

Each layer answers one question and records its answer on the context. A
layer that settles the outcome calls ``ctx.finish(...)``; the pipeline stops
there.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app import progress
from app.core.decision import decide, parse_json
from app.core.specs import CodeNeed, CodeRequirement, CodeResolution
from app.layers.codegen import preflight
from app.layers.codegen.profiles import RequirementProfile, snake

logger = logging.getLogger(__name__)

# ── Measured progress ───────────────────────────────────────────────────────
#
# A build's stages always run in this order, so where a stage starts is where
# the build has got to. The tool service's own build (``build`` events) is
# measured inside its band from what it reports: its stages, which attempt
# of how many it is on, and how many test cases the attempt passed.

_STAGE_AT = {
    "normalise": 0.03, "policy_gate": 0.06, "reuse": 0.10, "author": 0.15, "contract": 0.25,
    "preflight": 0.28, "credentials": 0.30, "submit": 0.33,
    "smoke": 0.90, "rollback": 0.95, "corrected": 0.97,
}
_BUILD_BAND = (0.35, 0.88)
_BUILD_AT = {"intake": 0.05, "test_plan": 0.15, "review": 0.90, "done": 1.0}
#: Within the service's build, its generate → verify attempts span this.
_ATTEMPTS_BAND = (0.20, 0.85)
_ATTEMPT = re.compile(r"attempt (\d+)/(\d+)")

#: How many times a rejected specification is sent back to its author, across
#: contract, pre-flight and tool-service rejections together.
MAX_REAUTHORS = 2


@dataclass
class RequirementContext:
    need: CodeNeed
    profile: RequirementProfile
    client: Any
    on_event: Optional[Callable[[dict], None]] = None
    catalogue: Optional[list[dict]] = None   # every tool, all purposes
    normalised: dict = field(default_factory=dict)
    requirement: Optional[CodeRequirement] = None
    issues: list[str] = field(default_factory=list)
    reauthors: int = 0
    build: Optional[dict] = None             # the tool service's answer
    resolution: Optional[CodeResolution] = None
    #: The last requirement that passed contract and pre-flight checks — kept
    #: so a build that fails for reasons other than its spec can be retried
    #: at run time from exactly this.
    valid_requirement: Optional[dict] = None
    #: Problems from the last smoke test, when the build itself was broken.
    smoke_problems: list[str] = field(default_factory=list)
    #: Inputs a rebuilt version must run without error (the input it failed on).
    must_succeed: list[dict] = field(default_factory=list)
    #: The build's credential view (``app.build_prereqs.code_check.CodeCheck``):
    #: names already settled, and a way to ask about new ones. None: nobody to ask.
    code_check: Any = None
    #: The tool service's attempt budget, read from its "attempt n/m" lines.
    attempt_budget: int = 1
    #: A build that could not reproduce a worked example was sent back to the author once.
    example_reauthored: bool = False

    def _fraction(self, stage: str, message: str, data: dict) -> Optional[float]:
        if stage != "build":
            return _STAGE_AT.get(stage)
        build_stage = str(data.get("build_stage") or "")
        detail = data.get("data") if isinstance(data.get("data"), dict) else {}
        inner: Optional[float] = _BUILD_AT.get(build_stage)
        lo, hi = _ATTEMPTS_BAND
        m = _ATTEMPT.search(message or "")
        if m:
            attempt, self.attempt_budget = int(m.group(1)), max(1, int(m.group(2)))
            inner = lo + (hi - lo) * (attempt - 1) / self.attempt_budget
        elif build_stage == "verify" and detail.get("attempt"):
            attempt = int(detail["attempt"])
            total = int(detail.get("total") or 0)
            done = 1.0 if detail.get("ok") else (int(detail.get("passed") or 0) / total if total else 0.5)
            inner = lo + (hi - lo) * (attempt - 1 + done) / self.attempt_budget
        if inner is None:
            return None
        return _BUILD_BAND[0] + (_BUILD_BAND[1] - _BUILD_BAND[0]) * min(1.0, inner)

    def emit(self, stage: str, message: str, **data) -> None:
        logger.info("[codegen:%s] %s: %s", self.need.name_hint or self.need.purpose, stage, message)
        fraction = self._fraction(stage, message, data)
        noun = self.need.name_hint or self.need.purpose
        progress.report(f"{noun}: {message}"[:300] if message else None,
                        done=fraction, total=1.0 if fraction is not None else None)
        if self.on_event:
            try:
                self.on_event({"stage": stage, "message": message, **data})
            except Exception:  # noqa: BLE001 — progress never breaks the pipeline
                logger.debug("codegen progress callback failed", exc_info=True)

    def finish(self, status: str, message: str = "", **fields) -> CodeResolution:
        req = self.requirement
        self.resolution = CodeResolution(
            status=status, message=message, purpose=self.need.purpose,
            name=fields.pop("name", req.name if req else self.need.name_hint),
            requirement=req,
            output_schema=fields.pop("output_schema", req.output_schema if req else None),
            **fields,
        )
        return self.resolution


# ── R1 ──────────────────────────────────────────────────────────────────────


class NeedNormalisationLayer:
    name = "need_normalisation"

    async def run(self, ctx: RequirementContext) -> None:
        need = ctx.need
        cap = need.capability or {}
        if cap or need.draft:
            # Already structured by the caller — no model call.
            ctx.normalised = {
                "name": snake(need.name_hint or cap.get("name") or need.draft.get("name") or ""),
                "summary": cap.get("purpose") or need.intent or need.draft.get("description", ""),
                "inputs": list(cap.get("inputs") or []),
                "outputs": list(cap.get("outputs") or []),
            }
            return
        if not need.intent:
            ctx.finish("failed", "Nothing to build: the request is empty.")
            return

        from app.prompts_codegen import NEED_NORMALISE_SYSTEM

        try:
            raw = await decide(ctx.client, route="need_normalise", system=NEED_NORMALISE_SYSTEM,
                               user=f"Purpose: {ctx.profile.noun}\nRequest: {need.intent}",
                               phase="normalise need")
            ctx.normalised = parse_json(raw, {}) or {}
        except Exception as e:  # noqa: BLE001 — authoring can work from the raw text
            logger.warning("Need normalisation failed (continuing with raw text): %s", e)
            ctx.normalised = {"summary": need.intent}
        if not need.name_hint and ctx.normalised.get("name"):
            need.name_hint = snake(ctx.normalised["name"])
        ctx.emit("normalise", ctx.normalised.get("summary") or need.intent)


# ── R2 ──────────────────────────────────────────────────────────────────────


class PolicyGateLayer:
    name = "policy_gate"

    async def run(self, ctx: RequirementContext) -> None:
        need = ctx.need

        # "Reviewed tools only" forbids building agent tools on demand. It is
        # checked here, before any agent exists to attach it to — which is why
        # only the always-on form of the rule can take effect.
        if need.purpose == "tool":
            try:
                from app.rules import store as rules_store

                rule = next((r for r in rules_store.always_on_rules("agent")
                             if r["type"] == "reviewed_tools_only"), None)
            except Exception:  # noqa: BLE001 — the rules store is optional here
                rule = None
            if rule:
                ctx.finish("blocked", f"Rule '{rule['name']}' allows reviewed tools only.",
                           reason=f"rule:{rule['id']}")
                return

        if need.origin == "runtime":
            return  # a stored requirement already passed this gate when it was authored

        # Tool safety rules (Settings → Tool safety). Only the rules switched on
        # for this point are checked; with none on — the default — there is
        # nothing to screen and no model call is made.
        from app.safety import apply as safety, store as safety_store

        point = safety.screen_point(need.purpose, need.origin)
        rules = safety_store.rules_for(point)
        if not rules:
            ctx.emit("policy_gate", "No tool safety rules apply here — not screened.")
            return

        text = json.dumps({"intent": need.intent, "normalised": ctx.normalised,
                           "draft": need.draft, "user_guidance": need.guidance}, default=str)
        try:
            raw = await decide(ctx.client, route="policy_gate", system=safety.screen_prompt(rules),
                               user=text, phase="policy gate")
            verdict = parse_json(raw, None)
        except Exception as e:  # noqa: BLE001
            verdict = None
            logger.warning("Policy gate unavailable: %s", e)
        ruling = safety.judge(rules, verdict)
        for warning in ruling["warnings"]:
            ctx.emit("policy_gate", f"Safety warning — {warning}")
        if ruling["blocked"]:
            ctx.finish("blocked", ruling["reason"],
                       reason="policy" if isinstance(verdict, dict) else "policy_unavailable")


# ── R3 ──────────────────────────────────────────────────────────────────────


class ReuseResolutionLayer:
    name = "reuse_resolution"

    async def run(self, ctx: RequirementContext) -> None:
        if ctx.need.origin == "runtime":
            return
        candidates = [t for t in (ctx.catalogue or []) if ctx.profile.in_catalogue(t)]
        contract = getattr(ctx.need, "contract", None) or {}
        if contract and candidates:
            # Only an activity that already fits the workflow's records can be
            # reused, and that is a deterministic check. Asking the model about
            # the whole catalogue (a 60–95k-character prompt, once per activity)
            # to then refuse its choice here was most of a minute each time.
            candidates = [t for t in candidates if not contract_misfit(contract, t)]
        if not candidates:
            return

        from app.prompts_codegen import REUSE_EXTRA_ACTIVITY, REUSE_EXTRA_TOOL, REUSE_SYSTEM

        system = (REUSE_SYSTEM.replace("{noun}", ctx.profile.noun)
                  .replace("{extra}", REUSE_EXTRA_ACTIVITY if ctx.need.purpose == "activity"
                           else REUSE_EXTRA_TOOL))
        listing = [_catalogue_entry(t) for t in candidates]
        user = (f"## Needed\n{json.dumps({'intent': ctx.need.intent, **ctx.normalised, 'capability': ctx.need.capability}, indent=2, default=str)}\n\n"
                f"## Existing {ctx.profile.noun}s\n{json.dumps(listing, indent=2, default=str)}")
        try:
            raw = await decide(ctx.client, route="reuse_resolution", system=system, user=user,
                               phase="reuse resolution")
            data = parse_json(raw, {}) or {}
        except Exception as e:  # noqa: BLE001 — building a duplicate beats failing
            logger.warning("Reuse resolution failed (will build): %s", e)
            return

        by_name = {c["name"]: c for c in listing}
        name = str(data.get("existing_name") or "").strip()
        if str(data.get("action", "")).lower() == "exists" and name in by_name:
            entry = by_name[name]
            raw_tool = next((t for t in candidates if _catalogue_entry(t).get("name") == name), {})
            misfit = contract_misfit(getattr(ctx.need, "contract", None) or {}, raw_tool)
            if misfit:
                # Does the job, but not to the workflow's data contract: reusing it
                # would need a mapping every time. Build one that fits instead.
                ctx.emit("reuse", f"'{name}' does this, but does not fit the data contract "
                                  f"({'; '.join(misfit[:3])}) — building one that does")
                return
            ctx.emit("reuse", f"reusing '{name}' — {data.get('reason', '')}")
            ctx.finish("reused", str(data.get("reason") or ""), name=name,
                       version=entry.get("version"), tool_id=entry.get("tool_id"),
                       output_schema=entry.get("output_schema"),
                       reason=str(data.get("reason") or ""))


def _record_misfit(have: Any, want: Any, where: str, problems: list[str], *, depth: int = 0) -> None:
    """Every field ``want`` requires is a field ``have`` guarantees (required),
    at every depth — records nested in records and in lists included.

    For an input, ``have`` is the contract's record (what the step is given) and
    ``want`` the activity's parameter (what its code needs); for an output,
    ``have`` is the activity's output and ``want`` the contract's record."""
    if depth > 8 or not isinstance(have, dict) or not isinstance(want, dict):
        return
    if isinstance(want.get("items"), dict) or isinstance(have.get("items"), dict):
        _record_misfit(have.get("items"), want.get("items"), f"{where}[]", problems, depth=depth + 1)
        return
    have_props = have.get("properties")
    want_props = want.get("properties") if isinstance(want.get("properties"), dict) else {}
    if not isinstance(have_props, dict) or not have_props:
        return  # an undeclared record: nothing to compare
    guaranteed = set(have.get("required") or [])
    absent = [f for f in want.get("required") or [] if f not in have_props]
    optional = [f for f in want.get("required") or [] if f in have_props and f not in guaranteed]
    if absent:
        problems.append(f"{where} needs {', '.join(absent)}, which the other side does not have "
                        f"(it has {', '.join(sorted(have_props)[:12])})")
    if optional:
        problems.append(f"{where} needs {', '.join(optional)}, which the other side may leave out")
    if want.get("additionalProperties") is False and want_props:
        extra = sorted(set(have_props) - set(want_props))
        if extra:
            problems.append(f"{where} refuses fields it would be given: {', '.join(extra[:12])}")
    for name, sub in want_props.items():
        if name in have_props:
            _record_misfit(have_props[name], sub, f"{where}.{name}", problems, depth=depth + 1)


def contract_misfit(contract: dict, tool: dict) -> list[str]:
    """Why an existing activity cannot serve a contract-bound step; [] when it fits.

    Inputs: it must take every consumed record, and every field it *requires*
    of that record — at any depth, list items included — must be one the
    record always carries. (An activity built for another plan's record —
    ``order_id`` where this one has ``order_no``, ``lines[].line_id`` where it
    has ``line_no`` — would fail every call with an input-schema error.)
    Outputs: it must return the produced record with every field the contract
    requires of it, at any depth.
    """
    if not contract:
        return []
    fn = (tool.get("schema") or {}).get("function", {}) if isinstance(tool.get("schema"), dict) else {}
    parameters = fn.get("parameters") or {}
    params = parameters.get("properties") or {}
    out = (tool.get("output_schema") or {}).get("properties") or {}
    problems: list[str] = []
    contract_in = (contract.get("input_schema") or {}).get("properties") or {}

    for name, schema in contract_in.items():
        if name not in params:
            problems.append(f"takes no '{name}'")
        else:
            _record_misfit(schema, params[name], f"its parameter '{name}'", problems)
    for name in parameters.get("required") or []:
        if name not in contract_in:
            problems.append(f"requires the parameter '{name}', which the step is not given")
    for name, schema in ((contract.get("output_schema") or {}).get("properties") or {}).items():
        if name not in out:
            problems.append(f"returns no '{name}'")
        else:
            _record_misfit(out[name], schema, f"its returned '{name}'", problems)
    return problems


def _catalogue_entry(tool: dict) -> dict:
    fn = (tool.get("schema") or {}).get("function", {}) if isinstance(tool.get("schema"), dict) else {}
    params = fn.get("parameters") or {}
    return {
        "name": fn.get("name") or tool.get("name"),
        "description": fn.get("description", ""),
        "parameters": params.get("properties", {}),
        "required": params.get("required", []),
        "output_schema": tool.get("output_schema"),
        "version": tool.get("version_no"),
        "tool_id": tool.get("id"),
    }


# ── R4 ──────────────────────────────────────────────────────────────────────


class SpecAuthoringLayer:
    name = "spec_authoring"

    async def run(self, ctx: RequirementContext) -> None:
        user = ctx.profile.author_user(need=ctx.need, normalised=ctx.normalised,
                                       issues=ctx.issues, previous=ctx.requirement)
        ctx.emit("author", ("re-authoring after: " + "; ".join(ctx.issues)[:300]) if ctx.issues
                 else f"writing the {ctx.profile.noun} specification")
        try:
            from app.layers.codegen import v3 as contract_v3
            from app.prompts_codegen import for_contract
            from app.safety import apply as safety

            system = for_contract(ctx.profile.author_system, contract_v3.enabled())
            raw = await decide(ctx.client, route="spec_author",
                               system=safety.apply(system, "spec_authoring"),
                               user=user, phase="spec authoring")
            data = parse_json(raw, None)
        except Exception as e:  # noqa: BLE001
            from app.services.workflow_engine.failures import text_of

            ctx.finish("failed", f"Could not author the specification: {text_of(e)}")
            return
        if not isinstance(data, dict):
            ctx.finish("failed", "The specification author returned no usable JSON.")
            return
        ctx.requirement = requirement_from_answer(data, ctx.need, ctx.normalised)
        from app.layers.codegen import v3

        v3.apply(ctx.requirement, ctx.need)
        ctx.issues = []


def requirement_from_answer(data: dict, need: CodeNeed, normalised: dict) -> CodeRequirement:
    """A CodeRequirement from the author's JSON, tolerating v1-style fields."""
    input_schema = data.get("input_schema")
    if not isinstance(input_schema, dict):
        params = data.get("parameters") or {}
        if isinstance(params, dict) and "properties" not in params:
            params = {"type": "object", "properties": params}
        input_schema = dict(params) if isinstance(params, dict) else {}
        if isinstance(data.get("required"), list):
            input_schema["required"] = data["required"]
    return CodeRequirement(
        name=str(data.get("name") or need.name_hint or normalised.get("name") or ""),
        description=str(data.get("description") or normalised.get("summary") or need.intent),
        purpose=need.purpose,
        kind=str(data.get("kind") or "pure"),
        input_schema=input_schema,
        output_schema=data.get("output_schema") if isinstance(data.get("output_schema"), dict) else None,
        examples=with_fixed_examples(need, data.get("examples")),
        api_details=str(data.get("api_details") or ""),
        secrets=list(data.get("secrets") or []),
        side_effects=str(data.get("side_effects") or "none"),
        http_fixtures=[f for f in (data.get("http_fixtures") or []) if isinstance(f, dict)],
        origin=need.origin,
        checks=clean_checks(data.get("checks")),
        industry_knowledge=[dict(i) for i in need.industry_knowledge or []],
        industry_refs=_industry_refs(data, need),
        process_stage=str(getattr(need, "process_stage", "") or ""),
        process_refs=_process_refs(data, need),
        requirements=[dict(i) for i in getattr(need, "requirements", None) or []],
        requirement_refs=_requirement_refs(data.get("requirement_refs"), need),
        requirements_not_applied=_not_applied(data.get("requirements_not_applied"), need),
        example_disputes=_disputes(data.get("example_disputes"), need),
        workflow_context=str(getattr(need, "workflow_context", "") or ""),
        regression_inputs=[dict(i) for i in getattr(need, "real_inputs", None) or []],
    )


def _input_key(example: dict) -> str:
    return json.dumps(example.get("input"), sort_keys=True, default=str)


def with_fixed_examples(need: CodeNeed, authored) -> list[dict]:
    """The need's fixed examples first, exactly as given, then the author's own
    examples whose input none of them already has."""
    fixed = [json.loads(json.dumps(e, default=str))
             for e in getattr(need, "examples", None) or [] if isinstance(e, dict)]
    taken = {_input_key(e) for e in fixed}
    own = [e for e in (authored or []) if isinstance(e, dict) and _input_key(e) not in taken]
    return fixed + own


def keep_corrections(need: CodeNeed, sent: list, build: dict) -> int:
    """Fixed examples the tool service's reference check corrected take the correction.

    A fixed example comes from the approved example runs, and its numbers were
    written by a model planning the runs, not computed. When an independent
    reference implementation and the generated code agree on another value, that
    value is right; without this, every re-author and retry put the planned value
    back and failed on it again until the activity was deferred. ``sent``: the
    examples the build was given (``example_N`` is the Nth). Returns how many
    changed.
    """
    report = build.get("report") if isinstance(build.get("report"), dict) else {}
    corrections = build.get("corrected_examples") or report.get("corrected_examples") or []
    fixed = getattr(need, "examples", None)
    if not corrections or not fixed:
        return 0
    at = {_input_key(e): i for i, e in enumerate(fixed) if isinstance(e, dict)}
    kept = 0
    for c in corrections:
        if not isinstance(c, dict) or not isinstance(c.get("now"), dict):
            continue
        try:
            n = int(str(c.get("case_id") or "").rsplit("_", 1)[-1])
        except ValueError:
            continue
        if not 1 <= n <= len(sent) or not isinstance(sent[n - 1], dict):
            continue
        i = at.get(_input_key(sent[n - 1]))
        if i is None:
            continue
        merged = _merged(fixed[i].get("output"), c["now"])
        if merged != fixed[i].get("output"):
            fixed[i] = {**fixed[i], "output": merged}
            kept += 1
    return kept


def release_disputed(need: CodeNeed, sent: list, build: dict) -> int:
    """Drop the fixed examples a failed build could still not reproduce. Returns how many.

    The tool service has already arbitrated (an independent reference
    implementation) and corrected what it could. What is left is a judgement the
    planned run made and the code did not (how text is escaped, what counts as an
    issue). Holding the step to it left the activity unbuilt, and every step after
    it ran on nothing. Released, the author writes the example for that input from
    the rules; the chain check and the dry run still hold the step to the runs.
    """
    if build.get("status") not in ("failed", "spec_invalid"):
        return 0
    fixed = getattr(need, "examples", None)
    report = build.get("report") if isinstance(build.get("report"), dict) else {}
    disputed = {str(c.get("case_id")) for c in report.get("cases") or []
                if isinstance(c, dict) and not c.get("ok") and "worked example" in str(c.get("detail") or "")}
    rulings = {str(a.get("case_id")): a.get("outcome") for a in report.get("arbitration") or []
               if isinstance(a, dict)}
    # The reference check confirmed these examples: the code is wrong, they stay.
    disputed = {c for c in disputed if rulings.get(c) != "code_wrong"}
    disputed |= {c for c, outcome in rulings.items() if outcome == "ambiguous"}
    if not fixed or not disputed:
        return 0
    keys = set()
    for case_id in disputed:
        try:
            n = int(case_id.rsplit("_", 1)[-1])
        except ValueError:
            continue
        if 1 <= n <= len(sent) and isinstance(sent[n - 1], dict):
            keys.add(_input_key(sent[n - 1]))
    before = len(fixed)
    fixed[:] = [e for e in fixed if not (isinstance(e, dict) and _input_key(e) in keys)]
    return before - len(fixed)


def _merged(was: Any, now: Any) -> Any:
    """``now`` laid over ``was``: fields ``now`` does not state keep their value."""
    if isinstance(was, dict) and isinstance(now, dict):
        return {**was, **{k: _merged(was.get(k), v) for k, v in now.items()}}
    return now


def _disputes(raw, need: CodeNeed) -> list[dict]:
    count = len(getattr(need, "examples", None) or [])
    out = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        try:
            n = int(entry.get("example"))
        except (TypeError, ValueError):
            continue
        reason = str(entry.get("reason") or "").strip()[:300]
        if 1 <= n <= count and reason:
            out.append({"example": n, "reason": reason})
    return out


def _given_requirements(need: CodeNeed) -> set[str]:
    return {str(i.get("id")) for i in getattr(need, "requirements", None) or [] if i.get("id")}


def _requirement_refs(raw, need: CodeNeed) -> list[str]:
    """The ``req:…`` ids the author applied — only ones it was given."""
    given = _given_requirements(need)
    out: list[str] = []
    for r in raw if isinstance(raw, list) else []:
        ref = str(r.get("ref") if isinstance(r, dict) else r or "").strip().strip("[]")
        if ref and not ref.startswith("req:"):
            ref = "req:" + ref
        if ref in given and ref not in out:
            out.append(ref)
    return out


def _not_applied(raw, need: CodeNeed) -> list[dict]:
    given = _given_requirements(need)
    out = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        [ref] = _requirement_refs([entry.get("ref")], need) or [None]
        reason = str(entry.get("reason") or "").strip()[:300]
        if ref in given and reason:
            out.append({"ref": ref, "reason": reason})
    return out


def requirement_issues(req: CodeRequirement) -> list[str]:
    """Rules, formulas and thresholds given to the author that it neither applied
    nor explained — sent back to it before any code is generated."""
    from app.requirements.ledger import CODE_TYPES

    handled = set(req.requirement_refs) | {e["ref"] for e in req.requirements_not_applied}
    missing = [i for i in req.requirements
               if i.get("type") in CODE_TYPES and i.get("id") not in handled]
    return [f"Requirement {i['id']} ({i['type']}: \"{str(i.get('text', ''))[:160]}\") is not applied. "
            "Put it in the logic and add a worked example that shows it, then list it in "
            "requirement_refs — or list it in requirements_not_applied with the reason."
            for i in missing[:10]]


def _process_refs(data: dict, need: CodeNeed) -> list[str]:
    """The process refs the author applied — only ones its stage text gave it."""
    text = getattr(need, "process_stage", "") or ""
    if not text:
        return []
    from app.process import pipeline as process_knowledge

    return process_knowledge.applied_refs(text, data.get("process_refs"))


def _industry_refs(data: dict, need: CodeNeed) -> list[str]:
    """The ``industry:N`` refs the author applied — only ones it was given."""
    given = {str(i.get("ref")) for i in need.industry_knowledge or [] if i.get("ref")}
    out: list[str] = []
    for r in data.get("industry_refs") or [] if isinstance(data.get("industry_refs"), list) else []:
        ref = str(r.get("ref") if isinstance(r, dict) else r or "").strip().strip("[]")
        if ref in given and ref not in out:
            out.append(ref)
    return out


def clean_checks(raw) -> list[dict]:
    """The rules a checking activity enforces: ``[{"code", "requirement"}]``, at most 12."""
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip()[:80]
        requirement = str(item.get("requirement") or "").strip()[:300]
        if requirement:
            out.append({"code": code or f"check_{len(out) + 1}", "requirement": requirement})
    return out[:12]


# ── R5 / R6 ────────────────────────────────────────────────────────────────


class ContractBindingLayer:
    name = "contract_binding"

    async def run(self, ctx: RequirementContext) -> None:
        issues = ctx.profile.bind_contract(ctx.need, ctx.requirement)
        if issues:
            ctx.issues.extend(issues)
            ctx.emit("contract", "; ".join(issues)[:400])


class SpecPreflightLayer:
    name = "spec_preflight"

    async def run(self, ctx: RequirementContext) -> None:
        taken = {str(t.get("name")) for t in (ctx.catalogue or []) if t.get("name")}
        # A runtime recovery or a rebuild replaces a version of this very name.
        keep = ctx.need.origin in ("runtime", "feedback")
        preflight.normalise(ctx.requirement, taken, keep_name=keep)
        issues = preflight.check(ctx.requirement) + ctx.profile.preflight(ctx.requirement)
        unapplied = requirement_issues(ctx.requirement)
        if unapplied:
            if keep or ctx.reauthors >= MAX_REAUTHORS:
                # A stored requirement is rebuilt as it is, and the last attempt
                # is not failed for this alone: built, with the gap on record.
                ctx.emit("requirements", "not applied: " + "; ".join(unapplied)[:400])
            else:
                issues += unapplied
        if ctx.requirement.example_disputes:
            # The approved runs stay the examples: the tool service checks each
            # one independently and corrects it if the code's rules disagree.
            ctx.emit("example_disputes", "; ".join(
                f"example {d['example']}: {d['reason']}" for d in ctx.requirement.example_disputes)[:400])
        if issues:
            ctx.issues.extend(issues)
            ctx.emit("preflight", "; ".join(issues)[:400])


# ── R4b ─────────────────────────────────────────────────────────────────────


class CredentialCheckLayer:
    """Before code is generated: can every credential the spec names be supplied?

    Each name in ``secrets`` must be settled for this build, usable in the
    vault, or in the Tool Service's environment. The rest are asked about
    (``app.build_prereqs.code_check``). What the user chose changes the spec:

    * a vault entry under another name — the spec is renamed to it;
    * proceed without the service — the spec goes back to its author, told to
      do without it (and what to do instead);
    * add it later — built as is; it reports a configuration error until then;
    * stop — nothing is built (``blocked``).
    """

    name = "credential_check"

    async def run(self, ctx: RequirementContext) -> None:
        from app.config import settings

        req = ctx.requirement
        if (not settings.PREREQ_CODE_CHECK or req is None or not req.secrets
                or ctx.need.origin in ("runtime", "feedback")):
            return
        from app.build_prereqs.code_check import CodeCheck

        check = ctx.code_check or CodeCheck(None)
        names = [n for n in dict.fromkeys(req.secrets) if n]
        if all(check.settled(n) for n in names):
            # Settled for an earlier need of this build: apply the same outcome
            # (a rename, a skip) without asking again.
            choice, items = "continue", [check.settled(n) for n in names]
        else:
            ctx.emit("credentials", f"checking credentials: {', '.join(names)}")
            choice, items = await check.settle(
                names, subject=req.name or ctx.need.name_hint or ctx.profile.noun,
                why=f"The {ctx.profile.noun} '{req.name}' reads it: {req.api_details[:200]}")
        if choice != "continue":
            ctx.finish("blocked",
                       "Not built: you stopped it at the credential check." if choice == "cancel"
                       else "Not built: it needs " + ", ".join(names) + " and nobody could be "
                            "asked. Add them in Settings → Vault and build it again.",
                       reason="prerequisites")
            return

        renamed: dict[str, str] = {}
        dropped: list[str] = []
        for item in items:
            if item.status == "vault" and item.secret_name and item.secret_name != item.key:
                renamed[item.key] = item.secret_name
            elif item.status == "skipped":
                dropped.append(item.key)
                instead = item.instruction or item.alternative
                ctx.need.guidance.append(
                    f"Do not use {item.key} or the service that needs it ({item.label}); the user "
                    f"chose to proceed without it." + (f" Instead: {instead}" if instead else ""))
        if renamed:
            req.secrets = [renamed.get(n, n) for n in req.secrets]
            for old, new in renamed.items():
                req.api_details = req.api_details.replace(old, new)
            ctx.emit("credentials", "using vault entries " + ", ".join(
                f"{new} for {old}" for old, new in renamed.items()))
        if dropped:
            ctx.issues.append("The user chose to proceed without " + ", ".join(dropped)
                              + ": rewrite the specification so it needs none of them — follow "
                                "the user's guidance on what to do instead.")
            ctx.emit("credentials", "re-authoring without " + ", ".join(dropped))


# ── R7 ──────────────────────────────────────────────────────────────────────


class SubmitAndTrackLayer:
    name = "submit"

    async def run(self, ctx: RequirementContext) -> None:
        from app.services.tool_resolver import tool_resolver

        req = ctx.requirement
        ctx.emit("submit", f"building {ctx.profile.noun} '{req.name}'")

        def relay(event: dict) -> None:
            ctx.emit("build", str(event.get("message", ""))[:300],
                     build_stage=event.get("stage"), data=event.get("data"))

        from app.layers.codegen import v3

        copy_set = None
        if req.contract == "v3" and req.ports:
            req.test_gateway, copy_set = await asyncio.to_thread(v3.test_gateway, req)
            if req.test_gateway:
                ctx.emit("submit", f"testing through the gateway in {req.test_gateway['mode']} mode")
        try:
            ctx.build = await tool_resolver.run_synthesis(req.as_request(with_gateway=True), on_event=relay)
        finally:
            req.test_gateway = {}
            await asyncio.to_thread(v3.release, copy_set)
        kept = keep_corrections(ctx.need, req.examples or [], ctx.build)
        if kept:
            ctx.emit("corrected", f"{kept} fixed worked example(s) take the tool service's "
                                  f"correction for every later attempt")
        released = release_disputed(ctx.need, req.examples or [], ctx.build)
        if released:
            ctx.emit("author", f"{released} fixed worked example(s) released: neither the code nor "
                               f"the tool service's reference check reproduces them — the author "
                               f"writes those inputs' examples from the rules")
        status = ctx.build.get("status")
        if status == "spec_invalid":
            ctx.issues.extend(ctx.build.get("issues") or [ctx.build.get("message", "spec rejected")])
        elif status == "failed" and not ctx.example_reauthored and ctx.reauthors < MAX_REAUTHORS:
            mismatches = example_mismatches(ctx.build)
            if mismatches:
                # The code never matched a worked example. The example may be the
                # problem (a value it cannot compute, text it cannot reproduce):
                # its author gets one chance to correct it before the build fails.
                ctx.example_reauthored = True
                ctx.emit("author", "the code could not reproduce a worked example — "
                                   "sending the examples back to be checked")
                ctx.issues.append(
                    "The generated code could not reproduce these worked example outputs: "
                    + "; ".join(mismatches)
                    + ". Recompute each stated value from the description step by step and correct "
                      "it; leave out any output field whose exact value cannot be computed "
                      "deterministically (composed text, wording).")


def example_mismatches(build: dict, limit: int = 3) -> list[str]:
    """What a failed build's code returned against the worked examples it could not match."""
    report = build.get("report") if isinstance(build.get("report"), dict) else {}
    out = []
    for case in report.get("cases") or []:
        if not isinstance(case, dict) or case.get("ok"):
            continue
        detail = str(case.get("detail") or "")
        if "worked example" not in detail:
            continue
        out.append(f"{case.get('case_id')}: {detail.splitlines()[0][:400]}")
    message = str(build.get("message") or "")
    stages = [a.get("stage") for a in report.get("attempts") or [] if isinstance(a, dict)]
    if not out and ("last stage: example_mismatch" in message
                    or (stages and stages[-1] == "example_mismatch")):
        out.append(message[:400])
    return out[:limit]


# ── R7b ─────────────────────────────────────────────────────────────────────


class SmokeTestLayer:
    """Run the version just built through the real execution path.

    A broken build is rolled back (rejected, so the previous approved version
    is active again and the next attempt rebuilds instead of reusing it), and
    its failures go back to the author as issues like any other rejection.
    """

    name = "smoke_test"

    async def run(self, ctx: RequirementContext) -> None:
        from app.layers.codegen.smoke import roll_back, smoke_test, smoke_testable

        build = ctx.build or {}
        ctx.smoke_problems = []
        if build.get("status") != "approved" or not build.get("tool_id"):
            return  # nothing installed to run (pending approval, or failed)
        if not smoke_testable(ctx.requirement):
            return

        try:
            from app.services.tool_registry import refresh_dynamic_tools

            await refresh_dynamic_tools()
        except Exception as e:  # noqa: BLE001 — execution goes to the tool service directly
            logger.debug("registry refresh before smoke test failed: %s", e)

        ctx.emit("smoke", f"running '{build.get('tool_name')}' v{build.get('version')} "
                          f"against its worked examples")
        from app.layers.codegen.smoke import RunnerUnavailable

        try:
            problems = await smoke_test(ctx.requirement, build)
            if ctx.must_succeed:
                from app.layers.codegen.smoke import must_run

                ctx.emit("smoke", "running it on the input it failed on before")
                problems += await must_run(build, ctx.must_succeed)
        except RunnerUnavailable as e:
            # The platform failed, not the code: keep the version (it passed its
            # tests, and the next build reuses it) and stop, without re-authoring.
            ctx.emit("smoke", f"not run: the runner could not start it — {e}")
            ctx.build = {**build, "status": "failed", "runner_unavailable": True,
                         "message": f"Built and kept, but it could not be run: {e}. The runner service "
                                    "cannot start code, so no activity can run until it is fixed "
                                    "(check `docker compose -f deploy/docker-compose.yml logs runner`). "
                                    "Then retry the activity: a rebuild from the same specification reuses "
                                    "this version instead of writing new code."}
            return
        if not problems:
            ctx.emit("smoke", "passed")
            return

        rolled = await roll_back(build)
        ctx.emit("rollback", f"built broken — rolled back: {rolled}")
        ctx.smoke_problems = problems
        ctx.issues.extend(f"The built code failed when executed ({p})" for p in problems)
        ctx.build = {**build, "status": "failed", "rolled_back": True,
                     "message": f"Built, but it failed when executed and was rolled back "
                                f"({rolled}): " + "; ".join(problems),
                     "issues": problems}


# ── R8 ──────────────────────────────────────────────────────────────────────


class BindAndRefreshLayer:
    name = "bind"

    async def run(self, ctx: RequirementContext) -> None:
        try:
            from app.services.tool_registry import refresh_dynamic_tools

            await refresh_dynamic_tools()
        except Exception as e:  # noqa: BLE001 — the registry refreshes itself on the next miss
            logger.debug("registry refresh failed: %s", e)
        if ctx.resolution is not None:
            return  # reused

        build = ctx.build or {}
        status = build.get("status")
        if build.get("corrected_examples") and isinstance(build.get("examples"), list):
            # The tool service found worked examples that an independent
            # reference implementation and the code both contradict, and
            # corrected them. The stored requirement carries the corrected
            # ones, so a runtime rebuild does not reintroduce the error.
            ctx.requirement.examples = build["examples"]
            ctx.emit("corrected", f"{len(build['corrected_examples'])} worked example(s) corrected "
                                  f"by the tool service's reference check")
        common = dict(name=build.get("tool_name") or ctx.requirement.name,
                      version=build.get("version"), tool_id=build.get("tool_id"),
                      output_schema=build.get("output_schema") or ctx.requirement.output_schema,
                      review_required=bool(build.get("review_required")),
                      rules=[r for r in (build.get("report") or {}).get("rules") or [] if isinstance(r, dict)],
                      created=status in ("approved", "pending_approval") and not build.get("reused"))
        if status == "approved":
            ctx.finish("built", build.get("message", "built"), **common)
        elif status == "pending_approval":
            ctx.finish("pending_approval", build.get("message", "awaiting approval"), **common)
        else:
            ctx.finish("failed", build.get("message") or "synthesis failed",
                       issues=list(build.get("issues") or []), **common)
