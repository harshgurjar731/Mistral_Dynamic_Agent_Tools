"""
Typed carriers for the synthesis pipeline.

``SynthesisSpec`` is the contract between a caller and this service: what to
build, for whom (``purpose``), and how to tell that it works (``output_schema``
and ``examples``). Everything downstream reads it; nothing re-derives it.

``Verdict`` and ``Candidate`` carry what the verification loop learns. A
verdict names the *fault class* of a failure — code, spec, harness or
transport — because each one demands a different response, and routing them
all to "repair the code" is how correct code used to be rewritten until the
attempt budget ran out.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from typing import Any, Literal, Optional

Purpose = Literal["tool", "activity"]
#: ``ported``: contract v3 code that reaches systems through ports (design §5.4).
Kind = Literal["pure", "http", "ported"]
Contract = Literal["v2", "v3"]

#: Where an example's expected output came from (design §10.3.1). Only these
#: may be held as exact expected values under contract v3: a model may propose
#: inputs, never the outputs code is judged against (I4).
TRUSTED_PROVENANCE = ("computed", "replayed", "approved")
Fault = Literal["code", "spec", "harness", "transport"]

PURE_API_DETAILS = "No external API. This is a pure computation using the standard library."

#: Python type names models write into JSON Schema, and what they mean.
_TYPE_FIXES = {
    "float": "number", "double": "number", "decimal": "number", "int": "integer",
    "str": "string", "text": "string", "bool": "boolean", "dict": "object",
    "map": "object", "list": "array", "tuple": "array",
}


def fix_schema_types(schema: Any) -> Any:
    """Rewrite Python-flavoured ``"type"`` values to JSON Schema, recursively."""
    if isinstance(schema, dict):
        out = {}
        for key, value in schema.items():
            if key == "type" and isinstance(value, str):
                out[key] = _TYPE_FIXES.get(value.lower(), value.lower())
            elif key == "type" and isinstance(value, list):
                out[key] = [_TYPE_FIXES.get(str(v).lower(), str(v).lower()) for v in value]
            else:
                out[key] = fix_schema_types(value)
        return out
    if isinstance(schema, list):
        return [fix_schema_types(v) for v in schema]
    return schema


def normalise_input_schema(parameters: Any, required: Optional[list] = None) -> dict:
    """Coerce every parameter shape callers send into one JSON-Schema object.

    Accepted: a full ``{"type": "object", "properties": ...}`` schema; the
    double-nested ``{"properties": {"type": "object", "properties": ...}}``
    some callers produce; and a bare ``{"x": {...}}`` property map.
    """
    params = dict(parameters or {}) if isinstance(parameters, dict) else {}

    props = params.get("properties")
    if isinstance(props, dict) and props.get("type") == "object" and "properties" in props:
        inner_required = props.get("required")
        params = {**params, "properties": props["properties"]}
        if isinstance(inner_required, list) and not params.get("required"):
            params["required"] = inner_required

    if "properties" not in params and params and params.get("type") != "object":
        if all(isinstance(v, (dict, str)) for v in params.values()):
            params = {"properties": params}

    properties = params.get("properties") if isinstance(params.get("properties"), dict) else {}
    # A bare string definition is a description.
    properties = {
        k: (v if isinstance(v, dict) else {"type": "string", "description": str(v)})
        for k, v in properties.items()
    }

    req = required if isinstance(required, list) and required else params.get("required")
    req = [r for r in (req or []) if isinstance(r, str) and r in properties]

    schema = {"type": "object", "properties": fix_schema_types(properties), "required": req}
    return schema


@dataclass
class Example:
    """One worked example: an input and, for activities, its exact output."""

    input: dict
    output: Optional[Any] = None
    note: str = ""
    #: computed | replayed | approved | model | "" (not stated). See TRUSTED_PROVENANCE.
    provenance: str = ""

    @classmethod
    def parse(cls, raw: Any) -> Optional["Example"]:
        if not isinstance(raw, dict):
            return None
        inp = raw.get("input", raw.get("inputs", raw.get("arguments")))
        if not isinstance(inp, dict):
            return None
        out = raw.get("output", raw.get("expected_output", raw.get("expected")))
        return cls(input=inp, output=out, note=str(raw.get("note") or raw.get("explanation") or ""),
                   provenance=str(raw.get("provenance") or "").strip().lower())

    def trusted(self) -> bool:
        return self.provenance in TRUSTED_PROVENANCE


@dataclass
class SynthesisSpec:
    """The normalised request to build one tool or activity."""

    name: str
    description: str
    purpose: Purpose = "tool"
    kind: Kind = "pure"
    input_schema: dict = field(default_factory=lambda: {"type": "object", "properties": {}, "required": []})
    output_schema: Optional[dict] = None
    examples: list[Example] = field(default_factory=list)
    api_details: str = PURE_API_DETAILS
    expected_output_shape: str = ""
    secrets: list[str] = field(default_factory=list)
    side_effects: str = "none"
    #: Canned HTTP replies for the sandbox's ``requests`` stub:
    #: ``[{"status": 200, "json": {...}}]``. Without them every call raises
    #: ConnectionError, which still exercises the error paths.
    http_fixtures: list[dict] = field(default_factory=list)
    origin: str = "explicit"
    #: A rebuild after the previous version failed at run time:
    #: ``{"previous_code", "runtime_error", "comment", "failing_input",
    #: "directives"}``. The generator is shown the code that failed, what went
    #: wrong and what the user asked for, so the new version fixes that failure
    #: — the way the user said — rather than starting from nothing.
    #: ``directives`` are the user's instructions as a checklist: every one is
    #: mandatory and is repeated in each repair round.
    feedback: dict = field(default_factory=dict)
    #: Inputs earlier versions failed on at run time. Every new version must run
    #: each of them without error and with output matching the output schema —
    #: so a fix, once made, stays made through later rebuilds.
    regression_inputs: list[dict] = field(default_factory=list)
    #: Reviewed facts about the industry the code must follow — rules and
    #: thresholds to enforce, formulas to compute with, standards for formats:
    #: ``[{"ref", "title", "category", "force", "body", "jurisdiction", "as_of"}]``.
    #: Shown to the generator and to the reference implementation, so both
    #: compute the same thing the industry's way.
    industry_knowledge: list[dict] = field(default_factory=list)
    #: The rules of the business-process stage an activity performs — its
    #: decision and the condition of each outcome, controls, regulations,
    #: exceptions and the data it reads and produces — as text from the
    #: business's process document. Shown to the generator, the reference
    #: implementation and the test planner. "" for code outside a process.
    process_stage: str = ""
    #: The user's own requirements this code carries out, each quoted from
    #: their request: ``[{"id": "req:…", "type", "text", "quote"}]``. Shown to
    #: the generator, the reference implementation and the test planner, so a
    #: number or boundary the user stated is not lost in the author's paraphrase.
    requirements: list[dict] = field(default_factory=list)
    #: Where the code sits in its workflow: what the step is for, what the steps
    #: before it send, what the steps after it read. Background for the generator
    #: only — the schemas, rules and tests say what is correct — so it is not part
    #: of the specification's identity (:meth:`content_hash`).
    workflow_context: str = ""
    #: "v2": ``run(**kwargs)``; "v3": ``run(inputs, ports)`` — no I/O but through
    #: ports, run in the isolated runner, no embedded data (design §5.4, §10.1).
    contract: Contract = "v2"
    #: v3: the operations the code may call, each
    #: ``{"ref", "effect", "port", "description", "input_schema", "output_schema"}``.
    #: Rendered as typed stubs in the prompt; the grant at run time.
    ports: list[dict] = field(default_factory=list)
    #: v3: fixed code tables from the process document the module may embed
    #: (``[{"name", "reason"}]``) — exempt from the data-literal check (V1b).
    constants: list[dict] = field(default_factory=list)
    #: v3: where the tests reach the gateway — ``{"url", "token", "mode", "as_of"}``
    #: for a copy or a simulate-mode connection. Never stored or hashed: the token expires.
    test_gateway: dict = field(default_factory=dict)

    @property
    def v3(self) -> bool:
        return self.contract == "v3"

    @property
    def grant(self) -> dict:
        """``{ref: effect}`` for the runner."""
        return {str(p["ref"]): str(p.get("effect") or "read") for p in self.ports if p.get("ref")}

    @property
    def writes(self) -> bool:
        return any(str(p.get("effect") or "") in ("write", "external") for p in self.ports)

    # ── Construction ────────────────────────────────────────────────────

    @classmethod
    def from_request(cls, **kw) -> "SynthesisSpec":
        """Build from a request body, accepting both v1 and v2 field names."""
        input_schema = normalise_input_schema(
            kw.get("input_schema") or kw.get("parameters"), kw.get("required")
        )
        output_schema = kw.get("output_schema")
        output_schema = fix_schema_types(output_schema) if isinstance(output_schema, dict) and output_schema else None

        purpose = kw.get("purpose") if kw.get("purpose") in ("tool", "activity") else "tool"
        contract = "v3" if str(kw.get("contract") or "").lower() == "v3" else "v2"
        ports = _ports(kw.get("ports")) if contract == "v3" else []
        api_details = str(kw.get("api_details") or "").strip() or PURE_API_DETAILS
        kind = kw.get("kind")
        if contract == "v3":
            # I/O goes through ports only: no HTTP code, no credentials, no canned
            # replies (design §10.1: secrets, http_fixtures, api_details retired).
            kind = "ported" if ports else "pure"
            api_details = ("Systems are reached only through the ports listed below."
                           if ports else PURE_API_DETAILS)
        elif kind not in ("pure", "http"):
            kind = "pure" if _looks_pure(api_details) else "http"

        examples = [e for e in (Example.parse(x) for x in (kw.get("examples") or [])) if e]
        side_effects = str(kw.get("side_effects") or "none").strip().lower()
        if side_effects not in ("none", "read-only", "write", "delete"):
            side_effects = "none"

        return cls(
            name=str(kw.get("name") or "").strip(),
            description=str(kw.get("description") or "").strip(),
            purpose=purpose,
            kind=kind,
            input_schema=input_schema,
            output_schema=output_schema,
            examples=examples,
            api_details=api_details,
            expected_output_shape=str(kw.get("expected_output_shape") or "").strip(),
            secrets=[] if contract == "v3" else [str(s) for s in (kw.get("secrets") or []) if str(s).strip()],
            side_effects=side_effects,
            http_fixtures=[] if contract == "v3" else [f for f in (kw.get("http_fixtures") or [])
                                                       if isinstance(f, dict)],
            origin=str(kw.get("origin") or "explicit"),
            feedback=_feedback(kw.get("feedback")),
            regression_inputs=_regressions(kw.get("regression_inputs")),
            industry_knowledge=_industry(kw.get("industry_knowledge")),
            process_stage=str(kw.get("process_stage") or "").strip()[:PROCESS_STAGE_CHARS],
            requirements=_requirements(kw.get("requirements")),
            workflow_context=str(kw.get("workflow_context") or "").strip()[:WORKFLOW_CONTEXT_CHARS],
            contract=contract,
            ports=ports,
            constants=[c for c in (kw.get("constants") or []) if isinstance(c, dict) and c.get("name")]
            if contract == "v3" else [],
            test_gateway=dict(kw.get("test_gateway") or {}) if contract == "v3" else {},
        )

    @classmethod
    def from_dict(cls, data: dict) -> "SynthesisSpec":
        return cls.from_request(**data)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["examples"] = [asdict(e) for e in self.examples]
        data.pop("test_gateway", None)     # a token: never stored
        return data

    # ── Views ───────────────────────────────────────────────────────────

    @property
    def properties(self) -> dict:
        props = self.input_schema.get("properties")
        return props if isinstance(props, dict) else {}

    @property
    def required(self) -> list[str]:
        return list(self.input_schema.get("required") or [])

    def content_hash(self) -> str:
        """Identity for deduplication: everything that changes what gets built."""
        payload = json.dumps(
            {
                "name": self.name,
                "purpose": self.purpose,
                "kind": self.kind,
                "description": self.description,
                "input_schema": self.input_schema,
                "output_schema": self.output_schema,
                "examples": [asdict(e) for e in self.examples],
                "api_details": self.api_details,
                # Only when present, so every spec without it keeps its identity.
                **({"feedback": self.feedback} if self.feedback else {}),
                **({"regression_inputs": self.regression_inputs} if self.regression_inputs else {}),
                **({"industry_knowledge": self.industry_knowledge} if self.industry_knowledge else {}),
                **({"process_stage": self.process_stage} if self.process_stage else {}),
                **({"requirements": self.requirements} if self.requirements else {}),
                **({"contract": "v3", "ports": self.ports, "constants": self.constants} if self.v3 else {}),
            },
            sort_keys=True,
            default=str,
        )
        return sha256(payload.encode()).hexdigest()

    def tool_schema(self) -> dict:
        """The function-calling schema agents and the catalogue see."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.properties,
                    "required": self.required,
                },
            },
        }


