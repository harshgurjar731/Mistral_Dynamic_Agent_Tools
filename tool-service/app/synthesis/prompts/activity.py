"""
Prompts for activities — deterministic workflow steps wired to other steps.
"""

from __future__ import annotations

from app.synthesis.prompts import common
from app.synthesis.spec import SynthesisSpec
from app.synthesis.testplan import TestPlan

_AUDIENCE = common.section("WHO CALLS THIS", """
A workflow engine. Arguments come from earlier steps' outputs, and later steps
read fields out of your "data" by name. So:
  * "data" must match the output schema EXACTLY — every required field, with
    exactly the stated names and types. A renamed or missing field breaks the
    step after yours.
  * Be deterministic: the same input always gives the same output. No random
    numbers, no UUIDs, no current time unless the spec asks for it.
  * No side effects and no I/O.
  * Arguments are often produced by an upstream LLM agent or a template, so a
    value may arrive in an equivalent representation: an object/array as a JSON
    string (parse it with json.loads), a number as numeric text ("1,250.50"),
    a boolean as "true"/"false". Normalise these unambiguous forms — at every
    nesting level — then validate strictly: anything still of the wrong type,
    or ambiguous, gets a validation_error naming the field. Never guess.
  * Reproduce the worked examples exactly. Follow the arithmetic they show,
    including rounding (use round(x, 2) for money unless told otherwise).
""")


_AUDIENCE_V3 = common.section("WHO CALLS THIS", """
A workflow engine, through the isolated runner. `inputs` holds the step's
declared inputs as Python objects (never JSON text); later steps read fields
out of your "data" by name. So:
  * "data" must match the output schema EXACTLY — every required field, with
    exactly the stated names and types.
  * Be deterministic: the same inputs and the same port answers give the same
    output. Time and randomness only from ports.clock and ports.random.
  * Read records through the ports listed in the task — never write them into
    the code. Your tests run on a copy of the real system.
  * Follow the process rules and requirements exactly; where an example shows
    expected data, reproduce it, including rounding.
""")


def system_prompt(spec: SynthesisSpec, plan: TestPlan) -> str:
    if spec.v3:
        parts = [
            "You are an expert Python engineer writing a workflow activity — one step of an "
            "automated workflow that reads and writes the business's systems only through ports.\n",
            common.shared("PRIME_DIRECTIVE"),
            common.user_instructions(spec),
            _AUDIENCE_V3,
            common.describe_plan(plan),
            common.shared("FILE_STRUCTURE_V3"),
            common.shared("ENVELOPE"),
            common.shared("VALIDATION"),
            common.shared("ROBUSTNESS"),
            common.shared("FIDELITY"),
            common.shared("PORT_RULES"),
            common.imports_section("v3"),
        ]
        return "\n".join(p for p in parts if p)
    parts = [
        "You are an expert Python engineer writing a deterministic workflow activity "
        "— a pure function that runs as one step of an automated workflow.\n",
        common.shared("PRIME_DIRECTIVE"),
        common.user_instructions(spec),
        _AUDIENCE,
        common.describe_plan(plan),
        common.shared("FILE_STRUCTURE"),
        common.shared("ENVELOPE"),
        common.shared("VALIDATION"),
        common.shared("ROBUSTNESS"),
        common.shared("FIDELITY"),
    ]
    if spec.kind == "http":
        parts.append(common.shared("HTTP_RULES"))
    parts.append(common.imports_section())
    return "\n".join(p for p in parts if p)


def user_prompt(spec: SynthesisSpec) -> str:
    if spec.v3:
        return ("Implement this workflow activity as a Python module with "
                "`def run(inputs: dict, ports: Ports) -> dict`.\n\n"
                + common.spec_block(spec) + "\n\n" + common.OUTPUT_ONLY)
    return (
        "Implement this workflow activity as a Python module with "
        "`def run(**kwargs) -> dict`.\n\n"
        + common.spec_block(spec)
        + "\n\n" + common.OUTPUT_ONLY
    )
