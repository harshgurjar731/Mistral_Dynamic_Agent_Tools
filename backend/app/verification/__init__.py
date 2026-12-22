"""
Whole-workflow verification, promotion and shadow runs (design §11, §12.5).

A workflow version is proved before it runs for real. Each **scenario** binds
real rows from a copy of the user's database (preconditions), builds its run
input from them, runs the workflow end to end through the ordinary engine with
every connection in its verification mode (copy, replay or simulate), then
checks what happened:

* the outputs at named paths, typed (exact strings and enums, decimals to their
  scale, dates exact);
* every decision table's result against its own rules, and the decisions the
  scenario expects;
* the rows each written table gained, changed and lost (a diff of the copy
  before and after), and tables that must not change;
* that re-sending every write with the same idempotency key changes nothing;
* rubric lines on text fields (a model check; a warning unless required);
* where each expectation came from (its provenance).

A failure is **attributed** to the step that caused it — the decision table,
the transform, the data step, the agent's instructions, the compiler — or to
the verification data itself, never to a step, when a precondition found no
rows or a recording was missing.

Modules:

* ``context``     — the context variable a scenario run carries (modes, copy set, clock)
* ``models``      — ``verification_runs`` and ``verification_scenarios``
* ``scenarios``   — the scenario format, generated scenarios, approval, binding
* ``environment`` — copies, recordings and modes for one verification
* ``assertions``  — table snapshots and diffs, typed comparisons, the checks
* ``attribution`` — which step (or the data) a failure belongs to
* ``run``         — verifying a version end to end; the report
* ``promotion``   — the gate, stages, manifests, the live version runs pin to
* ``shadow``      — a version run beside the live one with every effect simulated
"""
