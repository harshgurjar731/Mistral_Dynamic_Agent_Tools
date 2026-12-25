"""
The compiler's checks (design §8.4, §8.6).

``compile_ir(ir)`` returns the IR with record types taken from the catalog and
the diagnostics. Implemented in phase 3:

C1  every input port is fed (an edge from a node's output or a run input)
C2  record fields that are system fields take the catalog's type (string
    ``line_no`` → integer); a type that cannot be one is an error
C3  every connection exists; every entity a node names exists in the catalog
C4  constants written to / compared with a domain field are in the domain:
    SQL literals, a record's ``enum`` values, ``config.constants``
C5  no cycles; every node reachable from the entry
C7  a field the system may leave empty but the record requires → warning
E1  work that writes needs a read-write connection → blocker
E4  two nodes writing the same entity never run in one parallel group

Phase 7 follow-up (``_effect_checks`` and ``_shape_checks``):

C6  a read that may be cut short (``max_rows``) says what happens then
C8  a decision table's outcomes are exhaustive and its rules reachable
C10 every run input has a type and an example
C11 a code node's ports are within its grant, the grant within its connections
C12 an agent whose output a later step reads field by field returns typed fields
E2  a write that cannot be repeated has a probe, or a person reviews before it
E3  an external effect (send, publish) has a person review before it, or the
    user approved it as automatic
E5  writes to more than one system on one path: each later one can be undone,
    or the user accepted partial completion
E6  a write repeated per item declares the item's key
E7  a write that no test scenario reaches (``effect_coverage``)

Records are identified by name: a record's schema is one object shared by the
port that produces it and every port that consumes it, so a correction made
for one is made for all.
"""

from __future__ import annotations

import copy
from collections import defaultdict
from typing import Optional

from app.workflow_ir.model import Diagnostic, WorkflowIR

#: Catalog types whose JSON form the compiler writes into a record. Decimal
#: fields keep the record's own type until the engine carries decimals as
#: strings end to end (Appendix A.1).
_RETYPE = {"integer", "boolean", "number", "string", "text", "date", "datetime_aware", "datetime_naive", "uuid"}


def _types(schema: dict) -> set:
    t = schema.get("type")
    return set(t) if isinstance(t, list) else ({t} if t else set())


def _walk(schema: dict, path: str = ""):
    """(path, parent object schema, property name, property schema) for every property."""
    if not isinstance(schema, dict):
        return
    if "object" in _types(schema) or "properties" in schema:
        for name, prop in (schema.get("properties") or {}).items():
            if isinstance(prop, dict):
                yield (f"{path}.{name}" if path else name), schema, name, prop
                yield from _walk(prop, f"{path}.{name}" if path else name)
    if "array" in _types(schema) and isinstance(schema.get("items"), dict):
        yield from _walk(schema["items"], f"{path}[]")


class _Catalog:
    """The catalog entries the IR's systems use, loaded once."""

    def __init__(self, ir: WorkflowIR):
        from app.systems import catalog

        self.systems: dict[str, dict] = {}
        self.entities: dict[str, dict[str, dict]] = {}
        for use in ir.systems:
            if not use.connection:
                continue
            try:
                system = catalog.system(use.connection)
            except Exception:  # noqa: BLE001 — no catalog: the checks that need it are skipped
                system = None
            if system and system.get("discovery_status") == "ok":
                self.systems[use.connection] = system
                self.entities[use.connection] = {e["name"].lower(): e for e in catalog.entities(use.connection)}

    def field_for(self, connection: str, entities: list[str], name: str,
                  path: str = "") -> Optional[tuple[str, dict]]:
        """The system field that property ``name`` at ``path`` is.

        The table the path names holds it, when it does (``materials[].description``):
        tables written by one step often share column names. Otherwise the first of the
        node's entities that has it, else the one field of that name in the connection
        when all such fields share a type — either way with the widest length among the
        candidates, since a guess must not refuse a value its real column can hold."""
        known = self.entities.get(connection) or {}
        parts = path.split(".")
        ent = _named_entity(known, parts[-2].replace("[]", "")) if len(parts) > 1 else None
        for f in (ent or {}).get("fields") or []:
            if f["name"] == name:
                return ent["name"], f
        found = [(ent["name"], f) for ent in (known.get(e.lower()) for e in entities) if ent
                 for f in ent.get("fields") or [] if f["name"] == name]
        if not found:
            found = [(ent["name"], f) for ent in known.values() for f in ent.get("fields") or [] if f["name"] == name]
            if len({f["type"] for _, f in found}) > 1 or len({str(f.get("domain")) for _, f in found}) > 1:
                return None
        return (found[0][0], _widest(found[0][1], [f for _, f in found])) if found else None


