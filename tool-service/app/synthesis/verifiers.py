"""
Verifiers — the checks a candidate must pass before it becomes a tool.

The ladder, cheapest first, stopping at the first failing rung:

    V1 static     ruff format → ruff --fix → policy AST rules → `run` shape
    V2 import     the module loads in the sandbox
    V3 cases      every test case meets its expectation (see testplan.py)
    V4 output     successful ``data`` validates against ``output_schema``
    V5 negative   missing required input → an error envelope, not a raise
    V6 profile    activity determinism; HTTP code under the requests stub
    V2b types     a static type check (pyright, else mypy) when one is installed
    V7 property   random valid inputs: an envelope every time (testplan.property_cases)
    V8 rerun      the passing cases again in a new process with another hash seed:
                  the same answers (dict/set order, ids, clocks show up here)
    V9 review     a second model reads passing code for invented data, hard-coded
                  answers and ignored inputs (VERIFY_REVIEW)

V2–V6 come out of one sandbox run: the runner executes every case and the
results are judged here, in order of how fundamental the failure is.

Every failing verdict carries a *fault class*: ``code`` goes to repair,
``harness`` aborts (the tooling broke, the code may be fine), ``spec`` goes back
to the caller. See spec.Verdict.
"""

from __future__ import annotations

import ast
import json
import logging
import math
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, Any, Optional

from app.synthesis import policy
from app.synthesis.sandbox import SandboxOptions, SandboxRun, run_in_sandbox
from app.synthesis.spec import CaseReport, SynthesisSpec, Verdict
from app.synthesis.testplan import (
    EXPECT_ENVELOPE,
    EXPECT_ERROR,
    EXPECT_SUCCESS,
    TestCase,
    TestPlan,
)

if TYPE_CHECKING:  # pragma: no cover
    from app.synthesis.profiles.base import CodeProfile

logger = logging.getLogger(__name__)

#: Error types an HTTP tool may legitimately return under the network stub.
TRANSPORT_ERROR_TYPES = {"network_error", "http_error", "parse_error", "empty_response",
                         "timeout", "auth_error", "configuration_error"}


# ── V1: static analysis ───────────────────────────────────────────────────


def _ruff_cmd() -> list[str]:
    exe = shutil.which("ruff")
    return [exe] if exe else [sys.executable, "-m", "ruff"]


def _ruff(args: list[str], code: str, timeout: int = 15) -> tuple[int, str, str]:
    try:
        result = subprocess.run([*_ruff_cmd(), *args], input=code.encode("utf-8"),
                                capture_output=True, timeout=timeout)
        return (result.returncode, result.stdout.decode("utf-8", errors="replace"),
                result.stderr.decode("utf-8", errors="replace"))
    except FileNotFoundError:
        return -1, "", "ruff not installed"
    except subprocess.TimeoutExpired:
        return -1, "", "ruff timed out"


