"""
The requirements list — the user's request read once, as numbered facts.

A long request pasted into every planning prompt was read again by each of
about fifteen model calls, each finding (or missing) the few rules that
mattered to it; and the model that writes an activity's code saw only what
the specification author chose to copy. Here the request is turned once into
atomic items, each quoted word for word from the request:

    {"id": "req:dti_limit", "type": "threshold",
     "text": "Decline when debt-to-income is above 43%.",
     "quote": "applications with a DTI over 43% must be declined",
     "source": "request"}

* Every quote is checked against the request by code; an item whose quote is
  not in the request is dropped — it was invented, not read.
* Each planning layer reads the part of the list it needs (:func:`block`),
  and names the ids it applied (``requirement_refs``, :func:`record_refs`).
* Decomposition gives every capability the ids it carries out; the code for
  that capability is given those items verbatim (:func:`items_for`).
* :func:`coverage` says which requirements no step carries out.

Inactive (setting off, or extraction found nothing): every helper returns its
neutral value and every prompt is exactly what it was before.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

TYPES = ("rule", "formula", "threshold", "field", "output", "exception", "data_source",
         "integration", "constraint", "out_of_scope")

#: Which requirement types each planning view reads. ``all``: every type.
VIEWS: dict[str, Optional[tuple[str, ...]]] = {
    "all": None,
    "decomposition": None,
    "execution_mode": None,
    "data": ("field", "output", "data_source", "formula", "integration"),
    "structure": ("rule", "threshold", "exception", "constraint", "output", "integration"),
    "dataflow": ("field", "output", "rule", "formula", "exception"),
    "inputs": ("field", "data_source"),
    "governance": ("constraint", "rule", "exception"),
    "agent": ("rule", "threshold", "formula", "exception", "constraint", "output", "field"),
    "scenarios": ("rule", "threshold", "formula", "exception", "output"),
}

#: Types an activity's specification must name it applied, when assigned to it.
CODE_TYPES = ("rule", "formula", "threshold")

USAGE_KEY = "_requirement_usage"
#: How each source of requirements is named in the extraction prompt.
SOURCE_LABELS = {"request": "request",
                 "plan_review": "change the user asked for after reviewing the plan"}
ITEM_TEXT_CHARS = 400
QUOTE_CHARS = 400


# ── State ───────────────────────────────────────────────────────────────────


def enabled() -> bool:
    from app.config import settings

    return bool(getattr(settings, "REQUIREMENT_LEDGER", True))


def items(spec: Any) -> list[dict]:
    """The run's requirements, or [] when there are none."""
    return list(getattr(spec, "ledger", None) or []) if spec is not None else []


def active(ctx: Any) -> bool:
    return enabled() and bool(items(getattr(ctx, "workflow_spec", None)))


def by_id(spec: Any) -> dict[str, dict]:
    return {i["id"]: i for i in items(spec)}


def in_scope(spec: Any) -> list[dict]:
    """Requirements the workflow must carry out (not marked out of scope)."""
    return [i for i in items(spec)
            if i.get("type") != "out_of_scope" and i.get("status") != "out_of_scope"
            and not i.get("superseded_by")]


# ── Extraction ──────────────────────────────────────────────────────────────


def _norm(text: str) -> str:
    """Lower case, one space, plain quotes and dashes — for matching quotes."""
    text = (text or "").lower()
    text = (text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"')
            .replace("\u201d", '"').replace("\u2013", "-").replace("\u2014", "-"))
    return re.sub(r"\s+", " ", text).strip()


def quote_found(quote: str, source: str) -> bool:
    """Whether ``quote`` appears in ``source`` (whitespace, case and quote marks aside).

    A quote shortened with an ellipsis matches when each of its parts does.
    """
    q = _norm(quote)
    if len(q) < 4:
        return False
    s = _norm(source)
    parts = [p.strip(" .") for p in re.split(r"\.\.\.|…", q) if p.strip(" .")]
    return bool(parts) and all(p in s for p in parts)