def _named_entity(known: dict, name: str) -> Optional[dict]:
    """The table called ``name``, with or without its schema (``erp.materials``)."""
    name = name.lower()
    if name in known:
        return known[name]
    same = [ent for key, ent in known.items() if key.rsplit(".", 1)[-1] == name]
    return same[0] if len(same) == 1 else None


def _widest(field: dict, candidates: list[dict]) -> dict:
    lengths = [f.get("max_length") for f in candidates]
    if len(set(lengths)) < 2:
        return field
    field = {k: v for k, v in field.items() if k != "max_length"}
    if all(lengths):
        field["max_length"] = max(lengths)
    return field


def _retype(prop: dict, field: dict, zone: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Make ``prop`` the catalog field's type. Returns (note of what changed, error)."""
    from app.systems.types import json_schema

    want = json_schema(field, zone=zone)
    want_types = _types(want) - {"null"}
    have_types = _types(prop) - {"null"}
    if field.get("type") not in _RETYPE:
        return None, None
    note = None
    if have_types and have_types != want_types:
        if have_types & {"object", "array"} and not want_types & {"object", "array"}:
            return None, f"is {'/'.join(sorted(have_types))} but the system field is {field['type']}"
        nullable = "null" in _types(prop) or field.get("nullable")
        prop["type"] = sorted(want_types)[0] if not nullable else [sorted(want_types)[0], "null"]
        note = f"typed {field['type']} (was {'/'.join(sorted(have_types))})"
    elif not have_types:
        prop["type"] = want.get("type")
        note = f"typed {field['type']}"
    for key in ("format", "x-timezone", "maxLength"):
        if key in want and key not in prop:
            prop[key] = want[key]
    return note, None


def compile_ir(ir: WorkflowIR) -> tuple[WorkflowIR, list[Diagnostic]]:
    ir = ir.model_copy(deep=True)
    diags: list[Diagnostic] = []
    cat = _Catalog(ir)

    # Shared record schemas: one object per record name.
    records: dict[str, dict] = {}
    for port in [*ir.inputs, *ir.outputs, *(p for n in ir.nodes for p in (*n.inputs, *n.outputs))]:
        records.setdefault(port.name, copy.deepcopy(port.type or {}))

    # ── C2 / C4 / C7: record fields against the catalog ──────────────────
    seen: set = set()
    for node in ir.nodes:
        conn = node.config.get("connection")
        if not conn or conn not in cat.systems:
            continue
        zone = cat.systems[conn].get("timezone")
        for port in (*node.inputs, *node.outputs):
            schema = records.get(port.name) or {}
            for path, parent, name, prop in _walk(schema):
                found = cat.field_for(conn, node.config.get("entities") or [], name, path)
                if not found:
                    continue
                key = (port.name, path)
                if key in seen:
                    continue
                seen.add(key)
                entity, field = found
                ref = f"{conn}/{entity}.{name}"
                prop["x-catalog"] = ref
                note, error = _retype(prop, field, zone)
                if error:
                    diags.append(Diagnostic(code="C2", node=node.id, port=port.name, owner="data_contract",
                                            message=f"{port.name}.{path} {error} ({ref}).",
                                            fix=f"Make {port.name}.{path} a {field['type']}."))
                elif note:
                    diags.append(Diagnostic(code="C2", severity="info", node=node.id, port=port.name,
                                            message=f"{port.name}.{path} {note} from {ref}."))
                domain = field.get("domain") or {}
                if domain.get("kind") == "enum":
                    allowed = list(domain.get("values") or [])
                    if prop.get("enum"):
                        bad = [v for v in prop["enum"] if v is not None and v not in allowed]
                        if bad:
                            diags.append(Diagnostic(
                                code="C4", node=node.id, port=port.name, owner="data_contract",
                                message=f"{port.name}.{path} allows {', '.join(map(repr, bad))}, which "
                                        f"{ref} does not: it is one of {'|'.join(map(str, allowed))}.",
                                fix="Use the system's values, or map them in a step before the write."))
                    elif "string" in _types(prop):
                        prop["enum"] = allowed + ([None] if "null" in _types(prop) else [])
                if field.get("nullable") and name in (parent.get("required") or []) and \
                        "null" not in _types(prop) and node.outputs and port.name == node.outputs[0].name:
                    diags.append(Diagnostic(code="C7", severity="warning", node=node.id, port=port.name,
                                            message=f"{ref} may be empty, but {port.name}.{path} is required.",
                                            fix="Allow null, give it a default, or check it in a step."))

    for port in [*ir.inputs, *ir.outputs, *(p for n in ir.nodes for p in (*n.inputs, *n.outputs))]:
        if port.name in records:
            port.type = records[port.name]

    # ── C4: SQL and declared constants ───────────────────────────────────
    from app.workflow_ir import sql_domains

    for node in ir.nodes:
        conn = node.config.get("connection")
        if conn and node.config.get("sql") and conn in cat.systems:
            for problem in sql_domains.for_connection(conn, node.config["sql"]):
                diags.append(Diagnostic(code="C4", node=node.id, owner="database_query", message=problem,
                                        fix="Use one of the field's values."))
        for target, value in (node.config.get("constants") or {}).items():
            entity, _, field_name = str(target).partition(".")
            field = next((f for f in ((cat.entities.get(conn or "") or {}).get(entity.lower()) or {})
                          .get("fields") or [] if f["name"] == field_name), None)
            why = sql_domains._violation((field or {}).get("domain"), value)
            if why:
                diags.append(Diagnostic(code="C4", node=node.id, message=f"{target} cannot be {value!r}; it {why}.",
                                        fix="Use one of the field's values."))

    # ── C3: systems and entities exist ───────────────────────────────────
    from app.gateway import connections

    for use in ir.systems:
        if not use.connection:
            continue
        conn = connections.get(use.connection)
        if conn is None:
            diags.append(Diagnostic(code="C3", severity="blocker", owner="build_prerequisites",
                                    message=f"There is no connection {use.connection}.",
                                    fix="Connect it on the Databases page."))
            continue
        known = cat.entities.get(use.connection)
        if known is not None:
            for entity in use.entities:
                if entity.lower() not in known:
                    diags.append(Diagnostic(code="C3", owner="database_query",
                                            message=f"{use.connection} has no table {entity}.",
                                            fix=f"Use one of: {', '.join(sorted(known)[:30])}."))
        # ── E1 ──
        if use.access_needed == "read_write" and conn.access != "read_write":
            writers = sorted({n.id for n in ir.nodes if any(e.connection == use.connection for e in n.effects)})
            entities = sorted({e.entity for n in ir.nodes for e in n.effects if e.connection == use.connection})
            what = f" ({', '.join(entities)})" if entities else ""
            diags.append(Diagnostic(
                code="E1", severity="blocker", owner="build_prerequisites",
                node=writers[0] if writers else None,
                message=f"The workflow writes{what} on {use.connection}"
                        + (f" for {use.business_system}" if use.business_system else "")
                        + ", which is read-only" + (f" — steps {', '.join(writers)}" if writers else "") + ".",
                fix=f"Make {use.connection} read-write on the Databases page, or choose another connection."))

    # ── E4: concurrent writers of one entity ────────────────────────────
    # Known from the steps' SQL, it stops the build. Guessed (no SQL yet: the
    # tables each step names), it is a warning: several steps writing different
    # tables of one database in parallel is safe. One finding per group.
    groups: dict = defaultdict(list)
    for node in ir.nodes:
        if node.parallel_group:
            for effect in node.effects:
                groups[(node.parallel_group, effect.connection)].append((node.id, effect))
    for (group, conn), writes in groups.items():
        by_entity: dict = defaultdict(dict)
        for node_id, effect in writes:
            if effect.entity == "*":
                continue
            by_entity[effect.entity.lower()].setdefault(node_id, effect)
        clashes = {e: w for e, w in by_entity.items() if len(w) > 1}
        if not clashes:
            continue
        known = {e: w for e, w in clashes.items() if not any(x.inferred for x in w.values())}
        shown = known or clashes
        steps = sorted({n for w in shown.values() for n in w})
        entities = ", ".join(f"{conn}/{e}" for e in sorted(shown))
        if known:
            diags.append(Diagnostic(code="E4", node=steps[0], owner="plan_topology",
                                    message=f"{', '.join(steps)} write {entities} at the same time "
                                            f"(parallel group '{group}').",
                                    fix="Run them one after the other, or write them in one step "
                                        "(one transaction)."))
        else:
            diags.append(Diagnostic(code="E4", severity="warning", node=steps[0], owner="plan_topology",
                                    message=f"{', '.join(steps)} may write {entities} at the same time "
                                            f"(parallel group '{group}') — going by the tables they name; "
                                            "their SQL is not written yet.",
                                    fix="Run them one after the other, or write them in one step "
                                        "(one transaction)."))

    # ── C1: every input port is fed ──────────────────────────────────────
    ids = {n.id for n in ir.nodes}
    outputs = {(n.id, p.name) for n in ir.nodes for p in n.outputs}
    inputs = {p.name for p in ir.inputs}
    fed = set()
    for edge in ir.edges:
        if edge.order_only:
            continue
        src_node, _, src_port = edge.source.partition(".")
        ok = (src_node == "input" and src_port in inputs) or (src_node, src_port) in outputs
        if not ok:
            tgt = edge.target.partition(".")[0]
            diags.append(Diagnostic(code="C1", node=tgt if tgt in ids else None, owner="data_contract",
                                    message=f"{edge.target} reads {edge.source}, which no step produces.",
                                    fix="Produce it in an earlier step or make it a run input."))
        fed.add(edge.target)
    for node in ir.nodes:
        for port in node.inputs:
            if f"{node.id}.{port.name}" not in fed and port.required:
                diags.append(Diagnostic(code="C1", node=node.id, port=port.name, owner="data_contract",
                                        message=f"{node.id} needs {port.name}, which nothing gives it.",
                                        fix="Produce it in an earlier step or make it a run input."))

    # ── C5: cycles and reachability ──────────────────────────────────────
    after: dict[str, set] = defaultdict(set)
    for edge in ir.edges:
        a = edge.source.partition(".")[0]
        b = edge.target.partition(".")[0]
        if a in ids and b in ids and a != b:
            after[a].add(b)
    state: dict[str, int] = {}

    def cyclic(n: str, trail: list) -> Optional[list]:
        state[n] = 1
        for m in sorted(after[n]):
            if state.get(m) == 1:
                return trail + [n, m]
            if m not in state:
                found = cyclic(m, trail + [n])
                if found:
                    return found
        state[n] = 2
        return None

    for n in sorted(ids):
        if n not in state:
            loop = cyclic(n, [])
            if loop:
                diags.append(Diagnostic(code="C5", node=loop[-1], owner="plan_topology",
                                        message="The steps form a cycle: " + " → ".join(loop) + ".",
                                        fix="Remove the edge that leads back."))
                break
    if ir.entry in ids:
        reached, todo = {ir.entry}, [ir.entry]
        order_after: dict[str, set] = defaultdict(set)
        for edge in ir.edges:
            if edge.order_only:
                order_after[edge.source].add(edge.target)
        # Steps of one parallel group start together: reaching one reaches all.
        groups: dict[str, set] = defaultdict(set)
        group_of: dict[str, str] = {}
        for node in ir.nodes:
            if getattr(node, "parallel_group", None):
                groups[node.parallel_group].add(node.id)
                group_of[node.id] = node.parallel_group
        if any(order_after.values()):
            while todo:
                current = todo.pop()
                following = set(order_after[current]) | groups.get(group_of.get(current, ""), set())
                for m in following:
                    if m not in reached:
                        reached.add(m)
                        todo.append(m)
            # A step nothing leads to is run by the build right after the latest
            # reached step it depends on (topology_layer._wire_unreachable_steps):
            # reached, though not where the plan draws it. Only a step with no
            # reachable dependency never runs.
            by_id = {n.id: n for n in ir.nodes}
            placed: dict[str, list] = {}
            changed = True
            while changed:
                changed = False
                for n in sorted(ids - reached):
                    node = by_id[n]
                    if node.kind == "condition":
                        continue
                    producers = [d for d in node.depends_on if d in reached]
                    if producers:
                        reached.add(n)
                        placed[n] = producers
                        changed = True
            for n, producers in sorted(placed.items()):
                diags.append(Diagnostic(code="C5", severity="info", node=n, owner="plan_topology",
                                        message=f"No step leads to {n}; the build runs it after the step it "
                                                f"depends on ({', '.join(producers)}).",
                                        fix="Draw it into the plan where it belongs, if that is not the place."))
            for n in sorted(ids - reached):
                diags.append(Diagnostic(code="C5", severity="warning", node=n, owner="plan_topology",
                                        message=f"{n} is never reached from {ir.entry}, and depends on no step "
                                                "that is: it would never run.",
                                        fix="Connect it, or remove it."))
    diags.extend(_effect_checks(ir))
    diags.extend(_shape_checks(ir))
    return ir, diags


# ── Effects (E2, E3, E5, E6) ────────────────────────────────────────────────


_EXTERNAL = {"send", "publish"}


def _predecessors(ir: WorkflowIR) -> dict[str, set]:
    before: dict[str, set] = defaultdict(set)
    ids = {n.id for n in ir.nodes}
    for edge in ir.edges:
        a = edge.source.partition(".")[0]
        b = edge.target.partition(".")[0]
        if a in ids and b in ids and a != b:
            before[b].add(a)
    return before


def _paths_to(ir: WorkflowIR, target: str, before: dict[str, set], limit: int = 200) -> list[list[str]]:
    """The paths from the entry (or any node with nothing before it) to ``target``."""
    paths: list[list[str]] = []

    def walk(node: str, trail: list[str]) -> None:
        if len(paths) >= limit:
            return
        preds = [p for p in sorted(before.get(node) or ()) if p not in trail]
        if not preds or node == ir.entry:
            paths.append(list(reversed(trail + [node])))
            return
        for p in preds:
            walk(p, trail + [node])

    walk(target, [])
    return paths


def _reviewed_on_every_path(ir: WorkflowIR, node_id: str, before: dict[str, set]) -> bool:
    kinds = {n.id: n.kind for n in ir.nodes}
    paths = _paths_to(ir, node_id, before)
    return bool(paths) and all(any(kinds.get(m) == "human_review" for m in path[:-1]) for path in paths)


def _writes(node) -> bool:
    return bool(node.effects) or bool(node.config.get("writes"))


def _effect_checks(ir: WorkflowIR) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    before = _predecessors(ir)
    approvals = ir.approvals or {}
    automatic = set(approvals.get("automatic_actions") or [])
    unreviewed_ok = set(approvals.get("unreviewed_writes") or [])
    for node in ir.nodes:
        if not _writes(node):
            continue
        # E2: the gateway can tell whether a write already happened.
        idem = node.config.get("idempotency")
        if idem and node.id not in unreviewed_ok:
            safe = idem in ("natural", "keyed") or (idem == "ledger" and node.config.get("probe"))
            if not safe and not _reviewed_on_every_path(ir, node.id, before):
                diags.append(Diagnostic(
                    code="E2", node=node.id, owner="database_query",
                    message=(f"{node.id} writes in a way that cannot be repeated safely "
                             + ("and has no probe to tell whether it already happened"
                                if idem == "ledger" else "(idempotency none)") + "."),
                    fix="Give the write a probe (one SELECT that finds its result), make it repeatable "
                        "(ON CONFLICT, a fixed value), or have a person review before it."))
        # E3: external effects need a person or the user's approval.
        external = [e for e in node.effects if e.action in _EXTERNAL]
        if external and node.id not in automatic and not _reviewed_on_every_path(ir, node.id, before):
            what = ", ".join(sorted({f"{e.action} {e.entity}" for e in external}))
            diags.append(Diagnostic(
                code="E3", node=node.id, owner="oversight",
                message=f"{node.id} acts outside the workflow ({what}) with nobody reviewing it first.",
                fix="Add a human review step before it, or approve it as automatic at plan review."))
        # E6: a write repeated per item needs the item's key.
        per_item = node.kind == "loop" or bool(node.config.get("for_each"))
        if per_item and not node.config.get("item_key"):
            diags.append(Diagnostic(
                code="E6", node=node.id, owner="plan_topology",
                message=f"{node.id} writes once per item but does not say what identifies an item.",
                fix="Set item_key to the expression naming one item (e.g. item.shipment_no), so a retry "
                    "skips the items already written."))
    # E5: writes to several systems on one path.
    if not approvals.get("partial_completion"):
        writers = {n.id: n for n in ir.nodes if n.effects}
        for node in writers.values():
            for path in _paths_to(ir, node.id, before):
                earlier = [writers[m] for m in path[:-1] if m in writers]
                others = {e.connection for w in earlier for e in w.effects} - {e.connection for e in node.effects}
                if others and not node.config.get("compensation"):
                    diags.append(Diagnostic(
                        code="E5", severity="warning", node=node.id, owner="plan_topology",
                        message=(f"{node.id} writes to {', '.join(sorted({e.connection for e in node.effects}))} "
                                 f"after {', '.join(sorted(others))} was already changed; if it fails, the "
                                 "earlier change stays."),
                        fix="Give it a compensation (how to undo the earlier change), or accept partial "
                            "completion at plan review."))
                    break
    return diags


# ── Shapes (C6, C8, C10, C11, C12) ─────────────────────────────────────────


def _is_text(schema: dict) -> bool:
    t = (schema or {}).get("type")
    types = set(t) if isinstance(t, list) else {t}
    return not (schema or {}).get("properties") and bool(types & {"string", None}) and \
        not (schema or {}).get("items")


def _shape_checks(ir: WorkflowIR) -> list[Diagnostic]:
    diags: list[Diagnostic] = []
    # C6: a read that may be cut short.
    for node in ir.nodes:
        if node.config.get("max_rows") and node.config.get("returns", "many") == "many" \
                and not _writes(node) and node.config.get("on_truncation") not in ("fail", "process_partial",
                                                                                     "page_all"):
            diags.append(Diagnostic(
                code="C6", severity="warning", node=node.id, owner="database_query",
                message=f"{node.id} reads at most {node.config['max_rows']} rows and says nothing about "
                        "what happens when there are more.",
                fix="Set on_truncation: fail, process_partial (later steps are told) or page_all."))
    # C8: decision tables are exhaustive.
    for node in ir.nodes:
        table = node.config.get("decision_table")
        if node.kind != "decision" or not isinstance(table, dict):
            continue
        try:
            from app.expressions import decisions

            env = {p.name: p.type for p in node.inputs}
            problems = decisions.compile_table(table, env).check()
        except Exception as e:  # noqa: BLE001 — the step maker reports the same error
            problems = [{"code": "C8", "message": f"the table does not compile: {e}"}]
        for problem in problems:
            if problem.get("code") != "C8":
                continue
            diags.append(Diagnostic(code="C8", severity=problem.get("severity") or "error", node=node.id,
                                    owner="expression_steps", message=f"{node.id}: {problem['message']}",
                                    fix="Add a rule for the case, or a last row of '-' for everything else."))
    # C10: run inputs have a type and an example.
    for port in ir.inputs:
        if not (port.type or {}).get("type") and not (port.type or {}).get("properties"):
            diags.append(Diagnostic(code="C10", node=None, port=port.name, owner="data_contract",
                                    message=f"Run input {port.name} has no type.",
                                    fix="Give the record a schema in the data contract."))
        elif ir.examples and port.name not in ir.examples and port.required:
            diags.append(Diagnostic(code="C10", severity="warning", port=port.name, owner="input_schema",
                                    message=f"Run input {port.name} has no example value.",
                                    fix="Add an example built from a real record."))
    # C11: code ports within the grant, the grant within the linked connections.
    linked = {s.connection for s in ir.systems if s.connection}
    for node in ir.nodes:
        if node.kind != "code":
            continue
        ports = set(node.config.get("ports") or [])
        grant = node.config.get("grant")
        if grant is None:
            continue
        granted = set(grant or [])
        if ports - granted:
            diags.append(Diagnostic(code="C11", node=node.id, owner="activities",
                                    message=f"{node.id} uses {', '.join(sorted(ports - granted))}, which its "
                                            "grant does not include.",
                                    fix="Grant the operation, or stop using it."))
        outside = {g for g in granted if g.partition(".")[0] not in linked}
        if linked and outside:
            diags.append(Diagnostic(code="C11", node=node.id, owner="build_prerequisites",
                                    message=f"{node.id} is granted {', '.join(sorted(outside))}, on a system "
                                            "this workflow is not linked to.",
                                    fix="Link that system, or remove the grant."))
    # C12: free-text agent output read by a step that needs fields (anything but
    # another agent or a person). Records share one schema, so the producer's
    # type is the reader's: a text record cannot carry the fields a reader wants.
    by_record: dict[str, list] = defaultdict(list)
    for node in ir.nodes:
        for port in node.inputs:
            by_record[port.name].append(node)
    for node in ir.nodes:
        if node.kind != "agent":
            continue
        for port in node.outputs:
            if not _is_text(port.type):
                continue
            readers = [n for n in by_record.get(port.name, []) if n.kind not in ("agent", "human_review")]
            for reader in readers[:1]:
                diags.append(Diagnostic(
                    code="C12", node=node.id, port=port.name, owner="data_contract",
                    message=f"{node.id} returns {port.name} as free text, but {reader.id} ({reader.kind}) "
                            "needs its fields.",
                    fix="Give the agent's output a structured schema."))
    return diags


def effect_coverage(ir: WorkflowIR, reached: set[str]) -> list[Diagnostic]:
    """E7: the writing steps no test scenario reached (``reached``: step ids that ran)."""
    return [Diagnostic(code="E7", severity="warning", node=n.id, owner="scenario_design",
                       message=f"{n.id} changes data, and no test scenario reached it.",
                       fix="Add a scenario whose input takes the branch that leads to it.")
            for n in ir.nodes if _writes(n) and n.id not in reached]


def blockers(diags: list[Diagnostic]) -> list[Diagnostic]:
    return [d for d in diags if d.severity in ("blocker", "error")]