def _stand_in_problem(tree: ast.AST) -> Optional[str]:
    """Code that recognises the example runs' stand-in text."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and policy.EXAMPLE_STAND_IN in node.value.lower():
            return (f"Line {node.lineno} holds {node.value[:80]!r}, the stand-in the example inputs use for "
                    "text written at run time. Real data never holds it: treat it as ordinary text and "
                    "remove the special case.")
    return None


def _policy_violation(tree: ast.AST, extra_forbidden: frozenset[str], contract: str = "v2") -> Optional[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                problem = _module_problem(alias.name, extra_forbidden, contract)
                if problem:
                    return problem
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                return "Relative imports are not allowed; the module stands alone."
            problem = _module_problem(node.module or "", extra_forbidden, contract)
            if not problem and contract == "v3" and (node.module or "") == "urllib" \
                    and any(a.name == "request" for a in node.names):
                problem = ("`urllib.request` is not allowed: this step reaches systems only through "
                           "ports.")
            if problem:
                return problem
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name = node.func.id
            if name in policy.FORBIDDEN_BUILTINS:
                return f"Forbidden builtin `{name}()`."
            if name == "getattr" and len(node.args) >= 2 and not isinstance(node.args[1], ast.Constant):
                return "`getattr` with a computed attribute name is not allowed."
        elif isinstance(node, ast.Attribute) and node.attr in policy.FORBIDDEN_ATTRIBUTES:
            return f"Access to `{node.attr}` is not allowed."
        elif isinstance(node, ast.Name) and node.id in ("__builtins__",):
            return "Access to `__builtins__` is not allowed."
    return None


def _module_problem(name: str, extra_forbidden: frozenset[str], contract: str = "v2") -> Optional[str]:
    root = policy.module_root(name)
    if contract == "v3" and root == policy.PORTS_MODULE:
        return None
    if contract == "v3" and (root in policy.V3_FORBIDDEN_MODULES or name.startswith("urllib.request")):
        return (f"`{name}` is not allowed: this step reaches systems only through ports "
                f"(`ports.db.call`, `ports.api.call` …), never with its own client.")
    if root in policy.FORBIDDEN_MODULES:
        return (f"Forbidden import `{root}`. This code runs sandboxed; see the "
                f"allowed-imports list.")
    if root in extra_forbidden:
        return (f"`{root}` is not allowed here: an activity must be deterministic and "
                f"self-contained, and `{root}` makes its output vary between runs or "
                f"depend on the network.")
    if not policy.is_allowed_module(name, contract):
        return f"Import `{root}` is not on the allowed list, and is not installed in the sandbox."
    return None


def _module_level_problem(tree: ast.Module) -> Optional[str]:
    """Only imports, constants, functions and classes at module level."""
    for index, node in enumerate(tree.body):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef,
                             ast.AsyncFunctionDef, ast.ClassDef, ast.Pass)):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and index == 0:
            continue  # module docstring
        if isinstance(node, ast.If):
            return "Remove the `if __name__ == ...` block (or any module-level `if`)."
        return (f"Module-level statement on line {node.lineno} is not allowed. Only "
                f"imports, constants and definitions may appear outside functions.")
    return None


def verify_static(code: str, extra_forbidden: frozenset[str] = frozenset(), *,
                  spec: Optional[SynthesisSpec] = None, plan: Optional[TestPlan] = None) -> Verdict:
    """V1. Format, auto-fix trivial lint, then enforce the policy. With a v3
    ``spec``, also the v3 rules and V1b, the data-literal check (v3_checks)."""
    contract = spec.contract if spec is not None else "v2"
    # Formatting and fixable lint never cost a repair attempt.
    rc, formatted, _ = _ruff(["format", "-"], code, timeout=10)
    if rc == 0 and formatted.strip():
        code = formatted

    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return Verdict(False, "static", f"SyntaxError: {e.msg} (line {e.lineno})\n{e.text or ''}",
                       fault="code", repaired_code=code)

    # Unused imports are the most common lint "failure" in generated code and
    # are fixed mechanically — previously each one burned a whole repair pass.
    rc, fixed, _ = _ruff(["check", "--fix", "--select", "F401", "--no-cache", "--quiet",
                          "--exit-zero", "--stdin-filename", "candidate.py", "-"], code)
    if rc == 0 and fixed.strip():
        try:
            tree = ast.parse(fixed)
            code = fixed
        except SyntaxError:
            pass

    problem = (_module_level_problem(tree) or _policy_violation(tree, extra_forbidden, contract)
               or _stand_in_problem(tree))
    if problem:
        return Verdict(False, "static", problem, fault="code", repaired_code=code)

    if contract == "v3":
        from app.synthesis import v3_checks

        problem = v3_checks.signature_problem(tree) or v3_checks.call_problem(tree)
        if problem:
            return Verdict(False, "static", problem, fault="code", repaired_code=code)
        problem = v3_checks.data_literal_problem(tree, spec, v3_checks.test_values(spec, plan))
        if problem:
            return Verdict(False, "data_literal", problem, fault="code", repaired_code=code)
        return _lint(code)

    entry = next((n for n in tree.body
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == "run"), None)
    if entry is None:
        return Verdict(False, "static", "No top-level function named `run`.",
                       fault="code", repaired_code=code)
    if isinstance(entry, ast.AsyncFunctionDef):
        return Verdict(False, "static", "`run` is async; it must be a regular function.",
                       fault="code", repaired_code=code)
    if entry.args.kwarg is None:
        return Verdict(False, "static",
                       "`run` must accept `**kwargs` — callers may pass optional or extra "
                       "arguments, and a fixed signature raises TypeError on them.",
                       fault="code", repaired_code=code)

    return _lint(code)


def _lint(code: str) -> Verdict:
    # Undefined names, syntax-level and comparison errors — real defects only.
    rc, out, err = _ruff(["check", "--select", "E9,F63,F7,F82", "--no-cache",
                          "--output-format", "concise", "--stdin-filename", "candidate.py", "-"], code)
    if rc > 0 and out.strip():
        return Verdict(False, "static", f"Lint errors:\n{out.strip()}", fault="code",
                       repaired_code=code)
    if rc < 0:
        logger.warning("ruff unavailable (%s) — lint step skipped", err)

    return Verdict(True, "static", repaired_code=code)


# ── Output comparison ─────────────────────────────────────────────────────


def _decimals(value: float) -> Optional[int]:
    text = repr(value)
    if "e" in text or "E" in text:
        return None
    return len(text.split(".")[1]) if "." in text else 0


#: An expected string of this many words or more is prose, and is not compared word for word.
PROSE_WORDS = 6


def values_match(expected: Any, actual: Any, path: str = "data") -> Optional[str]:
    """None when ``actual`` satisfies ``expected``, else where and how it differs.

    Numbers compare with a small tolerance, and an unrounded result matches an
    example rounded to the same number of decimals. Dicts compare on the keys
    the example states — extra keys are the output schema's business, not the
    example's.
    """
    if isinstance(expected, bool) or isinstance(actual, bool):
        return None if expected is actual else f"{path}: expected {expected!r}, got {actual!r}"
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        if math.isclose(expected, actual, rel_tol=1e-6, abs_tol=1e-6):
            return None
        places = _decimals(float(expected))
        if places is not None and places <= 6 and round(float(actual), places) == round(float(expected), places):
            return None
        return f"{path}: expected {expected!r}, got {actual!r}"
    if isinstance(expected, str) and isinstance(actual, str):
        if expected.strip() == actual.strip():
            return None
        if len(expected.split()) >= PROSE_WORDS and actual.strip():
            # Composed text (a message, a summary) cannot be reproduced word for
            # word; an example stating one only says that some text is returned.
            return None
        return f"{path}: expected {expected!r}, got {actual!r}"
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return f"{path}: expected an object, got {type(actual).__name__}"
        for key, value in expected.items():
            if key not in actual:
                return f"{path}: missing key '{key}' (present: {sorted(actual)[:15]})"
            problem = values_match(value, actual[key], f"{path}.{key}")
            if problem:
                return problem
        return None
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return f"{path}: expected a list, got {type(actual).__name__}"
        if len(expected) != len(actual):
            return f"{path}: expected {len(expected)} items, got {len(actual)}"
        for i, (e, a) in enumerate(zip(expected, actual)):
            problem = values_match(e, a, f"{path}[{i}]")
            if problem:
                return problem
        return None
    if expected is None:
        return None if actual is None else f"{path}: expected null, got {actual!r}"
    return None if expected == actual else f"{path}: expected {expected!r}, got {actual!r}"


def validate_against(schema: dict, value: Any) -> Optional[str]:
    try:
        import jsonschema
    except ImportError:  # pragma: no cover
        return None
    try:
        jsonschema.validate(value, schema)
        return None
    except jsonschema.ValidationError as e:
        where = "/".join(str(p) for p in e.absolute_path)
        return f"data{('/' + where) if where else ''}: {e.message}"
    except jsonschema.SchemaError as e:
        return f"output_schema is itself invalid: {e.message}"


# ── V2–V6: judging a sandbox run ──────────────────────────────────────────

#: Most fundamental first: the stage a verdict reports is the first of these
#: that any case failed at.
_STAGE_ORDER = ("contract", "output_schema", "example_mismatch", "rule", "truncated", "negative", "determinism")


def _envelope_problem(result: Any) -> Optional[str]:
    if not isinstance(result, dict):
        return f"returned {type(result).__name__}, not a dict envelope"
    status = result.get("status")
    if status not in ("success", "error"):
        return f"envelope 'status' is {status!r}; it must be \"success\" or \"error\""
    if status == "success" and "data" not in result:
        return "a success envelope has no 'data' key"
    if status == "error" and not (result.get("message") or result.get("error_type")):
        return "an error envelope has neither 'error_type' nor 'message'"
    return None


def _texts(value: Any, path: str = "") -> list[tuple[str, str]]:
    """``[(path, text)]`` for every string in ``value``."""
    if isinstance(value, str):
        return [(path, value)]
    if isinstance(value, dict):
        return [t for k, v in value.items() for t in _texts(v, f"{path}.{k}" if path else str(k))]
    if isinstance(value, list):
        return [t for i, v in enumerate(value) for t in _texts(v, f"{path}[{i}]")]
    return []


def evaluate_case(spec: SynthesisSpec, case: TestCase, entry: Optional[dict],
                  *, allow_transport_errors: bool) -> tuple[CaseReport, str]:
    """Judge one case. Returns the report and the stage it failed at ('' if ok)."""
    base = dict(case_id=case.case_id, origin=case.origin, expectation=case.expect,
                input=case.kwargs, expected=case.expected)
    if entry is None:
        return CaseReport(ok=False, detail="the runner returned no result for this case", **base), "contract"

    if entry.get("raised"):
        detail = f"raised {entry.get('exception')}\n{entry.get('traceback', '')}"
        return CaseReport(ok=False, detail=detail, **base), "contract"
    if not entry.get("serialisable", True):
        return CaseReport(ok=False, actual=entry.get("result"),
                          detail=f"result is not JSON-serialisable: {entry.get('serialise_error')}",
                          **base), "contract"

    result = entry.get("result")
    problem = _envelope_problem(result)
    if problem:
        return CaseReport(ok=False, actual=result, detail=problem, **base), "contract"

    status = result["status"]
    if case.expect == EXPECT_ERROR:
        if status != "error":
            return CaseReport(ok=False, actual=result,
                              detail=f"{case.note or 'invalid input'} — must return an error "
                                     f"envelope with error_type 'validation_error', but it succeeded",
                              **base), "negative"
        return CaseReport(ok=True, actual=result, **base), ""

    if case.expect == EXPECT_SUCCESS:
        if status == "error":
            if (allow_transport_errors and case.origin != "fixture"
                    and result.get("error_type") in TRANSPORT_ERROR_TYPES):
                # The stub refused the call, or answered with a fixture meant
                # for a different input; the error path is what was tested.
                pass
            else:
                return CaseReport(ok=False, actual=result,
                                  detail=f"valid input was rejected: {result.get('error_type')}: "
                                         f"{result.get('message')} {result.get('detail', '')}".strip(),
                                  **base), "contract"
        elif spec.output_schema:
            schema_problem = validate_against(spec.output_schema, result.get("data"))
            if schema_problem:
                return CaseReport(ok=False, actual=result,
                                  detail=f"output does not match output_schema — {schema_problem}",
                                  **base), "output_schema"

        if status == "success" and case.expected is not None:
            mismatch = values_match(case.expected, result.get("data"))
            if mismatch and case.requirement:
                rule = next((r.get("text") for r in spec.requirements if r.get("id") == case.requirement), "")
                return CaseReport(ok=False, actual=result.get("data"),
                                  detail=f"breaks rule [{case.requirement}] {rule} — {mismatch}"
                                         + (f". Why: {case.note}" if case.note else ""),
                                  **base), "rule"
            if mismatch:
                return CaseReport(ok=False, actual=result.get("data"),
                                  detail=f"output differs from the worked example — {mismatch}",
                                  **base), "example_mismatch"

    # EXPECT_ENVELOPE: a success on synthetic input must still honour the schema.
    if case.expect == EXPECT_ENVELOPE and status == "success" and spec.output_schema:
        schema_problem = validate_against(spec.output_schema, result.get("data"))
        if schema_problem:
            return CaseReport(ok=False, actual=result,
                              detail=f"output does not match output_schema — {schema_problem}",
                              **base), "output_schema"

    if case.must_keep and status == "success":
        answer = json.dumps(result.get("data"), default=str)
        if any(ending not in answer for ending in case.must_keep):
            lost = [path for path, text in _texts(case.kwargs)
                    if any(text.endswith(e) and e not in answer for e in case.must_keep)]
            return CaseReport(ok=False, actual=result.get("data"),
                              detail=f"the end of {', '.join(lost)} is missing from the answer — do not "
                                     f"shorten text; pass all of it on, or return an error",
                              **base), "truncated"

    if case.check_repeat and entry.get("repeat_equal") is False:
        return CaseReport(ok=False, actual=result,
                          detail=entry.get("repeat_detail") or "not deterministic", **base), "determinism"

    return CaseReport(ok=True, actual=result, **base), ""


def _diagnostic(stage: str, failing: list[CaseReport]) -> str:
    lines = [f"{len(failing)} test case(s) failed at the '{stage}' check."]
    for report in failing[:5]:
        lines.append("")
        lines.append(f"• case '{report.case_id}' ({report.origin}, expected: {report.expectation})")
        lines.append(f"  input: {json.dumps(report.input, default=str)[:1500]}")
        if report.expected is not None:
            lines.append(f"  expected data: {json.dumps(report.expected, default=str)[:1500]}")
        if report.actual is not None and "raised" not in report.detail[:10]:
            lines.append(f"  actual: {json.dumps(report.actual, default=str)[:1500]}")
        lines.append(f"  problem: {report.detail[-4000:]}")
    return "\n".join(lines)


def judge_run(spec: SynthesisSpec, plan: TestPlan, run: SandboxRun,
              *, allow_transport_errors: bool) -> Verdict:
    if run.harness_error:
        return Verdict(False, "sandbox", run.harness_error, fault="harness")
    if run.timed_out:
        where = f" while running case '{run.hung_case}'" if run.hung_case else ""
        case = next((c for c in plan.cases if c.case_id == run.hung_case), None)
        inp = f"\ninput: {json.dumps(case.kwargs, default=str)[:1500]}" if case else ""
        return Verdict(False, "timeout",
                       f"Execution exceeded the time limit{where}. Remove unbounded loops, "
                       f"retries and sleeps; the function must return promptly.{inp}",
                       fault="code")
    if run.import_error:
        return Verdict(False, "import",
                       f"The module failed to load: {run.import_error}\n{run.import_traceback}".strip(),
                       fault="code")

    by_id = run.by_id
    reports: list[CaseReport] = []
    stages: dict[str, list[CaseReport]] = {}
    for case in plan.cases:
        report, stage = evaluate_case(spec, case, by_id.get(case.case_id),
                                      allow_transport_errors=allow_transport_errors)
        reports.append(report)
        if stage:
            stages.setdefault(stage, []).append(report)

    if not stages:
        return Verdict(True, "verified", cases=reports)

    stage = next(s for s in _STAGE_ORDER if s in stages)
    failing = stages[stage]
    mismatches = stages.get("example_mismatch", []) if stage == "example_mismatch" else []
    return Verdict(False, stage, _diagnostic(stage, failing), fault="code",
                   cases=reports, mismatches=mismatches)


# ── V2b: types ─────────────────────────────────────────────────────────────

#: Type errors that are defects in any reading (an unknown attribute, a wrong
#: call), not style; anything else a checker reports is ignored.
_TYPE_RULES = ("reportAttributeAccessIssue", "reportCallIssue", "reportArgumentType",
               "reportIndexIssue", "reportOperatorIssue", "reportUndefinedVariable",
               "reportOptionalSubscript", "reportOptionalMemberAccess")
_MYPY_CODES = ("attr-defined", "call-arg", "arg-type", "index", "operator", "name-defined", "union-attr")


def _type_checker() -> Optional[str]:
    from app.config import settings

    if str(getattr(settings, "VERIFY_TYPES", "auto") or "auto").lower() == "off":
        return None
    for tool in ("pyright", "mypy"):
        if shutil.which(tool):
            return tool
    return None


def type_problems(code: str, tool: Optional[str] = None) -> list[str]:
    """V2b: the type errors that are defects; [] without a checker."""
    import os
    import tempfile

    tool = tool or _type_checker()
    if not tool:
        return []
    workdir = tempfile.mkdtemp(prefix="types_")
    path = os.path.join(workdir, "candidate.py")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        if tool == "pyright":
            proc = subprocess.run(["pyright", "--outputjson", path], capture_output=True, timeout=60, cwd=workdir)
            try:
                data = json.loads(proc.stdout.decode("utf-8", errors="replace") or "{}")
            except json.JSONDecodeError:
                return []
            out = []
            for d in data.get("generalDiagnostics") or []:
                if d.get("severity") == "error" and d.get("rule") in _TYPE_RULES:
                    line = ((d.get("range") or {}).get("start") or {}).get("line", 0) + 1
                    out.append(f"line {line}: {d.get('message', '').splitlines()[0]}")
            return out[:10]
        proc = subprocess.run(["mypy", "--ignore-missing-imports", "--no-error-summary", "--show-error-codes",
                               "--follow-imports=skip", path], capture_output=True, timeout=60, cwd=workdir)
        out = []
        for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
            if ": error:" in line and any(f"[{c}]" in line for c in _MYPY_CODES):
                out.append("line " + line.split(":", 2)[1] + ":" + line.split(": error:", 1)[1])
        return out[:10]
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.info("Type check skipped: %s", e)
        return []
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# ── V8: the same answers in another process ─────────────────────────────────


def rerun_problems(first: SandboxRun, second: SandboxRun, plan: TestPlan) -> list[str]:
    """Cases that succeeded the first time and answer differently the second."""
    a, b = first.by_id, second.by_id
    out = []
    for case in plan.cases:
        if case.expect == EXPECT_ERROR or case.case_id not in a:
            continue
        r1 = (a.get(case.case_id) or {}).get("result")
        r2 = (b.get(case.case_id) or {}).get("result")
        if not isinstance(r1, dict) or r1.get("status") != "success":
            continue
        if json.dumps(r1, sort_keys=True, default=str) != json.dumps(r2, sort_keys=True, default=str):
            out.append(f"case '{case.case_id}': first run gave {json.dumps(r1, default=str)[:400]}; "
                       f"a second run gave {json.dumps(r2, default=str)[:400]}")
    return out


# ── V9: a second model reads the code ──────────────────────────────────────

_REVIEW_SYSTEM = """You review a Python function another model wrote and that already passed its
tests. Look only for these defects, which tests miss:
- invented data: records, prices, ids or answers written into the code instead of
  read from its inputs or its ports (a lookup table of the test examples);
