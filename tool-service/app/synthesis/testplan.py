"""
Test plans — the cases a candidate must pass, and what each must produce.

The previous harness ran generated code against schema-sampled inputs and
accepted anything that did not raise. That made "verified" nearly vacuous: a
tool that answered every input with ``{"status": "error"}`` passed, because
``"sample_raw_invoice_data"`` is not an invoice and rejecting it is correct.

A plan here pairs every input with an *expectation*:

    success   the call must succeed (and match its expected output, if given)
    envelope  any well-formed result is acceptable — the input is synthetic
              and the code is only required not to crash on it
    error     the call must return an error envelope, not raise and not succeed

Only inputs that are known to be valid — worked examples, and realistic inputs
the test-plan model wrote and the input schema accepted — are held to
``success``. Schema-sampled inputs are held to ``envelope``.
"""

from __future__ import annotations

import copy
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

#: Field-name hints so a ``date`` gets a date and an ``email`` gets an email.
_NAME_HINTS: tuple[tuple[tuple[str, ...], Any], ...] = (
    (("date", "_at", "timestamp"), "2026-01-15"),
    (("email",), "person@example.com"),
    (("url", "endpoint", "link"), "https://example.com/resource"),
    (("currency",), "GBP"),
    (("country",), "GB"),
    (("postcode", "postal", "zip"), "SW1A 1AA"),
    (("phone", "mobile"), "+44 20 7946 0000"),
    (("id", "reference", "ref"), "REF-00123"),
    (("name",), "Example Name"),
    (("address",), "1 Example Street, London"),
    (("amount", "total", "value", "price", "cost"), 1250.0),
    (("rate", "percentage", "percent"), 0.05),
    (("count", "quantity", "number", "years", "age"), 3),
)

EXPECT_SUCCESS = "success"
EXPECT_ENVELOPE = "envelope"
EXPECT_ERROR = "error"


@dataclass
class TestCase:
    __test__ = False  # not a pytest class

    case_id: str
    origin: str  # example | llm | schema_full | required_only | boundary | missing_required
    kwargs: dict
    expect: str
    expected: Optional[Any] = None
    check_repeat: bool = False
    note: str = ""
    #: Where the expectation came from (design §10.3.1): computed | replayed |
    #: approved | observed | model | synthetic. Contract v3 holds an exact
    #: ``expected`` only from the first three: a model proposes inputs, never outputs (I4).
    provenance: str = ""
    #: Words that must appear in a successful answer's data: each ends one long
    #: input text the step passes on, so a missing one means it was cut short.
    must_keep: list[str] = field(default_factory=list)
    #: The rule this case proves (``req:…``), for a rule test (rule_tests.py).
    requirement: str = ""


@dataclass
class TestPlan:
    __test__ = False

    cases: list[TestCase] = field(default_factory=list)
    #: True when nothing in the plan is held to ``success`` — the plan can then
    #: only show the code does not crash, and the report says so.
    weak: bool = False

    def to_dict(self) -> dict:
        return {"weak": self.weak, "cases": [asdict(c) for c in self.cases]}

    @classmethod
    def from_dict(cls, data: dict) -> "TestPlan":
        cases = [TestCase(**c) for c in (data or {}).get("cases", [])]
        return cls(cases=cases, weak=bool((data or {}).get("weak")))

    def add(self, case: TestCase) -> None:
        self.cases.append(case)


# ── Sampling ───────────────────────────────────────────────────────────────


def _hinted(param_name: str) -> Any:
    lowered = param_name.lower()
    for needles, value in _NAME_HINTS:
        if any(needle in lowered for needle in needles):
            return value
    return None


def sample_value(param_name: str, definition: Any, depth: int = 0) -> Any:
    """One plausible value for a parameter definition."""
    if not isinstance(definition, dict):
        definition = {"type": "string", "description": str(definition)}

    if "default" in definition:
        return copy.deepcopy(definition["default"])
    enum = definition.get("enum")
    if isinstance(enum, list) and enum:
        return enum[0]
    if "examples" in definition and isinstance(definition["examples"], list) and definition["examples"]:
        return copy.deepcopy(definition["examples"][0])

    ptype = definition.get("type", "string")
    if isinstance(ptype, list):
        ptype = next((t for t in ptype if t != "null"), "string")

    if ptype == "object":
        nested = definition.get("properties")
        if isinstance(nested, dict) and nested and depth < 3:
            return {k: sample_value(k, v, depth + 1) for k, v in nested.items()}
        return {"key": "value"} if depth < 3 else {}

    if ptype == "array":
        items = definition.get("items")
        if isinstance(items, dict) and depth < 3:
            return [sample_value(param_name, items, depth + 1)]
        return ["item"]

    if ptype == "boolean":
        return True
    if ptype == "integer":
        hinted = _hinted(param_name)
        value = int(hinted) if isinstance(hinted, (int, float)) and not isinstance(hinted, bool) else 3
        return _clamp(value, definition, integer=True)
    if ptype == "number":
        hinted = _hinted(param_name)
        value = float(hinted) if isinstance(hinted, (int, float)) and not isinstance(hinted, bool) else 1250.0
        return _clamp(value, definition, integer=False)
    if ptype == "null":
        return None

    hinted = _hinted(param_name)
    if isinstance(hinted, str):
        return hinted
    return f"sample_{param_name}"


