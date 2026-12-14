"""
ProcessContext — the selected documents, shaped for each layer that reads them.

Every element a layer can use gets a stable reference id (``stage:affordability``,
``control:kyc``, ``risk:unexplained_decline``). Layers are asked to name the
references they actually used, and only references in this index are recorded,
so the "where was process knowledge used" display reports what a layer did, not
what it was shown.

Each view is a compact rendering for one decision and is capped in size
(PROCESS_VIEW_CHARS): a topology decision needs stage order and decision
outcomes, not the glossary, and every character here is paid for on every call
that reads it. Over the cap, a view sheds detail before content (see render).

Controls and KPIs may be split into business and technical lists (template
v3); build() flattens them with app.process.levels, so every business control
is mandatory and every technical one advisory.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from app.process import levels

#: Upper bound on one rendered view when settings are unavailable. Roughly 2.5k tokens.
_VIEW_CHARS = 10000


def _view_chars() -> int:
    """The view budget, from the PROCESS_VIEW_CHARS setting."""
    try:
        from app.config import settings

        return max(2000, int(getattr(settings, "PROCESS_VIEW_CHARS", _VIEW_CHARS) or _VIEW_CHARS))
    except Exception:
        return _VIEW_CHARS

_SECTIONS = ("stages", "controls", "exceptions", "risks", "regulations", "actors",
             "kpis", "data_entities")
_PREFIX = {"stages": "stage", "controls": "control", "exceptions": "exception", "risks": "risk",
           "regulations": "regulation", "actors": "actor", "kpis": "kpi",
           "data_entities": "data"}


def _label(item: dict, section: str) -> str:
    for key in ("name", "label", "description", "condition", "id"):
        if item.get(key):
            return str(item[key])[:120]
    return section


def _item_id(item: dict, index: int) -> str:
    return str(item.get("id") or item.get("name") or index).strip().lower().replace(" ", "_")


def build(documents: list[dict], *, mode: str, message: str = "",
          candidates: Optional[list[dict]] = None, scope_label: str = "") -> dict:
    """Assemble the context from resolved documents (primary first)."""
    primary = documents[0]
    content = primary.get("content") or {}
    refs: dict[str, dict] = {}
    merged: dict[str, list] = {s: [] for s in _SECTIONS}

    for doc in documents:
        body = doc.get("content") or {}
        is_primary = doc is primary
        for section in _SECTIONS:
            # Controls and KPIs may be split into business / technical (v3).
            items = levels.leveled(body.get(section), section) if section in levels.SECTIONS \
                else body.get(section) or []
            for i, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                ref = f"{_PREFIX[section]}:{_item_id(item, i)}"
                if ref in refs:
                    # A subprocess restating a parent's stage id: the parent wins.
                    continue
                refs[ref] = {"type": _PREFIX[section], "label": _label(item, section),
                             "document_id": doc["id"], "document_version": doc.get("version"),
                             "concept_id": doc.get("concept_id")}
                merged[section].append({**item, "_ref": ref,
                                        **({} if is_primary else {"_from": doc.get("title")})})

    return {
        "enabled": True,
        "mode": mode,
        "message": message,
        "scope_label": scope_label,
        "documents": [
            {"id": d["id"], "title": d.get("title"), "version": d.get("version"),
             "concept_id": d.get("concept_id"), "source": d.get("source"),
             "path": d.get("path"), "label": d.get("label"), "stats": d.get("stats") or {},
             "role": "primary" if d is primary else "related"}
            for d in documents
        ],
        "candidates": candidates or [],
        "process": content.get("process") or {},
        "objective": content.get("objective") or "",
        "scope": content.get("scope") or {},
        "triggers": content.get("triggers") or [],
        "glossary": content.get("glossary") or {},
        **merged,
        **_v2_sections(primary, content, refs),
        "refs": refs,
    }


#: Template-v2 sections carried as-is from the primary document.
V2_SECTIONS = ("intervention", "execution_profile", "integrations", "governance", "agent_design",
               "knowledge", "data", "evidence", "recommendation")
_INTEGRATION_PREFIX = {"systems": "system", "connectors": "connector", "third_party_services": "service"}


def _v2_sections(primary: dict, content: dict, refs: dict) -> dict:
    """The v2 sections, and reference ids for each declared integration."""
    out = {key: content.get(key) or {} for key in V2_SECTIONS}
    integ = out["integrations"] if isinstance(out["integrations"], dict) else {}
    for section, prefix in _INTEGRATION_PREFIX.items():
        for i, item in enumerate(integ.get(section) or []):
            if not isinstance(item, dict):
                continue
            ref = f"{prefix}:{_item_id(item, i)}"
            refs.setdefault(ref, {"type": prefix, "label": item.get("name") or item.get("id") or ref,
                                  "document_id": primary["id"], "document_version": primary.get("version"),
                                  "concept_id": primary.get("concept_id")})
    return out


# ── Views ──────────────────────────────────────────────────────────────────


def _stage_line(s: dict, *, io: bool = True, decision: bool = True) -> str:
    parts = [f"- [{s['_ref']}] {s.get('name') or s.get('id')}"]
    if s.get("actor_type"):
        parts.append(f"({s['actor_type']}" + (f": {s['actor']}" if s.get("actor") else "") + ")")
    line = " ".join(parts)
    if s.get("purpose"):
        line += f" — {s['purpose']}"
    extra = []
    if io and s.get("inputs"):
        extra.append(f"inputs: {', '.join(map(str, s['inputs']))}")
    if io and s.get("outputs"):
        extra.append(f"outputs: {', '.join(map(str, s['outputs']))}")
    if s.get("depends_on"):
        extra.append(f"after: {', '.join(map(str, s['depends_on']))}")
    if s.get("controls"):
        extra.append(f"controls: {', '.join(map(str, s['controls']))}")
    if decision and isinstance(s.get("decision"), dict):
        outs = [
            str(o.get("label")) + (f"→{o['next_stage']}" if o.get("next_stage") else "")
            + (f" when {o['condition']}" if o.get("condition") else "")
            for o in s["decision"].get("outcomes") or [] if isinstance(o, dict)
        ]
        if outs:
            extra.append("decision: " + "; ".join(outs))
    if s.get("_from"):
        extra.append(f"from subprocess '{s['_from']}'")
    return line + (f"\n    {' | '.join(extra)}" if extra else "")


def _simple(items: list[dict], *fields: str) -> list[str]:
    lines = []
    for item in items:
        bits = [str(item.get(f)) for f in fields if item.get(f) not in (None, "", [])]
        flag = ""
        if item.get("level") == levels.TECHNICAL:
            flag = " (technical, advisory)"
        elif item.get("mandatory") is True:
            flag = " (business, MANDATORY)" if item.get("level") == levels.BUSINESS else " (MANDATORY)"
        if item.get("severity"):
            flag = f" ({item['severity']})"
        applies = item.get("applies_to")
        tail = f" — applies to: {', '.join(map(str, applies))}" if applies else ""
        lines.append(f"- [{item['_ref']}]{flag} " + " — ".join(bits) + tail)
    return lines


def _section(title: str, lines: list[str]) -> str:
    return f"{title}:\n" + "\n".join(lines) if lines else ""


def _focus_stages(ctx: dict, focus: Optional[str]) -> list[dict]:
    if not focus:
        return []
    want = focus.split(":", 1)[-1]
    return [s for s in ctx["stages"] if s["_ref"] == f"stage:{want}" or s.get("id") == want]


def _related_to(items: list[dict], stage_ids: set[str], stage_controls: set[str]) -> list[dict]:
    return [
        i for i in items
        if set(map(str, i.get("applies_to") or [])) & stage_ids
        or str(i.get("id")) in stage_controls
    ]


def _fit(parts: list[str], budget: int) -> list[str]:
    """Cut the longest section's last lines until the parts fit ``budget``.

    Short sections, such as the mandatory controls, stay whole, and every
    section keeps its heading. Cutting the end of the joined text instead would
    lose whatever came last, usually the controls.
    """
    parts = [p.split("\n") for p in parts]
    cut = [0] * len(parts)

    def size() -> int:
        return sum(len("\n".join(lines)) for lines in parts) + 2 * (len(parts) - 1) + 40 * sum(map(bool, cut))

    while size() > budget:
        i = max(range(len(parts)), key=lambda k: len("\n".join(parts[k])))
        if len(parts[i]) <= 2:
            break
        parts[i].pop()
        cut[i] += 1
    return ["\n".join(lines) + (f"\n… ({n} more lines cut to fit)" if n else "")
            for lines, n in zip(parts, cut)]


def render(ctx: dict, view: str, *, focus: Optional[str] = None) -> str:
    """The text block for one layer. Empty string when there is nothing useful.

    Over budget, stage lines first drop their inputs and outputs (not in the
    data-flow view, where they are the point), then the longest section is cut.
    """
    head = ctx.get("process") or {}
    name = head.get("name") or (ctx["documents"][0].get("title") if ctx.get("documents") else "")
    budget = _view_chars()
    parts = _view_parts(ctx, view, focus, compact=False)
    if len("\n\n".join(parts)) > budget and view != "data_flow":
        parts = _view_parts(ctx, view, focus, compact=True)
    if len("\n\n".join(parts)) > budget:
        parts = _fit(parts, budget)
    body = "\n\n".join(parts)
    if not body:
        return ""
    source = ctx["documents"][0] if ctx.get("documents") else {}
    origin = {"uploaded": "uploaded with this request", "inventory": "matched from the process inventory",
              "workflow": "the process this workflow was built for"}.get(ctx.get("mode"), "")
    return (
        f"── PROCESS KNOWLEDGE: \"{name}\" v{source.get('version') or 1}"
        + (f" ({origin})" if origin else "") + " ──\n"
        "A reference process for this request. Follow it where it fits; the user's request "
        "wins on any conflict. Ids in [brackets] are reference ids.\n\n" + body
    )


def _view_parts(ctx: dict, view: str, focus: Optional[str], *, compact: bool) -> list[str]:
    """The sections of one view, in order. ``compact`` leaves stage inputs and outputs out."""
    stages, controls = ctx["stages"], ctx["controls"]
    io = not compact
    parts: list[str] = []

    def add(text: str) -> None:
        if text:
            parts.append(text)

    if view in ("decomposition", "agent_instructions", "agent_identity", "revision"):
        add(f"Objective: {ctx['objective']}" if ctx.get("objective") else "")
        scope = ctx.get("scope") or {}
        if scope.get("in_scope") or scope.get("out_of_scope"):
            add("Scope: in — " + ", ".join(map(str, scope.get("in_scope") or []))
                + ("; out — " + ", ".join(map(str, scope["out_of_scope"]))
                   if scope.get("out_of_scope") else ""))
        if ctx.get("triggers"):
            add("Triggers: " + "; ".join(map(str, ctx["triggers"])))

    if view in ("decomposition", "topology", "revision"):
        add(_section("Stages, in order", [_stage_line(s, io=io) for s in stages]))
        add(_section("Mandatory controls", _simple(
            [c for c in controls if c.get("mandatory") is True], "description")))
        if view != "decomposition":
            add(_section("Exceptions", _simple(ctx["exceptions"], "condition", "handling")))
    elif view == "execution_mode":
        add(_section("Who performs each stage", [
            f"- [{s['_ref']}] {s.get('name')}: {s.get('actor_type') or 'unspecified'}"
            + (f" ({s['actor']})" if s.get("actor") else "") for s in stages]))
        add(_section("Actors", _simple(ctx["actors"], "name", "type")))
    elif view == "data_flow":
        add(_section("Stage inputs and outputs (use these names where they fit)",
                     [_stage_line(s, decision=False) for s in stages]))
        add(_section("Data entities", [
            f"- [{d['_ref']}] {d.get('name')}"
            + (f" ({d['classification']})" if d.get("classification") else "")
            + (f": {', '.join(map(str, d['fields']))}" if d.get("fields") else "")
            for d in ctx["data_entities"]]))
    elif view in ("guardrail", "agent_guardrail"):
        add(_section("Risks", _simple(ctx["risks"], "description", "mitigation")))
        add(_section("Controls", _simple(controls, "description")))
        add(_section("Regulations", _simple(ctx["regulations"], "name", "requirement")))
        add(_section("Data sensitivity", [
            f"- [{d['_ref']}] {d.get('name')}: {d.get('classification')}"
            for d in ctx["data_entities"] if d.get("classification")]))
    elif view in ("rules", "agent_rules"):
        add(_section("Controls", _simple(controls, "description", "regulation")))
        add(_section("Regulations", _simple(ctx["regulations"], "name", "requirement")))
    elif view in ("agent_tools", "agent_connectors", "agent_libraries"):
        add(_section("Stages and what they read and produce",
                     [_stage_line(s, decision=False) for s in stages]))
        add(_section("Systems and actors involved",
                     _simple([a for a in ctx["actors"] if a.get("type") in ("system", "external")],
                             "name", "type")))
        add(_section("Data entities", [f"- [{d['_ref']}] {d.get('name')}"
                                       for d in ctx["data_entities"]]))
    elif view == "agent_identity":
        add(_section("Stages", [f"- [{s['_ref']}] {s.get('name')}" for s in stages]))
    elif view == "design":
        focused = _focus_stages(ctx, focus)
        if focused:
            ids = {str(s.get("id")) for s in focused}
            stage_controls = {str(c) for s in focused for c in s.get("controls") or []}
            add(_section("The process stage this agent performs",
                         [_stage_line(s) for s in focused]))
            add(_section("Controls it must satisfy",
                         _simple(_related_to(controls, ids, stage_controls), "description")))
            add(_section("Exceptions it must handle",
                         _simple(_related_to(ctx["exceptions"], ids, set()), "condition", "handling")))
        else:
            add(_section("Process stages (find the one this agent performs)",
                         [_stage_line(s, io=io, decision=False) for s in stages]))
            add(_section("Mandatory controls",
                         _simple([c for c in controls if c.get("mandatory") is True], "description")))
        add(_section("Risks", _simple(ctx["risks"], "description", "mitigation")))
        add(_section("Regulations", _simple(ctx["regulations"], "name", "requirement")))
    elif view == "agent_instructions":
        add(_section("Stages", [_stage_line(s, io=io, decision=io) for s in stages]))
        add(_section("Controls", _simple(controls, "description")))
        add(_section("Exceptions", _simple(ctx["exceptions"], "condition", "handling")))
        add(_section("Risks", _simple(ctx["risks"], "description", "mitigation")))
        add(_section("KPIs", [f"- [{k['_ref']}]" + (f" ({k['level']})" if k.get("level") else "")
                              + f" {k.get('name')}"
                              + (f": {k['target']}" if k.get("target") else "")
                              for k in ctx["kpis"]]))
        if ctx.get("glossary"):
            add("Glossary: " + "; ".join(f"{k} = {v}" for k, v in list(ctx["glossary"].items())[:20]))

    for text in _v2_view(ctx, view, stages):
        add(text)
    return [p for p in parts if p]


def _kv(title: str, data: Any, keys: tuple[str, ...]) -> str:
    if not isinstance(data, dict):
        return ""
    lines = []
    for key in keys:
        value = data.get(key)
        if value in (None, "", [], {}):
            continue
        if isinstance(value, dict):
            value = ", ".join(f"{k}={v}" for k, v in value.items() if v not in (None, "", [], {}))
        elif isinstance(value, list):
            value = ", ".join(map(str, value))
        lines.append(f"- {key.replace('_', ' ')}: {value}")
    return _section(title, lines)


def _integration_lines(ctx: dict) -> list[str]:
    integ = ctx.get("integrations") if isinstance(ctx.get("integrations"), dict) else {}
    lines = []
    for section, prefix in _INTEGRATION_PREFIX.items():
        for i, item in enumerate(integ.get(section) or []):
            if not isinstance(item, dict):
                continue
            ref = f"{prefix}:{_item_id(item, i)}"
            bits = [str(item.get("name") or item.get("id"))]
            for key in ("access", "kind", "status", "service_type", "target"):
                if item.get(key):
                    bits.append(f"{key}={item[key]}")
            ops = [o.get("name") + (f" ({o['side_effect']})" if o.get("side_effect") else "")
                   for o in item.get("operations") or [] if isinstance(o, dict) and o.get("name")]
            if ops:
                bits.append("ops: " + ", ".join(ops))
            if item.get("data_shared"):
                bits.append("shares: " + ", ".join(map(str, item["data_shared"])))
            lines.append(f"- [{ref}] " + "; ".join(bits))
    return lines


def _v2_view(ctx: dict, view: str, stages: list[dict]) -> list[str]:
    """Template-v2 facts for a view. Empty for a v1 document, so v1 views are unchanged."""
    gov = ctx.get("governance") or {}
    profile = ctx.get("execution_profile") or {}
    out: list[str] = []
    profile_keys = ("workflow_determinism", "interaction_mode", "trigger", "task_horizon",
                    "input_variability", "memory_need", "volume", "latency")
    gov_keys = ("action_authority", "reversibility", "human_oversight", "risk")
    if view in ("agent_archetype", "execution_mode"):
        out.append(_kv("Intervention", ctx.get("intervention"), ("category", "implementation_type", "mode")))
        out.append(_kv("How the work runs", profile, profile_keys))
        if view == "agent_archetype":
            out.append(_kv("Governance", gov, gov_keys + ("validation",)))
            out.append(_kv("Declared agent design", ctx.get("agent_design"),
                           ("primary_type", "patterns", "sub_agents", "model_preference")))
        if any(s.get("execution") for s in stages):
            out.append(_section("How each stage runs", [
                f"- [{s['_ref']}] {s.get('name')}: {s.get('execution')}"
                + (" (oversight point)" if s.get("is_oversight_point") else "")
                for s in stages if s.get("execution")]))
    if view in ("agent_archetype", "execution_mode", "agent_tools", "agent_connectors", "design"):
        out.append(_section("Integrations (systems, connectors, third-party services)",
                            _integration_lines(ctx)))
    if view == "agent_libraries":
        sources = (ctx.get("knowledge") or {}).get("sources") or []
        out.append(_section("Knowledge sources", [
            f"- {k.get('name')} ({k.get('type', 'source')}, use: {k.get('use', 'grounding')})"
            for k in sources if isinstance(k, dict)]))
    if view in ("guardrail", "agent_guardrail", "rules", "agent_rules"):
        out.append(_kv("Governance", gov, gov_keys + ("segregation_of_duties",)))
    if view in ("design", "agent_instructions"):
        out.append(_kv("Declared agent design", ctx.get("agent_design"), ("primary_type", "patterns")))
        out.append(_kv("Validation and oversight", gov, ("validation", "human_oversight", "action_authority")))
    if view in ("topology", "oversight"):
        out.append(_kv("Human oversight", gov.get("human_oversight"),
                       ("model", "applies_to", "threshold", "sample_rate", "reviewer_role", "approval_sla")))
        points = [s for s in stages if s.get("is_oversight_point") or s.get("actor_type") == "human"]
        out.append(_section("Where people take part", [f"- [{s['_ref']}] {s.get('name')}" for s in points]))
    return [o for o in out if o]


# ── The stage, for code ────────────────────────────────────────────────────
#
# An activity's code and a database step's SQL are written for one stage of
# the process. The writer needs that stage's rules, not the whole process:
# its decision and the condition of each outcome, the controls and the
# regulations behind them, the exceptions and how each is handled, the risks
# and the data it reads and writes, field by field. Reference ids stay in, so
# the writer can say which of them the code applies.

#: Upper bound on the stage text for code. Roughly 1.5k tokens.
CODE_STAGE_CHARS = 6000


def _names(values) -> set[str]:
    return {str(v).strip().lower() for v in values or [] if str(v).strip()}


def _stage_data(ctx: dict, stage: dict) -> list[dict]:
    """The data entities the stage reads or produces."""
    names = _names(stage.get("inputs")) | _names(stage.get("outputs"))
    sid = str(stage.get("id") or "").lower()
    out = []
    for d in ctx.get("data_entities") or []:
        produced = _names(d.get("produced_by") if isinstance(d.get("produced_by"), list)
                          else str(d.get("produced_by") or "").split(","))
        if str(d.get("name") or "").strip().lower() in names or sid in produced:
            out.append(d)
    return out


def stage_for_code(ctx: dict, focus: Optional[str], *, limit: int = CODE_STAGE_CHARS) -> str:
    """The rules of one stage, as plain text for an activity's code or a SQL step.

    "" when ``focus`` names no stage of the process: a step that performs no
    stage gets nothing, and its prompt is unchanged.
    """
    stages = _focus_stages(ctx or {}, focus)
    if not stages:
        return ""
    stage = stages[0]
    sid = str(stage.get("id") or "")
    ids = {sid, sid.lower()}
    stage_controls = {str(c) for c in stage.get("controls") or []}
    controls = _related_to(ctx.get("controls") or [], ids, stage_controls)
    reg_names = {str(c.get("regulation")).strip().lower() for c in controls if c.get("regulation")}
    regulations = [r for r in ctx.get("regulations") or []
                   if str(r.get("id") or "").lower() in reg_names
                   or str(r.get("name") or "").strip().lower() in reg_names]

    lines = [f"[{stage['_ref']}] {stage.get('name') or sid}"
             + (f" — {stage['purpose']}" if stage.get("purpose") else "")]
    if stage.get("inputs"):
        lines.append(f"Reads: {', '.join(map(str, stage['inputs']))}")
    if stage.get("outputs"):
        lines.append(f"Produces: {', '.join(map(str, stage['outputs']))}")
    decision = stage.get("decision") if isinstance(stage.get("decision"), dict) else {}
    outcomes = [o for o in decision.get("outcomes") or [] if isinstance(o, dict) and o.get("label")]
    if outcomes:
        lines.append("Decision" + (f": {decision['question']}" if decision.get("question") else "")
                     + "\n" + "\n".join(
                         f"  - {o['label']}" + (f" when {o['condition']}" if o.get("condition") else "")
                         + (f" (then stage {o['next_stage']})" if o.get("next_stage") else "")
                         for o in outcomes))
    for key, label in (("notes", "Notes"), ("sla", "Time limit"), ("execution", "Runs as")):
        if stage.get(key):
            lines.append(f"{label}: {stage[key]}")
    parts = ["\n".join(lines)]
    parts.append(_section("Controls the code must enforce", _simple(controls, "description", "regulation")))
    parts.append(_section("Regulations behind them", _simple(regulations, "name", "requirement")))
    parts.append(_section("Exceptions and how each is handled",
                          _simple(_related_to(ctx.get("exceptions") or [], ids, set()),
                                  "condition", "handling", "escalate_to")))
    parts.append(_section("Risks", _simple(_related_to(ctx.get("risks") or [], ids, set()),
                                           "description", "mitigation")))
    parts.append(_section("Data it reads and produces (fields with types, units or allowed values)", [
        f"- [{d['_ref']}] {d.get('name')}"
        + (f" ({d['classification']})" if d.get("classification") else "")
        + (f": {', '.join(map(str, d['fields']))}" if d.get("fields") else "")
        for d in _stage_data(ctx, stage)]))
    glossary = ctx.get("glossary") if isinstance(ctx.get("glossary"), dict) else {}
    if glossary:
        parts.append("Glossary: " + "; ".join(f"{k} = {v}" for k, v in list(glossary.items())[:20]))
    parts = [p for p in parts if p]
    if len("\n\n".join(parts)) > limit:
        parts = _fit(parts, limit)
    head = ctx.get("process") or {}
    name = head.get("name") or (ctx["documents"][0].get("title") if ctx.get("documents") else "")
    return (f"Process: {name}\n" if name else "") + "\n\n".join(parts)


def refs_in(text: str) -> list[str]:
    """The reference ids a rendered text names, in order, once each."""
    import re

    out: list[str] = []
    for ref in re.findall(r"\[([a-z_]+:[^\]\s]+)\]", text or ""):
        if ref not in out:
            out.append(ref)
    return out


# ── Text for ranking build guidance ────────────────────────────────────────
#
# Guidance is ranked against what the build is about. The goal is one line;
# the process says far more — its stages, controls, risks, regulations and
# data — so these give retrieval that text, for the whole process and for
# each stage. Plain words only: no reference ids, no layout.


def _words(item: dict, *keys: str) -> str:
    parts = []
    for key in keys:
        value = item.get(key)
        if isinstance(value, (list, tuple)):
            parts.extend(str(v) for v in value if v not in (None, ""))
        elif value not in (None, "", {}):
            parts.append(str(value))
    return " ".join(parts)


def query_text(ctx: dict, *, limit: int = 4000) -> str:
    """The process in words, for ranking guidance against it."""
    if not ctx:
        return ""
    head = ctx.get("process") or {}
    parts = [str(head.get("name") or ""), str(ctx.get("objective") or "")]
    parts += [_words(s, "name", "purpose", "inputs", "outputs") for s in ctx.get("stages") or []]
    parts += [_words(c, "description", "regulation") for c in ctx.get("controls") or []]
    parts += [_words(r, "description", "mitigation") for r in ctx.get("risks") or []]
    parts += [_words(r, "name", "requirement") for r in ctx.get("regulations") or []]
    parts += [_words(d, "name", "classification", "fields") for d in ctx.get("data_entities") or []]
    parts += [_words(e, "condition", "handling") for e in ctx.get("exceptions") or []]
    return " ".join(p for p in parts if p.strip())[:limit]


def stage_texts(ctx: dict, *, limit: int = 1500) -> dict[str, str]:
    """``{stage ref: text}`` — each stage with the controls, risks and data that concern it."""
    out: dict[str, str] = {}
    if not ctx:
        return out
    for stage in ctx.get("stages") or []:
        sid = str(stage.get("id") or "")
        own_controls = {str(c) for c in stage.get("controls") or []}
        controls = _related_to(ctx.get("controls") or [], {sid}, own_controls)
        risks = _related_to(ctx.get("risks") or [], {sid}, set())
        io = {str(v).lower() for v in (stage.get("inputs") or []) + (stage.get("outputs") or [])}
        data = [d for d in ctx.get("data_entities") or []
                if str(d.get("name") or "").lower() in io or sid in map(str, d.get("applies_to") or [])]
        parts = [_words(stage, "name", "purpose", "inputs", "outputs", "actor", "actor_type")]
        parts += [_words(c, "description", "regulation") for c in controls]
        parts += [_words(r, "description", "mitigation") for r in risks]
        parts += [_words(d, "name", "classification", "fields") for d in data]
        out[stage["_ref"]] = " ".join(p for p in parts if p.strip())[:limit]
    return out


#: What a process document says about the work, mapped to the requirement
#: facts guidance conditions use (``requirements.complexity`` / ``.task_type``).
_HORIZON_COMPLEXITY = {"single_step": "simple", "few_steps": "moderate", "many_steps": "complex",
                       "long_running": "complex", "multi_day": "complex"}
_MODE_TASK = {"user_dialogue": "conversation"}


def derived_requirements(content: Optional[dict]) -> dict:
    """Requirement facts a process document settles; only the ones it does."""
    profile = (content or {}).get("execution_profile") or {}
    if not isinstance(profile, dict):
        return {}
    out = {}
    complexity = _HORIZON_COMPLEXITY.get(str(profile.get("task_horizon") or "").lower())
    if complexity:
        out["complexity"] = complexity
    task = _MODE_TASK.get(str(profile.get("interaction_mode") or "").lower())
    if task:
        out["task_type"] = task
    return out


def refs_instruction(extra: str = "") -> str:
    return (
        "\n\nPROCESS REFERENCES: also include in your JSON output a top-level \"process_refs\" "
        "array — [{\"ref\": \"<a reference id from the PROCESS KNOWLEDGE block, e.g. "
        "stage:intake>\", \"how\": \"<one sentence: what you did because of it>\"}]. List only "
        "elements that actually changed your decision; use [] if none did." + extra
    )


def summary_line(ctx: dict) -> str:
    docs = ctx.get("documents") or []
    if not docs:
        return ""
    primary = docs[0]
    extra = f" + {len(docs) - 1} related" if len(docs) > 1 else ""
    how = {"uploaded": "Using uploaded", "inventory": "Matched from inventory",
           "workflow": "Using the workflow's"}.get(ctx.get("mode"), "Using")
    s = primary.get("stats") or {}
    counts = ", ".join(f"{s[k]} {k}" for k in ("stages", "controls", "risks") if s.get(k))
    return (f"{how}: {primary.get('title')} v{primary.get('version') or 1}{extra}"
            + (f" — {counts}" if counts else "") + ".")


def to_event(ctx: Optional[dict], *, enabled: bool, message: str = "", mode: str = "none",
             candidates: Optional[list[dict]] = None, scope_label: str = "") -> str:
    """The ``process_knowledge`` SSE payload."""
    if ctx:
        payload: dict[str, Any] = {
            "enabled": True, "mode": ctx["mode"], "message": ctx.get("message") or summary_line(ctx),
            "documents": ctx["documents"], "candidates": ctx.get("candidates") or [],
            "scope_label": ctx.get("scope_label") or scope_label,
            "elements": {k: len(ctx.get(k) or []) for k in _SECTIONS},
            "process": ctx.get("process") or {}, "objective": ctx.get("objective") or "",
        }
    else:
        payload = {"enabled": enabled, "mode": mode, "message": message, "documents": [],
                   "candidates": candidates or [], "scope_label": scope_label, "elements": {}}
    return json.dumps(payload, default=str)