_PORT_KEYS = ("ref", "effect", "port", "description", "input_schema", "output_schema")


def _ports(raw) -> list[dict]:
    """Granted operations with only the known keys; at most 20, refs unique."""
    out: list[dict] = []
    seen: set = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not str(item.get("ref") or "").strip():
            continue
        ref = str(item["ref"]).strip()
        if ref in seen:
            continue
        seen.add(ref)
        clean = {k: item[k] for k in _PORT_KEYS if k in item}
        clean["ref"] = ref
        clean["effect"] = str(item.get("effect") or "read")
        clean["port"] = str(item.get("port") or "db")
        out.append(clean)
    return out[:20]


def _looks_pure(api_details: str) -> bool:
    text = (api_details or "").lower()
    return (
        not text
        or "no external api" in text
        or "pure computation" in text
        or ("http" not in text and "endpoint" not in text and "api" not in text)
    )


# ── Verification results ───────────────────────────────────────────────────


@dataclass
class CaseReport:
    """One test case's outcome, kept for the repair prompt and the report."""

    case_id: str
    origin: str
    ok: bool
    expectation: str
    detail: str = ""
    input: Any = None
    expected: Any = None
    actual: Any = None


@dataclass
class Verdict:
    """One verification pass's finding on a candidate.

    ``diagnostic`` is what the repair model is shown, so it must be complete —
    a truncated traceback sends the model to fix a symptom it cannot see.
    """

    ok: bool
    stage: str = ""
    diagnostic: str = ""
    fault: Optional[Fault] = None
    #: Set when a verifier fixed the code itself (formatting, --fix lint).
    repaired_code: Optional[str] = None
    cases: list[CaseReport] = field(default_factory=list)
    #: Example cases whose output disagreed with the stated expectation —
    #: the input to oracle arbitration.
    mismatches: list[CaseReport] = field(default_factory=list)

    @property
    def cases_passed(self) -> int:
        return sum(1 for c in self.cases if c.ok)

    @property
    def our_fault(self) -> bool:
        return self.fault == "harness"

    def signature(self) -> str:
        """Identity of the failure, to notice when repair is going in circles."""
        failing = sorted(c.case_id for c in self.cases if not c.ok)
        head = (self.diagnostic or "").strip().splitlines()
        return f"{self.stage}|{','.join(failing)}|{head[-1][:120] if head else ''}"