def split_chunks(text: str, size: int) -> list[str]:
    """``text`` in parts of about ``size`` characters, cut at paragraph (else line) ends."""
    text = text or ""
    if len(text) <= size:
        return [text] if text.strip() else []
    chunks: list[str] = []
    current = ""
    for block in re.split(r"(\n\s*\n)", text):
        if len(current) + len(block) <= size or not current:
            current += block
            continue
        chunks.append(current)
        current = block
    if current.strip():
        chunks.append(current)
    # A single paragraph longer than the size: cut it at line ends.
    out: list[str] = []
    for chunk in chunks:
        while len(chunk) > size * 1.5:
            cut = chunk.rfind("\n", 0, size)
            cut = cut if cut > size // 2 else size
            out.append(chunk[:cut])
            chunk = chunk[cut:]
        out.append(chunk)
    return [c for c in out if c.strip()]


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return cleaned[:48] or "item"


def clean_items(raw: Any, source_text: str, *, source: str = "request",
                taken: Optional[set[str]] = None) -> tuple[list[dict], list[str]]:
    """Valid items from a model's answer, and why the rest were dropped."""
    taken = set() if taken is None else taken
    kept: list[dict] = []
    dropped: list[str] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()[:ITEM_TEXT_CHARS]
        quote = str(entry.get("quote") or "").strip()[:QUOTE_CHARS]
        kind = str(entry.get("type") or "").strip().lower()
        if not text:
            continue
        if kind not in TYPES:
            kind = "rule"
        if not quote_found(quote, source_text):
            dropped.append(f"'{text[:80]}' — its quote is not in the request")
            continue
        base = "req:" + _slug(entry.get("id") or entry.get("name") or text)
        ident, n = base, 2
        while ident in taken:
            ident, n = f"{base}_{n}", n + 1
        taken.add(ident)
        item = {"id": ident, "type": kind, "text": text, "quote": quote, "source": source}
        if kind == "out_of_scope" and entry.get("reason"):
            item["reason"] = str(entry["reason"])[:300]
        kept.append(item)
    return kept, dropped


def dedupe(found: list[dict]) -> list[dict]:
    """One item per requirement: the same quote (or one quote inside another) once."""
    out: list[dict] = []
    for item in found:
        q, t = _norm(item["quote"]), _norm(item["text"])
        twin = next((o for o in out if o["type"] == item["type"]
                     and (t == _norm(o["text"]) or q in _norm(o["quote"]) or _norm(o["quote"]) in q)), None)
        if twin is None:
            out.append(item)
        elif len(item["quote"]) > len(twin["quote"]):
            twin.update({k: item[k] for k in ("text", "quote")})
    return out


async def _extract_chunk(client: Any, chunk: str, *, index: int, total: int,
                         source: str) -> dict:
    from app.config import settings
    from app.core.decision import LONG_TIMEOUT_MS, decide, parse_json
    from app.requirements.prompts import LEDGER_SYSTEM_PROMPT, LEDGER_USER_PROMPT

    raw = await decide(
        client, model=settings.MISTRAL_ORCHESTRATOR_MODEL, system=LEDGER_SYSTEM_PROMPT,
        user=LEDGER_USER_PROMPT.format(part=index + 1, parts=total,
                                       source=SOURCE_LABELS.get(source, source), text=chunk),
        phase="requirement extraction", timeout_ms=LONG_TIMEOUT_MS, temperature=0.0)
    data = parse_json(raw, None)
    return data if isinstance(data, dict) else {}


async def extract(client: Any, text: str, *, source: str = "request",
                  taken: Optional[set[str]] = None) -> dict:
    """Read ``text`` into requirements: ``{"items", "summary", "dropped"}``.

    Parts of a long text are read at the same time. Raises only when every
    part failed; a part that fails is reported in ``dropped``.
    """
    from app.config import settings

    size = max(2000, int(getattr(settings, "LEDGER_CHUNK_CHARS", 8000) or 8000))
    chunks = split_chunks(text, size)
    if not chunks:
        return {"items": [], "summary": "", "dropped": []}
    answers = await asyncio.gather(*[
        _extract_chunk(client, c, index=i, total=len(chunks), source=source)
        for i, c in enumerate(chunks)], return_exceptions=True)
    if all(isinstance(a, BaseException) for a in answers):
        raise answers[0]
    taken = set() if taken is None else taken
    found: list[dict] = []
    dropped: list[str] = []
    summary = ""
    for i, (chunk, answer) in enumerate(zip(chunks, answers)):
        if isinstance(answer, BaseException):
            dropped.append(f"part {i + 1} of {len(chunks)} could not be read: {answer}")
            continue
        kept, lost = clean_items(answer.get("requirements"), chunk, source=source, taken=taken)
        found.extend(kept)
        dropped.extend(lost)
        if not summary:
            summary = str(answer.get("goal_summary") or "").strip()
    return {"items": dedupe(found), "summary": summary[:1000], "dropped": dropped}