def _clamp(value, definition: dict, integer: bool):
    lo, hi = definition.get("minimum"), definition.get("maximum")
    if isinstance(lo, (int, float)) and value < lo:
        value = lo
    if isinstance(hi, (int, float)) and value > hi:
        value = hi
    return int(value) if integer else float(value)


def _boundary_value(definition: dict) -> tuple[bool, Any]:
    """An edge value for one parameter, if it has an interesting edge."""
    ptype = definition.get("type")
    if ptype == "array":
        return True, []
    if ptype in ("number", "integer"):
        lo = definition.get("minimum")
        return True, lo if isinstance(lo, (int, float)) else 0
    if ptype == "string" and not definition.get("enum"):
        return True, ""
    return False, None


# ── Plan construction ─────────────────────────────────────────────────────


def schema_cases(properties: dict, required: list[str], *, boundary: bool) -> list[TestCase]:
    """Cases derived from the input schema alone, all held to ``envelope``."""
    if not properties:
        return [TestCase("schema_empty", "schema_full", {}, EXPECT_ENVELOPE)]

    full = {name: sample_value(name, d) for name, d in properties.items()}
    cases = [TestCase("schema_full", "schema_full", full, EXPECT_ENVELOPE)]

    required_only = {k: v for k, v in full.items() if k in (required or [])}
    if required_only != full:
        cases.append(TestCase("required_only", "required_only", required_only, EXPECT_ENVELOPE))

    if boundary:
        for name, definition in properties.items():
            if not isinstance(definition, dict):
                continue
            has_edge, edge = _boundary_value(definition)
            if has_edge:
                cases.append(TestCase(
                    f"boundary_{name}", "boundary", {**full, name: edge}, EXPECT_ENVELOPE,
                    note=f"edge value for '{name}'",
                ))
    return cases


def missing_required_cases(properties: dict, required: list[str], base: dict) -> list[TestCase]:
    """Drop each required parameter in turn; the code must return an error."""
    cases = []
    for name in (required or [])[:3]:
        if name not in properties:
            continue
        kwargs = {k: v for k, v in base.items() if k != name}
        cases.append(TestCase(
            f"missing_{name}", "missing_required", kwargs, EXPECT_ERROR,
            note=f"required parameter '{name}' omitted",
        ))
    return cases


def validate_input(schema: dict, value: dict) -> Optional[str]:
    """None if ``value`` satisfies ``schema``, else the first error message."""
    try:
        import jsonschema
    except ImportError:  # pragma: no cover — declared in requirements
        return None
    try:
        jsonschema.validate(value, schema)
        return None
    except jsonschema.ValidationError as e:
        path = "/".join(str(p) for p in e.absolute_path)
        return f"{path or '(root)'}: {e.message}"
    except jsonschema.SchemaError as e:
        return f"invalid schema: {e.message}"


# ── Long text: nothing a step passes on may be cut short ───────────────────

#: How long the text of a long-text case is; a page of a document or a small file.
LONG_TEXT_CHARS = 12_000
#: Shorter example values are names and codes, not text.
_MIN_TEXT_CHARS = 20
#: A specification that says so may shorten its text.
_SHORTENS = re.compile(r"\b(truncat\w*|shorten\w*|abbreviat\w*|preview|excerpt|snippet|summar\w+|"
                       r"(first|last|up to|at most|maximum(?: of)?|max) \d[\d,]* (?:characters|chars|words|lines))\b",
                       re.IGNORECASE)


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _has_key(schema: Any, key: str) -> bool:
    if isinstance(schema, dict):
        return key in schema or any(_has_key(v, key) for v in schema.values())
    return isinstance(schema, list) and any(_has_key(v, key) for v in schema)