@dataclass
class Attempt:
    """One pass through generate-and-verify, for the timeline and the report."""

    number: int
    stage: str
    ok: bool
    fault: Optional[str] = None
    diagnostic: str = ""
    chars: int = 0
    cases_passed: int = 0
    cases_total: int = 0
    model: str = ""
    mode: str = "generate"  # generate | repair | fresh | recheck | agent (5.6 session)


@dataclass
class Candidate:
    """A piece of generated code and everything learned about it."""

    code: str = ""
    model_used: str = ""
    attempts: list[Attempt] = field(default_factory=list)

    def record(self, number: int, verdict: "Verdict", mode: str) -> None:
        self.attempts.append(Attempt(
            number=number,
            stage="verified" if verdict.ok else verdict.stage,
            ok=verdict.ok,
            fault=verdict.fault,
            diagnostic=(verdict.diagnostic or "")[-2000:],
            chars=len(self.code),
            cases_passed=verdict.cases_passed,
            cases_total=len(verdict.cases),
            model=self.model_used,
            mode=mode,
        ))

    def history(self) -> str:
        return "; ".join(
            f"#{a.number} {a.mode} {a.stage} {'ok' if a.ok else 'failed'}"
            + (f" ({a.cases_passed}/{a.cases_total})" if a.cases_total else "")
            for a in self.attempts
        )


