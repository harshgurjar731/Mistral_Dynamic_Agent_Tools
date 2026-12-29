"""
Static checks for contract v3 code (design §10.5, rungs V1 and V1b).

V1 (v3 part)
    ``run(inputs, ports)`` with exactly two positional parameters; no direct
    clock or randomness (``datetime.now``, ``time.time``… — use
    ``ports.clock`` / ``ports.random``); no reaching into the ports object's
    private attributes (``ports._transport``) — the token lives there.

V1b data-literal check — the rule that stops mock data
    Code that answers from records written into the module, instead of
    reading them through ports, passes example-based tests and is useless in
    production (the ``_MOCK_DB`` activity of 2026-12-21). So a v3 module fails when:

    1. it holds a literal collection of more than ``MAX_LITERAL_ITEMS``
       records (dicts), or of more than ``MAX_LITERAL_SCALARS`` scalars,
       unless it is assigned to a name the spec declares in ``constants``
       (a fixed code table from the process document);
    2. a string literal in it equals a record-identifying value from the test
       data — an input or expected value that looks like an identifier, a
       code with digits or a date (``"SHP-1001"``, ``"2025-01-10"``) —
       unless the value is in a declared enum or a declared constant;
    3. the spec grants ports but the code never calls one.

Each finding is a ``code`` fault with the message "do not embed data; read it
through ports", so repair removes the data instead of tuning it.
"""

from __future__ import annotations

import ast
import re
from typing import Any, Iterable, Optional

#: Records (dict literals) one literal collection may hold.
MAX_LITERAL_ITEMS = 8
#: Scalars one literal collection may hold.
MAX_LITERAL_SCALARS = 32
#: A string from the test data counts as record-identifying when it has a digit
#: and at least this many characters (``"SH-1"`` is short but still an id: see _IDENTIFIER).
_MIN_ID_LENGTH = 4
_IDENTIFIER = re.compile(r"^(?=.*\d)[A-Za-z0-9][A-Za-z0-9_\-./:@ ]{2,}$")
_PORT_CALL_METHODS = frozenset({"call", "paginate", "read", "read_table", "write", "fetch"})
_PORT_KINDS = frozenset({"db", "api", "files", "mail", "queue", "web"})


def _run_def(tree: ast.Module) -> Optional[ast.FunctionDef]:
    return next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run"), None)


def _dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def signature_problem(tree: ast.Module) -> Optional[str]:
    run = _run_def(tree)
    if run is None:
        return "No top-level function named `run`."
    positional = run.args.posonlyargs + run.args.args
    if len(positional) != 2 or run.args.vararg or run.args.kwarg:
        return ("`run` must be exactly `def run(inputs: dict, ports: Ports) -> dict` — the step's inputs "
                "as one dict, and the ports it reaches systems through.")
    return None


def _ports_name(tree: ast.Module) -> str:
    run = _run_def(tree)
    positional = (run.args.posonlyargs + run.args.args) if run else []
    return positional[1].arg if len(positional) == 2 else "ports"


