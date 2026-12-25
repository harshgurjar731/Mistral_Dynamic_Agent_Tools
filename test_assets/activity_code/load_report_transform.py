# Transform code for the last step of o2c_load_reference_data: rows added and skipped per table.
# A database step's result can take several forms: one count per statement, a count per table
# (by name, or as a list), or a total only. Counts that cannot be read are left empty and the
# step's own result is shown in the notes: nothing is guessed.

built = variables["built_row_sets"]


def step_result(word):
    for step, value in variables.items():
        if step.startswith("step_") and step.endswith("_output") and word in step and "write" in step:
            return value
    return None


def parts(value):
    """``value`` and every record inside it, outermost first."""
    found = [value] if isinstance(value, dict) else []
    inner = list(value.values()) if isinstance(value, dict) else value if isinstance(value, list) else []
    for item in inner:
        found = found + parts(item)
    return found


def is_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def added_in(name, value):
    """``value`` when ``name`` says it is the number of rows added."""
    name = name.lower()
    other = any([w in name for w in ("skip", "exist", "sent", "input", "request", "attempt", "expect", "error")])
    return value if is_count(value) and not other else None


def count_for(table, records):
    """The rows added to ``table``, as the result names it; None when it does not."""
    for record in records:
        for key, value in record.items():
            if key.lower().split(".")[-1] == table:
                if is_count(value):
                    return value
                if isinstance(value, dict):
                    record = {"table": table, **value}
        if any([isinstance(v, str) and v.lower().split(".")[-1] == table for v in record.values()]):
            for words in (("added", "insert"), ("affected", "written", "count", "rows")):
                for key, value in record.items():
                    if any([w in key.lower() for w in words]) and added_in(key, value) is not None:
                        return value
    for record in records:
        for key, value in record.items():
            if table in key.lower() and added_in(key, value) is not None:
                return value
    return None


tables, notes, missing = [], [], []
for word, row_sets in (("master", built["master_data_row_sets"]),
                       ("operating", built["operating_data_row_sets"])):
    result = step_result(word)
    if result is None:
        missing.append(word)
        continue
    records = parts(result)
    sent = [(table, len(rows)) for table, rows in row_sets.items()]
    counts = [count_for(table, records) for table, _ in sent]
    if None in counts:
        # One statement per table, in the order the tables are written.
        for record in records:
            statements = record.get("statements")
            if isinstance(statements, list) and len(statements) == len(sent):
                counts = [s.get("rows_affected") for s in statements]
    if all([is_count(c) and c <= n for c, (_, n) in zip(counts, sent)]):
        for (table, n), added in zip(sent, counts):
            tables.append({"table": table, "rows_sent": n, "rows_added": added, "rows_skipped": n - added})
        continue
    totals = [r["rows_affected"] for r in records if is_count(r.get("rows_affected"))]
    n = sum([count for _, count in sent])
    known = len(totals) > 0 and totals[0] <= n
    tables.append({"table": f"all {word} data tables", "rows_sent": n,
                   "rows_added": totals[0] if known else None,
                   "rows_skipped": n - totals[0] if known else None})
    notes.append(f"The {word} data step finished, but gives no count for each table. It returned: "
                 + json.dumps(result)[:1500])

if missing:
    # The sandbox has no exception classes: looking the message up in an empty dict stops the step.
    steps = ", ".join([k for k in variables if k.startswith("step_")])
    {}[f"No database write step found for: {', '.join(missing)} data. Step results available: {steps}."]


def total(field):
    values = [t[field] for t in tables]
    return None if None in values else sum(values)


output = {"load_report": {
    "load_run_id": built["load_run_id"],
    "tables": tables,
    "total_rows_sent": total("rows_sent"),
    "total_rows_added": total("rows_added"),
    "total_rows_skipped": total("rows_skipped"),
    "notes": notes,
}}
