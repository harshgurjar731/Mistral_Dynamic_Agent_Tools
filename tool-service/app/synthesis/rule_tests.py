"""
Rule tests — every rule the code carries out gets a test, before the code exists.

The specification author *says* which requirements it applied; nothing proved
it. Here each rule, formula, threshold and exception gets its own test cases,
written by someone who never sees the code:

1. One model call writes the cases: an input, and the values *that rule* fixes
   in the answer (for a limit: just below, exactly on and just above it).
2. Another writes a small reference implementation from the same specification
   (the arbiter's, ``prompts/oracle.py``), and the sandbox runs it on those inputs.
3. A case is held only where the two agree. A model may state what it expects,
   but only a value a program also computed judges the code (design I4).

Cases they disagree on go back to their author once, with the computed value.
A rule still without an agreed case is *unproven*: it never fails the build —
nothing sound can judge it — but it is reported by name, never passed silently.

Only for pure code: a step that reads a system through ports cannot be run by
the reference, so its rules are reported as unproven here and are checked by
the example runs on a copy of the system.
"""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
import contextvars
from typing import Any, Optional

from app import llm, metrics, prompt_registry
from app.config import settings
from app.synthesis.layers.base import Layer, NextFn, SynthesisContext
from app.synthesis.prompts import rule_tests as prompt
from app.synthesis.testplan import EXPECT_ERROR, EXPECT_SUCCESS, TestCase, validate_input

logger = logging.getLogger(__name__)

#: Requirement types that say what the code computes or decides.
RULE_TYPES = ("rule", "formula", "threshold", "exception")
#: Rules one build tests; the rest are reported as unproven.
MAX_RULES = 20
MAX_CASES = 40
#: Agreed cases a rule needs: a limit is only proven with a case on each side.
_NEEDED = {"threshold": 2}

PROVEN, FAILED, UNPROVEN = "proven", "failed", "unproven"


def rules_of(spec: Any) -> list[dict]:
    """The rules this code must be shown to follow: the user's requirements, and
    the business rules given with them."""
    out = [{"id": str(r.get("id") or f"rule_{i}"), "type": r.get("type") or "rule",
            "text": str(r.get("text") or ""), "quote": str(r.get("quote") or ""),
            "clarification": str(r.get("clarification") or "")}
           for i, r in enumerate(spec.requirements or [], 1)
           if (r.get("type") or "rule") in RULE_TYPES and r.get("text")]
    out += [{"id": str(i["ref"]), "type": "rule", "text": f"{i.get('title')}: {i.get('body')}",
             "quote": "", "clarification": ""}
            for i in spec.industry_knowledge or []
            if i.get("category") == "business_rule" and i.get("ref")]
    return out


def enabled(spec: Any) -> bool:
    return (bool(getattr(settings, "RULE_TESTS", True)) and spec.purpose == "activity"
            and bool(rules_of(spec)))


def _parse(data: Any, spec: Any, known: dict[str, dict]) -> tuple[list[dict], dict[str, str]]:
    """``(cases, {rule id: why it cannot be tested})`` from the author's answer."""
    data = data if isinstance(data, dict) else {}
    cases: list[dict] = []
    for raw in data.get("tests") if isinstance(data.get("tests"), list) else []:
        if not isinstance(raw, dict) or not isinstance(raw.get("input"), dict):
            continue
        rule = str(raw.get("requirement") or "").strip().strip("[]")
        rejects = raw.get("rejects") is True
        expect = raw.get("expect")
        if rule not in known or (not rejects and (not isinstance(expect, dict) or not expect)):
            continue
        inputs = {k: v for k, v in raw["input"].items() if k in spec.properties}
        if validate_input(spec.input_schema, inputs) is not None:
            continue  # never reaches the code at run time: arguments are checked first
        case = {"rule": rule, "input": inputs, "expect": None if rejects else expect,
                "rejects": rejects, "why": str(raw.get("why") or "").strip()[:300]}
        if any(c["rule"] == rule and c["input"] == inputs for c in cases):
            continue
        cases.append(case)
    untestable = {}
    for raw in data.get("untestable") if isinstance(data.get("untestable"), list) else []:
        if isinstance(raw, dict):
            rule = str(raw.get("requirement") or "").strip().strip("[]")
            if rule in known:
                untestable[rule] = str(raw.get("reason") or "the author gave no reason").strip()[:300]
    return cases[:MAX_CASES], untestable


