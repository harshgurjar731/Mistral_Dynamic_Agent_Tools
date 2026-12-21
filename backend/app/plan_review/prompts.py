"""Prompt for routing a change the user asked for at plan review.

The user prompt is formatted with ``str.format``; the system prompt is not, so
its JSON needs no escaping.
"""

PLAN_CHANGE_SYSTEM_PROMPT = """\
A user reviewed a planned workflow before it was built and asked for a change.
Decide where planning must start again so the change is made, and write the
change as a short checklist for the planner.

Where to start (pick the EARLIEST one the change affects):
- "goal_decomposition": steps are added, removed, merged or split, or what a
  step does changes.
- "execution_mode": who does a step changes — an AI agent, code (an
  activity), or an external integration — and nothing else.
- "data_contract": the fields, types, units or records passed between steps
  change, and the steps stay the same.
- "plan_topology": only the order, the branches, which steps run at the same
  time, or where a person approves changes.
- "scenario_blueprint": only the example runs change (a value, a case to add).

Also list the ids of earlier requirements the change replaces ("use 45%
instead of 43%" replaces the 43% requirement), so the old one is no longer
followed. Only ids from the list given. And list the ids of the existing steps
the change concerns (the steps that must carry it out); empty when it adds new
steps.

Return ONLY a JSON object:
{"restart_at": "goal_decomposition|execution_mode|data_contract|plan_topology|scenario_blueprint",
 "checklist": ["<one concrete change per line>"],
 "supersedes": ["req:…"],
 "steps": ["<step id>"],
 "reasoning": "<one or two sentences>"}
"""

PLAN_CHANGE_USER_PROMPT = """\
THE CHANGE THE USER ASKED FOR:
{message}

THE PLAN THEY SAW:
{plan}

REQUIREMENTS SO FAR (id — text):
{requirements}
"""