# ── What prompts see ────────────────────────────────────────────────────────


def goal_text(spec: Any, *, capability_id: Optional[str] = None) -> str:
    """The goal as planning prompts should state it.

    A long request is replaced by its summary — its requirements list, given to
    each prompt as a block, carries every detail. A short one is kept whole.
    Without a requirements list: the request as it was.

    ``capability_id``: the prompt is about one step and is given that step's
    requirements only (``block(..., capability_id=)``), so the text says so.
    """
    goal = str(getattr(spec, "goal", "") or "")
    summary = str(getattr(spec, "goal_summary", "") or "")
    if not (enabled() and items(spec) and summary):
        return goal
    from app.config import settings

    if len(goal) < int(getattr(settings, "LEDGER_SUMMARY_FROM_CHARS", 2500) or 2500):
        return goal
    if capability_id is not None:
        return (summary + f"\n(Summary of a {len(goal):,}-character request."
                + (" The requirements this step carries out are listed under REQUIREMENTS below; "
                   "they are authoritative." if view_items(spec, "all", capability_id=capability_id) else "")
                + ")")
    return (summary + f"\n(Summary of a {len(goal):,}-character request. Its requirements are "
            "listed in full under REQUIREMENTS below; they are authoritative.)")


def render(entries: Iterable[dict], *, quotes: bool = False) -> str:
    lines = []
    for item in entries:
        line = f"- [{item['id']}] ({item['type']}) {item['text']}"
        if quotes and item.get("quote") and _norm(item["quote"]) != _norm(item["text"]):
            line += f'\n    quoted: "{item["quote"]}"'
        if item.get("clarification"):
            line += f"\n    made exact before the build: {item['clarification']}"
        lines.append(line)
    return "\n".join(lines)


def view_items(spec: Any, view: str, *, capability_id: Optional[str] = None) -> list[dict]:
    """The requirements a view reads — for one capability, the ones it carries out."""
    wanted = VIEWS.get(view, None) if view in VIEWS else None
    pool = in_scope(spec)
    if capability_id is not None:
        refs = set(_capability_refs(spec, capability_id))
        pool = [i for i in pool if i["id"] in refs or i["type"] == "constraint"]
    if wanted is not None:
        pool = [i for i in pool if i["type"] in wanted]
    return pool


def block(ctx: Any, view: str, *, capability_id: Optional[str] = None,
          extra_instruction: str = "", quotes: bool = False, ask_refs: bool = True) -> str:
    """The prompt text for ``view``; "" when the run has no requirements list.

    ``quotes``: also show the user's own words where they differ from the item's text.
    ``ask_refs=False``: for an answer whose shape has no ``requirement_refs``."""
    if not active(ctx):
        return ""
    entries = view_items(ctx.workflow_spec, view, capability_id=capability_id)
    if not entries:
        return ""
    return ("\n\n## REQUIREMENTS (from the user's request — authoritative)\n"
            "Each line is one requirement, quoted from what the user wrote. Your answer must "
            "respect every one that concerns your decision.\n"
            + render(entries, quotes=quotes)
            + ("\n\nAlso return \"requirement_refs\": the [req:…] ids your answer applies "
               "(without brackets; empty if none)." if ask_refs else "") + (extra_instruction or ""))


def items_for(spec: Any, capability_id: str) -> list[dict]:
    """The requirements one capability carries out, plus every constraint — for its code."""
    keep = ("id", "type", "text", "quote", "clarification")
    return [{k: i[k] for k in keep if k in i}
            for i in view_items(spec, "all", capability_id=capability_id)]