def call_problem(tree: ast.Module) -> Optional[str]:
    """Direct clock/randomness, and private attributes of the ports object."""
    from app.synthesis import policy

    ports_name = _ports_name(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _dotted(node.func)
            for forbidden, instead in policy.V3_FORBIDDEN_CALLS.items():
                if name == forbidden or name.endswith("." + forbidden):
                    return (f"`{name}()` is not allowed: use `{instead}` so tests can freeze the clock "
                            f"(line {node.lineno}).")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            root = node
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id == ports_name:
                return (f"`{_dotted(node) or node.attr}` reaches into the ports object; use only its public "
                        f"ports (db, api, files, mail, queue, web, clock, random, log) (line {node.lineno}).")
    return None


def calls_ports(tree: ast.Module) -> bool:
    """Whether the code calls a system through ports (``ports.<kind>.<method>(…)``)."""
    ports_name = _ports_name(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in _PORT_CALL_METHODS:
            owner = node.func.value
            if isinstance(owner, ast.Attribute) and owner.attr in _PORT_KINDS \
                    and isinstance(owner.value, ast.Name) and owner.value.id == ports_name:
                return True
    # Aliased ports (`db = ports.db`, then `db.call(...)`): a call on any name bound from ports.<kind>.
    aliases = {t.id for n in ast.walk(tree) if isinstance(n, ast.Assign)
               for t in n.targets if isinstance(t, ast.Name)
               and isinstance(n.value, ast.Attribute) and n.value.attr in _PORT_KINDS
               and isinstance(n.value.value, ast.Name) and n.value.value.id == ports_name}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in _PORT_CALL_METHODS and isinstance(node.func.value, ast.Name) \
                and node.func.value.id in aliases:
            return True
    return False


# ── V1b ───────────────────────────────────────────────────────────────────


def _scalars(value: Any) -> Iterable[Any]:
    if isinstance(value, dict):
        for v in value.values():
            yield from _scalars(v)
    elif isinstance(value, list):
        for v in value:
            yield from _scalars(v)
    elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
        yield value


def _identifying(value: Any) -> bool:
    return isinstance(value, str) and len(value.strip()) >= _MIN_ID_LENGTH \
        and bool(_IDENTIFIER.match(value.strip()))


def _enum_values(schema: Any) -> set:
    found: set = set()
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key in ("enum", "examples") and isinstance(value, list):
                found.update(v for v in value if isinstance(v, str))
            elif key == "const" and isinstance(value, str):
                found.add(value)
            else:
                found |= _enum_values(value)
    elif isinstance(schema, list):
        for item in schema:
            found |= _enum_values(item)
    return found


def _assigned_name(parents: dict, node: ast.AST) -> Optional[str]:
    """The module- or function-level name a literal is assigned to, if any."""
    current = node
    while current in parents:
        parent = parents[current]
        if isinstance(parent, (ast.Assign, ast.AnnAssign)):
            targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            return names[0] if names else None
        if isinstance(parent, (ast.FunctionDef, ast.Module)):
            return None
        current = parent
    return None


def _size(node: ast.AST) -> tuple[int, int]:
    """(records, scalars) directly in a literal collection."""
    elements = node.values if isinstance(node, ast.Dict) else getattr(node, "elts", [])
    records = sum(1 for e in elements if isinstance(e, ast.Dict))
    scalars = sum(1 for e in elements if isinstance(e, ast.Constant))
    return records, scalars


def data_literal_problem(tree: ast.Module, spec, test_values: Iterable[Any]) -> Optional[str]:
    """V1b. ``test_values``: every input and expected value of the test plan and the examples."""
    declared = {str(c.get("name")) for c in (spec.constants or []) if isinstance(c, dict)}
    allowed_values = _enum_values(spec.input_schema) | _enum_values(spec.output_schema or {})
    for port in spec.ports or []:
        allowed_values |= _enum_values(port.get("input_schema") or {})
        allowed_values |= _enum_values(port.get("output_schema") or {})
    allowed_values.update(str(p.get("ref")) for p in spec.ports or [])

    # A code or date a rule itself states ("grade A1 gets…") belongs in the code.
    stated = " ".join([spec.process_stage or "",
                       *(f"{r.get('text')} {r.get('quote')} {r.get('clarification')}" for r in spec.requirements or []),
                       *(str(i.get("body") or "") for i in spec.industry_knowledge or [])])

    parents: dict = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
            records, scalars = _size(node)
            if records > MAX_LITERAL_ITEMS or scalars > MAX_LITERAL_SCALARS:
                name = _assigned_name(parents, node)
                if name and name in declared:
                    continue
                what = f"{records} records" if records > MAX_LITERAL_ITEMS else f"{scalars} values"
                return (f"Line {node.lineno} holds a literal table of {what}"
                        + (f" (`{name}`)" if name else "") + ". Do not embed data; read it through ports. "
                        "A fixed code table from the process document must be declared in the spec's "
                        "constants.")

    suspicious = {v.strip() for v in test_values if _identifying(v)} - allowed_values
    suspicious = {v for v in suspicious if not re.search(rf"(?<!\w){re.escape(v)}(?!\w)", stated)}
    if suspicious:
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and node.value.strip() in suspicious:
                name = _assigned_name(parents, node)
                if name and name in declared:
                    continue
                return (f"Line {node.lineno} contains {node.value!r}, a value from the test data. Do not embed "
                        "data; read it through ports. The code must compute its answer from its inputs and "
                        "what the ports return, never from records written into the module.")

    if spec.ports and not calls_ports(tree):
        refs = ", ".join(str(p.get("ref")) for p in spec.ports)
        return (f"The step is granted {refs}, but the code never calls a port. Do not embed data; read it "
                "through ports.")
    return None


def test_values(spec, plan) -> list[Any]:
    """Every scalar in the examples' and test cases' inputs and expected outputs."""
    values: list[Any] = []
    for example in spec.examples:
        values += list(_scalars(example.input))
        if example.output is not None:
            values += list(_scalars(example.output))
    for case in getattr(plan, "cases", []) or []:
        values += list(_scalars(case.kwargs))
        if case.expected is not None:
            values += list(_scalars(case.expected))
    return values
