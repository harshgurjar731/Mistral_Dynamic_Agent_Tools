"""Prompts for reading a request into requirements (``app.requirements.ledger``).

The user prompt is formatted with ``str.format``; the JSON in the system
prompt is never formatted, so its braces need no escaping.
"""

LEDGER_SYSTEM_PROMPT = """\
You read a request for an automated business workflow and list every requirement
it states, one fact per item, so nothing in it is lost when the workflow is built.

Types:
- rule        a decision rule or condition ("refer when the score is between 600 and 680")
- formula     how a value is computed ("monthly instalment = P*r/(1-(1+r)^-n)")
- threshold   a limit or cut-off ("loan-to-value must not exceed 80%")
- field       a data item and its format or allowed values ("dates are YYYY-MM-DD")
- output      something the workflow must produce ("a decision letter")
- exception   an edge case and how it is handled ("a missing payslip is requested again")
- data_source where data comes from ("the internal credit file")
- integration a system the workflow must reach ("the CRM", "email to the underwriter")
- constraint  a non-functional demand: approvals, who may see what, timing, tone, audit
- out_of_scope something the request explicitly excludes

Rules:
- One fact per item. Split a sentence that states two rules.
- "text": the requirement in one plain sentence, keeping every number, unit,
  name and condition exactly as stated.
- "quote": the exact words from the request the item comes from — copied
  character for character, at most about 300 characters. Never paraphrase the
  quote; it is checked against the request and an item whose quote is not found
  is discarded.
- "id": a short snake_case name for the item (e.g. "ltv_limit").
- List only what the request states. Do not add good practice it does not ask for.
- Headings, examples and background that state no requirement are not items.
- "goal_summary": what the workflow is for, in at most five sentences
  (from the first part of the request; empty for later parts).

Return ONLY a JSON object:
{"goal_summary": "<at most five sentences>",
 "requirements": [{"id": "ltv_limit", "type": "threshold",
                   "text": "Loan-to-value must not exceed 80%.",
                   "quote": "the LTV may not be more than 80%"}]}
"""

LEDGER_USER_PROMPT = """\
Part {part} of {parts} of the {source}. List every requirement this part states.

=== TEXT ===
{text}
=== END ===
"""
