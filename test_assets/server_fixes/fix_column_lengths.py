"""Correct the text length limits in a workflow's saved database steps.

The planner gave every column the limit of the first table that has a column of the
same name. This sets each limit to its own table's, as recorded in the system catalog.
It changes only "maxLength" values, never the SQL or any data. Run inside the backend container:

    docker compose exec -T backend python - < fix_column_lengths.py          (shows the changes)
    docker compose exec -T backend python - apply < fix_column_lengths.py    (makes them)
"""
import json
import sys
import time

from app.database import SessionLocal
from app.db_connections.models import DatabaseQuery
from app.systems.catalog import _norm
from app.systems.models import EntityRecord

WORKFLOW = "o2c_load_reference_data"
APPLY = "apply" in sys.argv[1:]


def correct(schema, tables, table, changes):
    """Walk ``schema``; ``table`` is the table whose rows are being described."""
    for name, prop in (schema.get("properties") or {}).items():
        if not isinstance(prop, dict):
            continue
        column = (tables.get(table) or {}).get(name)
        if column is not None and "maxLength" in prop and prop["maxLength"] != column.get("max_length"):
            changes.append(f"{table}.{name}: {prop['maxLength']} -> {column.get('max_length') or 'no limit'}")
            if column.get("max_length"):
                prop["maxLength"] = column["max_length"]
            else:
                del prop["maxLength"]
        inner = name.lower() if name.lower() in tables else table
        correct(prop, tables, inner, changes)
        if isinstance(prop.get("items"), dict):
            correct(prop["items"], tables, inner, changes)


db = SessionLocal()
backup = {}
queries = db.query(DatabaseQuery).filter(DatabaseQuery.workflow_name == WORKFLOW).all()
if not queries:
    print(f"No saved database steps found for {WORKFLOW}.")
for q in queries:
    tables = {}
    for e in db.query(EntityRecord).filter(EntityRecord.connection == _norm(q.connection_name),
                                           EntityRecord.workspace_id == q.workspace_id):
        fields = json.loads(e.definition or "{}").get("fields") or []
        tables[e.name.split(".")[-1].lower()] = {f["name"]: f for f in fields}
    schema, changes = json.loads(q.input_schema or "{}"), []
    correct(schema, tables, None, changes)
    print(f"{q.name}: {len(tables)} tables known, {len(changes)} limit(s) to correct")
    for c in changes:
        print("   ", c)
    if changes:
        backup[q.name] = q.input_schema
        q.input_schema = json.dumps(schema)
if APPLY and backup:
    path = f"/srv/data/query_schemas_backup_{int(time.time())}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(backup, f)
    db.commit()
    print("Applied. The old versions are in", path)
else:
    db.rollback()
    print("Nothing was changed." + (" Run again with 'apply' to make these changes." if backup else ""))
db.close()