def _ask(spec: Any, rules: list[dict], disputed: Optional[list[dict]] = None) -> Any:
    data, _model = llm.complete_json("testplan", [
        {"role": "system", "content": prompt_registry.text("rule_tests.system", prompt.SYSTEM)},
        {"role": "user", "content": prompt.user(spec, rules, disputed)},
    ])
    return data


def _judge(cases: list[dict], outputs: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """Split ``cases`` into those the reference computes too and those it does not."""
    from app.synthesis.layers.build import _project
    from app.synthesis.verifiers import values_match

    agreed, disputed = [], []
    for n, case in enumerate(cases, 1):
        got = outputs.get(f"rule_{n}")
        if got is None:
            disputed.append({**case, "computed": "the reference could not run on this input"})
        elif case["rejects"] or got["error"]:
            if case["rejects"] and got["error"]:
                agreed.append(case)
            else:
                disputed.append({**case, "computed": "refused with an error" if got["error"] else got["data"]})
        elif values_match(case["expect"], got["data"]) is None:
            agreed.append(case)
        else:
            disputed.append({**case, "computed": _project(got["data"], case["expect"])})
    return agreed, disputed


def short_of(rules: list[dict], agreed: list[dict]) -> list[dict]:
    """The rules that do not have enough agreed cases yet."""
    count: dict[str, int] = {}
    for case in agreed:
        count[case["rule"]] = count.get(case["rule"], 0) + 1
    return [r for r in rules if count.get(r["id"], 0) < _NEEDED.get(r["type"], 1)]


class RuleTestLayer(Layer):
    """G3b — a test for every rule, from an author who never sees the code."""

    name = "rule_tests"
    label = "Write a test for every rule"

    def process(self, ctx: SynthesisContext, next: NextFn) -> SynthesisContext:
        if not enabled(ctx.spec):
            return next(ctx)
        rules = rules_of(ctx.spec)
        ctx.rules = {r["id"]: {**r, "reason": ""} for r in rules}
        if ctx.spec.kind != "pure":
            self._unproven(ctx, ctx.rules, "the step reads a live system, so its rules are checked by "
                                           "the example runs, not one by one")
            return next(ctx)
        started_left = ctx.seconds_left()
        try:
            self._plan(ctx, rules)
        except Exception as e:  # noqa: BLE001 — without rule tests the build goes on, and says so
            logger.warning("Rule tests for %s unavailable: %s", ctx.spec.name, e)
            self._unproven(ctx, ctx.rules, f"the rule tests could not be written ({type(e).__name__})")
        # Writing the tests does not eat into the time allowed for writing the code.
        ctx.deadline += max(0.0, started_left - ctx.seconds_left())
        return next(ctx)

    def _plan(self, ctx: SynthesisContext, rules: list[dict]) -> None:
        from app.synthesis.layers.build import run_reference, write_reference

        spec, tested = ctx.spec, rules[:MAX_RULES]
        self._unproven(ctx, [r["id"] for r in rules[MAX_RULES:]], f"only the first {MAX_RULES} rules are tested")
        ctx.emit("rule_tests", f"writing tests for {len(tested)} rule(s), and a reference to compute the answers")
        known = {r["id"]: r for r in tested}
        # Two authors at once; each thread keeps the caller's workspace key.
        with ThreadPoolExecutor(max_workers=2) as pool:
            tests = pool.submit(contextvars.copy_context().run, _ask, spec, tested)
            reference = pool.submit(contextvars.copy_context().run, write_reference, ctx)
            code = reference.result()
            cases, untestable = _parse(tests.result(), spec, known)
        if not code:
            self._unproven(ctx, known, "no reference implementation could be written to compute the answers")
            return

        agreed, disputed = _judge(cases, run_reference(code, [c["input"] for c in cases], "rule"))
        missing = [r for r in short_of(tested, agreed) if r["id"] not in untestable]
        if missing:
            wanted = {r["id"] for r in missing}
            again = [d for d in disputed if d["rule"] in wanted]
            ctx.emit("rule_tests", f"{len(missing)} rule(s) still need an agreed test — asking once more")
            more, cannot = _parse(_ask(spec, missing, again), spec, known)
            seen = [(c["rule"], c["input"]) for c in agreed]
            more = [c for c in more if (c["rule"], c["input"]) not in seen]
            found, disputed_again = _judge(more, run_reference(code, [c["input"] for c in more], "rule"))
            agreed += found
            disputed = [d for d in disputed if d["rule"] not in wanted] + disputed_again
            untestable.update(cannot)

        for n, case in enumerate(agreed[:MAX_CASES], 1):
            ctx.plan.add(TestCase(
                f"rule_{n}", "rule", case["input"], EXPECT_ERROR if case["rejects"] else EXPECT_SUCCESS,
                expected=case["expect"], note=case["why"], provenance="computed", requirement=case["rule"]))
        ctx.plan.weak = not any(c.expect == EXPECT_SUCCESS for c in ctx.plan.cases)

        for rule in short_of(tested, agreed):
            clash = next((d for d in disputed if d["rule"] == rule["id"]), None)
            if rule["id"] in untestable:
                reason = untestable[rule["id"]]
            elif clash is not None:
                reason = ("two independent readings gave different answers for "
                          f"{json.dumps(clash['input'], default=str)[:200]}: "
                          f"{json.dumps(clash['expect'] or 'refused', default=str)[:120]} and "
                          f"{json.dumps(clash['computed'], default=str)[:120]} — state the rule more exactly")
            else:
                reason = "no usable test was written for it"
            self._unproven(ctx, [rule["id"]], reason)
        metrics.observe("synthesis.rule_tests.cases", len(agreed))
        ctx.emit("rule_tests", f"{len(agreed)} rule test(s) both authors agree on; "
                               f"{sum(1 for r in ctx.rules.values() if not r['reason'])} of {len(rules)} rule(s) covered",
                 {"cases": len(agreed), "rules": len(rules)})

    @staticmethod
    def _unproven(ctx: SynthesisContext, ids, reason: str) -> None:
        for ident in ids:
            ctx.rules[ident]["reason"] = reason


def coverage(ctx: SynthesisContext) -> list[dict]:
    """Per rule: proven (its tests passed), failed, or unproven and why."""
    rules = getattr(ctx, "rules", None) or {}
    if not rules:
        return []
    verdict = ctx.verdict or ctx.best_verdict
    by_id = {c.case_id: c for c in (verdict.cases if verdict else [])}
    out = []
    for ident, rule in rules.items():
        own = [c.case_id for c in (ctx.plan.cases if ctx.plan else []) if c.requirement == ident]
        row = {"id": ident, "type": rule["type"], "text": rule["text"][:300], "tests": len(own)}
        if rule["reason"]:
            row.update(status=UNPROVEN, reason=rule["reason"])
        elif own and all(by_id.get(i) is not None and by_id[i].ok for i in own):
            row.update(status=PROVEN)
        else:
            row.update(status=FAILED, reason="the code does not pass this rule's tests")
        # A failed test is a failure even when the rule also lacks another test.
        if any(by_id.get(i) is not None and not by_id[i].ok for i in own):
            row.update(status=FAILED, reason="the code does not pass this rule's tests")
        out.append(row)
    return out