def clarify(spec: Any, answered: Iterable[Any]) -> list[str]:
    """Keep how an unclear requirement was settled with that requirement, so every
    step, code writer and test author reads it. ``answered``: prerequisite items
    (``requirement``, ``label``, ``value``) — the user's answer, or the literal
    reading taken when nobody answered. Returns the ids clarified."""
    known = by_id(spec)
    said: dict[str, list[str]] = {}
    for item in answered:
        ref, value = getattr(item, "requirement", ""), str(getattr(item, "value", None) or "").strip()
        if ref in known and value and getattr(item, "status", "") == "answered":
            said.setdefault(ref, []).append(f"{getattr(item, 'label', '')}: {value}".strip(": "))
    for ref, lines in said.items():
        known[ref]["clarification"] = "; ".join(lines)[:500]
    return list(said)


def _capability_refs(spec: Any, capability_id: str) -> list[str]:
    for cap in getattr(spec, "capabilities", None) or []:
        if cap.id == capability_id:
            return list(getattr(cap, "requirement_refs", None) or [])
    return []


# ── What was used ───────────────────────────────────────────────────────────


def known_refs(spec: Any, answer: Any) -> list[str]:
    """The ``req:…`` ids in ``answer`` that name real requirements, in order, once."""
    known = by_id(spec)
    out: list[str] = []
    for r in answer if isinstance(answer, list) else []:
        ref = str(r.get("ref") if isinstance(r, dict) else r or "").strip().strip("[]")
        if ref and not ref.startswith("req:"):
            ref = "req:" + ref
        if ref in known and ref not in out:
            out.append(ref)
    return out


def record_refs(ctx: Any, layer: str, data: Any) -> list[str]:
    """Record the requirements a decision said it applied."""
    if not active(ctx) or not isinstance(data, dict):
        return []
    refs = known_refs(ctx.workflow_spec, data.get("requirement_refs"))
    if refs:
        usage = ctx.metadata.setdefault(USAGE_KEY, {})
        usage[layer] = list(dict.fromkeys((usage.get(layer) or []) + refs))
    return refs


def usage(ctx: Any) -> dict[str, list[str]]:
    return dict((getattr(ctx, "metadata", None) or {}).get(USAGE_KEY) or {})


# ── Coverage ────────────────────────────────────────────────────────────────


def coverage(spec: Any) -> dict:
    """Which requirements a step carries out.

    ``{"total", "covered", "out_of_scope", "by_requirement": {id: [capability ids]},
    "uncovered": [{"id", "type", "text"}]}``.
    """
    carried: dict[str, list[str]] = {i["id"]: [] for i in in_scope(spec)}
    for cap in getattr(spec, "capabilities", None) or []:
        for ref in getattr(cap, "requirement_refs", None) or []:
            if ref in carried and cap.id not in carried[ref]:
                carried[ref].append(cap.id)
    known = by_id(spec)
    uncovered = [{"id": r, "type": known[r]["type"], "text": known[r]["text"]}
                 for r, caps in carried.items() if not caps]
    return {
        "total": len(carried),
        "covered": len(carried) - len(uncovered),
        "out_of_scope": len(items(spec)) - len(carried),
        "by_requirement": carried,
        "uncovered": uncovered,
    }


def mark_out_of_scope(spec: Any, answer: Any) -> list[str]:
    """Apply ``[{"ref", "reason"}]``: requirements the planner says the workflow does not
    carry out, with why. Returns the ids marked."""
    known = by_id(spec)
    marked = []
    for entry in answer if isinstance(answer, list) else []:
        if not isinstance(entry, dict):
            continue
        [ref] = known_refs(spec, [entry.get("ref")]) or [None]
        reason = str(entry.get("reason") or "").strip()[:300]
        if ref and reason:
            known[ref]["status"] = "out_of_scope"
            known[ref]["reason"] = reason
            marked.append(ref)
    return marked


def summary_line(found: list[dict]) -> str:
    """"14 requirements: 5 rules, 3 thresholds, …" for the timeline."""
    if not found:
        return "No requirements found."
    counts: dict[str, int] = {}
    for item in found:
        counts[item["type"]] = counts.get(item["type"], 0) + 1
    parts = [f"{n} {t.replace('_', ' ')}{'s' if n != 1 else ''}"
             for t, n in sorted(counts.items(), key=lambda kv: -kv[1])]
    return f"{len(found)} requirement{'s' if len(found) != 1 else ''}: " + ", ".join(parts)


def to_json(found: list[dict]) -> str:
    return json.dumps(found, default=str)