- hard-coded answers: output that does not depend on the inputs it should;
- ignored inputs: a required input the code never reads;
- silent defaults that hide a failure (an empty list returned when a call failed).
Constants the specification, the process stage or the user's requirements state (a
threshold, a fixed code, a heading and the field it fills, a list of allowed values)
are fine. Report a defect only when you can name the line that causes it.

Return ONLY JSON: {"defects": [{"kind": "invented_data" | "hard_coded" | "ignored_input" | "silent_default",
"line": <int or null>, "detail": "<what and why>"}]} — an empty list when there are none."""


def review_problems(spec: SynthesisSpec, code: str, complete=None) -> list[str]:
    """V9: the defects a second model finds in passing code ([] when it finds none or
    cannot be asked)."""
    if complete is None:
        from app.llm.client import complete_json as complete
    from app.synthesis.prompts import common

    # Everything, whole. Cut at 16,000 characters, a sound activity was refused
    # for never reading an input that the rest of its code read.
    stated = [spec.process_stage or "", *common.requirement_lines(spec), *common.industry_lines(spec)]
    user = (f"SPECIFICATION:\nname: {spec.name}\npurpose: {spec.description}\n"
            f"inputs: {json.dumps(spec.input_schema, default=str)}\n"
            f"output: {json.dumps(spec.output_schema, default=str)}\n"
            + ("rules it must follow:\n" + "\n".join(s for s in stated if s) + "\n" if any(stated) else "")
            + f"\nCODE:\n{code}")
    try:
        data = complete("review", [{"role": "system", "content": _REVIEW_SYSTEM},
                                   {"role": "user", "content": user}])
    except Exception as e:  # noqa: BLE001 — a review that cannot run does not fail the code
        logger.info("Code review skipped: %s", e)
        return []
    if isinstance(data, tuple):
        data = data[0]
    defects = (data or {}).get("defects") if isinstance(data, dict) else None
    out = []
    for d in defects or []:
        if not isinstance(d, dict) or d.get("kind") not in ("invented_data", "hard_coded", "ignored_input",
                                                             "silent_default"):
            continue
        where = f" (line {d['line']})" if isinstance(d.get("line"), int) else ""
        out.append(f"{d['kind']}{where}: {str(d.get('detail') or '')[:400]}")
    return out


def verify_candidate(spec: SynthesisSpec, profile: "CodeProfile", plan: TestPlan,
                     code: str, *, review: bool = True) -> Verdict:
    """The whole ladder (``review=False``: without the second model's reading, for a
    writer checking its own draft). The returned verdict's ``repaired_code`` is the code
    that was actually tested (formatted and lint-fixed)."""
    from app.config import settings

    static = verify_static(code, profile.extra_forbidden_modules(spec), spec=spec, plan=plan)
    tested = static.repaired_code or code
    if not static.ok:
        return static
    types = type_problems(tested)
    if types:
        return Verdict(False, "types", "The type checker found defects:\n" + "\n".join(types),
                       fault="code", repaired_code=tested)

    if spec.v3:
        # The isolated runner, with the test gateway's copy or simulate mode (design §5.3.1).
        from app.synthesis import runner_client

        cases = [{"id": c.case_id, "inputs": c.kwargs,
                  "repeat": c.check_repeat and not spec.writes} for c in plan.cases]
        run = runner_client.test_candidate(spec, tested, cases)
    else:
        options = profile.sandbox_options(spec)
        cases = [{"id": c.case_id, "kwargs": c.kwargs, "repeat": c.check_repeat} for c in plan.cases]
        run = run_in_sandbox(tested, cases, options)
    verdict = judge_run(spec, plan, run, allow_transport_errors=profile.allow_transport_errors(spec))
    verdict.repaired_code = tested
    if not verdict.ok:
        return verdict
    if (not spec.v3 and not spec.writes and profile.check_determinism(spec)
            and getattr(settings, "VERIFY_DETERMINISM_RERUN", True)):
        from dataclasses import replace as _replace

        second = run_in_sandbox(tested, cases, _replace(options, hash_seed="4242"))
        if not (second.harness_error or second.timed_out or second.import_error):
            diffs = rerun_problems(run, second, plan)
            if diffs:
                return Verdict(False, "determinism",
                               "The same input gave a different answer in a second process (hash "
                               "seed changed) — do not depend on set or dict order, ids, or the clock:\n"
                               + "\n".join(diffs[:5]), fault="code", repaired_code=tested, cases=verdict.cases)
    if review and getattr(settings, "VERIFY_REVIEW", False):
        defects = review_problems(spec, tested)
        if defects:
            return Verdict(False, "review", "A second reading found defects the tests miss:\n"
                           + "\n".join(f"- {d}" for d in defects[:6]), fault="code", repaired_code=tested,
                           cases=verdict.cases)
    return verdict


__all__ = [
    "type_problems", "rerun_problems", "review_problems",
    "verify_static", "verify_candidate", "judge_run", "evaluate_case", "values_match",
    "validate_against", "SandboxOptions", "TRANSPORT_ERROR_TYPES",
]