def long_text_case(spec: Any) -> Optional[TestCase]:
    """An example whose passed-on text is made long: the answer must hold all of it.

    A step that read files into the workflow kept only the start of each one.
    Every test text was short, so it passed, and the rows past the cut were
    missing from the run. Only text the example's own output repeats word for
    word is lengthened, and the code may still refuse the input: what fails is
    a success that quietly lost the end. ``None`` when no example passes text
    on, or the specification says the text is shortened.
    """
    words = " ".join([spec.description or "", spec.process_stage or "",
                      *(str(r.get("text") or "") for r in spec.requirements or [])])
    if _SHORTENS.search(words) or _has_key(spec.output_schema, "maxLength"):
        return None

    for number, example in enumerate(spec.examples, 1):
        passed_on = _strings(example.output)
        endings: list[str] = []

        def lengthen(value: Any, schema: Any) -> Any:
            schema = schema if isinstance(schema, dict) else {}
            if isinstance(value, dict):
                props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
                return {k: lengthen(v, props.get(k)) for k, v in value.items()}
            if isinstance(value, list):
                return [lengthen(v, schema.get("items")) for v in value]
            if (not isinstance(value, str) or len(value) < _MIN_TEXT_CHARS or not re.search(r"\s", value)
                    or any(k in schema for k in ("enum", "const", "format", "pattern", "maxLength"))
                    or not any(value in out for out in passed_on)):
                return value
            gap = "\n" if "\n" in value else " "
            endings.append(f"ENDOFTEXT{len(endings) + 1}")
            return gap.join([value] * (LONG_TEXT_CHARS // (len(value) + 1) + 1) + [endings[-1]])

        kwargs = lengthen(copy.deepcopy(example.input), spec.input_schema)
        if endings and validate_input(spec.input_schema, kwargs) is None:
            return TestCase("long_text", "long_text", kwargs, EXPECT_ENVELOPE, must_keep=endings,
                            provenance="generated",
                            note=f"example {number} with {LONG_TEXT_CHARS:,} characters of text")
    return None


# ── V7: property cases ─────────────────────────────────────────────────────


def random_value(definition: Any, rng: "random.Random", depth: int = 0) -> Any:
    """A random value that satisfies ``definition`` (types, enums, bounds, lengths)."""
    import string

    if not isinstance(definition, dict):
        definition = {"type": "string"}
    enum = definition.get("enum")
    if isinstance(enum, list) and enum:
        return copy.deepcopy(rng.choice(enum))
    ptype = definition.get("type", "string")
    if isinstance(ptype, list):
        options = [t for t in ptype if t != "null"] or ["string"]
        if "null" in ptype and rng.random() < 0.2:
            return None
        ptype = rng.choice(options)
    if ptype == "object":
        props = definition.get("properties") if isinstance(definition.get("properties"), dict) else {}
        required = set(definition.get("required") or [])
        if depth >= 3:
            return {}
        return {k: random_value(v, rng, depth + 1) for k, v in props.items()
                if k in required or rng.random() < 0.6}
    if ptype == "array":
        lo = int(definition.get("minItems") or 0)
        hi = max(lo, min(int(definition.get("maxItems") or 3), 3))
        return [random_value(definition.get("items") or {}, rng, depth + 1) for _ in range(rng.randint(lo, hi))]
    if ptype == "boolean":
        return rng.random() < 0.5
    if ptype in ("integer", "number"):
        lo = definition.get("minimum")
        hi = definition.get("maximum")
        lo = lo if isinstance(lo, (int, float)) else -1000
        hi = hi if isinstance(hi, (int, float)) else 100000
        if definition.get("exclusiveMinimum") is not None:
            lo = definition["exclusiveMinimum"] + (1 if ptype == "integer" else 1e-6)
        if hi < lo:
            hi = lo
        pick = rng.choice([lo, hi, 0 if lo <= 0 <= hi else lo, rng.uniform(lo, hi)])
        return int(round(pick)) if ptype == "integer" else round(float(pick), 4)
    if ptype == "null":
        return None
    fmt = definition.get("format")
    if fmt == "date":
        return f"20{rng.randint(20, 30)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}"
    if fmt == "date-time":
        return f"20{rng.randint(20, 30)}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}T{rng.randint(0, 23):02d}:00:00Z"
    lo = int(definition.get("minLength") or 0)
    hi = max(lo, min(int(definition.get("maxLength") or 12), 24))
    length = rng.choice([lo, hi, rng.randint(lo, hi)])
    return "".join(rng.choice(string.ascii_letters + string.digits + " -_") for _ in range(length))


def property_cases(properties: dict, required: list[str], count: int, seed: int = 7) -> list[TestCase]:
    """``count`` random valid inputs (design §10.5 V7): whatever they hold, the code
    returns an envelope — never raises — and a success matches the output schema."""
    import random

    rng = random.Random(seed)
    schema = {"type": "object", "properties": properties or {}, "required": list(required or [])}
    cases, seen = [], []
    for i in range(max(0, count) * 3):
        if len(cases) >= count:
            break
        value = random_value(schema, rng)
        if value in seen or validate_input(schema, value) is not None:
            continue
        seen.append(value)
        cases.append(TestCase(f"property_{len(cases) + 1}", "property", value, EXPECT_ENVELOPE,
                              note="a random input the schema allows", provenance="generated"))
    return cases
