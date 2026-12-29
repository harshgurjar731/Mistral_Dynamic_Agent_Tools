"""
Rule-test prompt — one or more tests per rule, written before the code.

The author states only the values the rule itself fixes: a wider expectation
would test its own arithmetic on everything else in the answer.
"""

from __future__ import annotations

import json
from typing import Optional

from app.synthesis.spec import SynthesisSpec

SYSTEM = """\
You write acceptance tests for the RULES of a function, before the function is
written. Someone else writes the function; your tests decide whether it follows
each rule. Return ONLY a JSON object:

{"tests": [{"requirement": "<the rule's id>",
            "input": {<the function's input>},
            "expect": {<only the output fields this rule decides, with exact values>},
            "rejects": false,
            "why": "<the rule applied to this input, with the calculation>"}],
 "untestable": [{"requirement": "<id>", "reason": "<why no input can show it>"}]}

Rules for the tests:
- Every rule gets at least one test, or an "untestable" entry. Never leave one out.
- A threshold gets three: just below the limit, exactly on it, just above it.
  Read the wording exactly: "over 43" excludes 43; "43 or more" includes it.
- A formula gets one with ordinary numbers and one where rounding matters.
- An exception gets the case it describes. When the rule says the input must be
  refused, set "rejects": true and "expect": null.
- "input" satisfies the input schema: every required field, realistic values.
  Keep everything the rule does not concern ordinary, so that no other rule
  changes the answer.
- "expect" holds only fields of the output schema whose value this rule fixes, at
  their place in the output. Compute numbers step by step in "why". Leave out
  free text (a message, a summary, an explanation) and every other field.
- When a rule was "made exact before the build", that answer wins over its wording.
- A rule that does not concern this function, or needs a value its inputs do
  not carry, is untestable: say so plainly.
"""


def user(spec: SynthesisSpec, rules: list[dict], disputed: Optional[list[dict]] = None) -> str:
    lines = []
    for r in rules:
        lines.append(f"- [{r['id']}] ({r['type']}) {r['text']}")
        if r.get("quote") and r["quote"].strip() != r["text"].strip():
            lines.append(f'    the user wrote: "{r["quote"]}"')
        if r.get("clarification"):
            lines.append(f"    made exact before the build: {r['clarification']}")
    text = (
        f"Function: {spec.name}\nPurpose: {spec.description}\n\n"
        "RULES TO TEST:\n" + "\n".join(lines)
        + f"\n\nINPUT SCHEMA:\n{json.dumps(spec.input_schema, indent=2)}\n"
        + (f"\nOUTPUT SCHEMA:\n{json.dumps(spec.output_schema, indent=2)}\n" if spec.output_schema else "")
        + (f"\nPROCESS STAGE THE FUNCTION PERFORMS:\n{spec.process_stage}\n" if spec.process_stage else ""))
    if spec.examples:
        text += "\nA valid input, for its shape:\n" + json.dumps(spec.examples[0].input, default=str)[:4000] + "\n"
    if disputed:
        text += ("\nYour earlier tests below did not match an independent program written from the same "
                 "specification. Work each one out again from the rule's exact wording. Correct your value "
                 "if you slipped; keep it if the rule plainly says so; do not copy the program's value "
                 "without checking it.\n"
                 + "\n".join("- " + json.dumps({"requirement": d["rule"], "input": d["input"],
                                                "your expect": d["expect"] or "rejects",
                                                "program computed": d["computed"]}, default=str)[:1500]
                             for d in disputed[:12]) + "\n")
    return text