# Retained name: earlier modules imported ``CodeSpec``.
CodeSpec = SynthesisSpec


#: Bounds on what a rebuild request may carry into the generation prompt.
_FEEDBACK_LIMITS = {"previous_code": 12000, "runtime_error": 4000, "comment": 2000}


def _regressions(raw) -> list[dict]:
    """Distinct input objects, newest kept when there are more than 20."""
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item and item not in out:
            out.append(item)
    return out[-20:]


#: Upper bound on the process stage text (the backend sends at most 6000).
PROCESS_STAGE_CHARS = 8000
#: Upper bound on the workflow context (the backend sends at most 6000).
WORKFLOW_CONTEXT_CHARS = 8000

_INDUSTRY_KEYS = {"ref": 40, "title": 200, "category": 40, "force": 20, "body": 1200,
                  "jurisdiction": 24, "as_of": 20, "path": 200}


_REQUIREMENT_KEYS = {"id": 80, "type": 24, "text": 500, "quote": 500, "clarification": 500}


def _requirements(raw) -> list[dict]:
    """The user's requirements with only the known keys and bounded lengths; at most 30."""
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        clean = {k: str(item.get(k) or "").strip()[:n] for k, n in _REQUIREMENT_KEYS.items() if item.get(k)}
        if clean.get("text"):
            out.append(clean)
    return out[:30]


def _industry(raw) -> list[dict]:
    """Industry items with only the known keys and bounded lengths; at most 12."""
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        clean = {k: str(item.get(k) or "").strip()[:n] for k, n in _INDUSTRY_KEYS.items() if item.get(k)}
        if clean.get("title") and clean.get("body"):
            out.append(clean)
    return out[:12]


def _feedback(raw) -> dict:
    """The rebuild feedback, with only the known keys and bounded lengths."""
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for key, limit in _FEEDBACK_LIMITS.items():
        text = str(raw.get(key) or "").strip()
        if text:
            out[key] = text[:limit]
    if isinstance(raw.get("failing_input"), dict) and raw["failing_input"]:
        out["failing_input"] = raw["failing_input"]
    directives = [str(d).strip()[:500] for d in (raw.get("directives") or [])
                  if isinstance(d, (str, int, float)) and str(d).strip()]
    if directives:
        out["directives"] = directives[:12]
    return out if (out.get("runtime_error") or out.get("comment") or out.get("directives")) else {}
