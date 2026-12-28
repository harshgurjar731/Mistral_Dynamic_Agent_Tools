"""
Business rules — from documents to the level each rule belongs to, and to the plans it governs.

    a document uploaded on the Business rules page, at any level or none
    a process document that becomes its process's active version
        ─► read ─► predict the node it is about (when none was chosen)
        ─► extract rules (JSON), each with the node it is about
        ─► check each against the document: its quote and its numbers must be in it
        ─► file on that node ─► drop duplicates ─► embed
        ─► approved when checked and high-confidence (Settings), else waiting for review

A rule is a knowledge item (kind ``reference``, category ``business_rule``), so
ranking, per-decision views, code generation and "used by" are the ones
``app.knowledge.industry`` already has. What is different is where it may be
filed — all five levels: industry › domain › subdomain › process › subprocess —
and that a plan finds its processes from the request itself (``processes_for``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from app.knowledge import industry, store

logger = logging.getLogger(__name__)

CATEGORY = industry.RULE
#: ``knowledge_sources.purpose`` / ``source_type`` of the documents read here.
PURPOSE = "business_rules"
PROCESS_DOCUMENT = "process_document"

_DUPLICATE_SIMILARITY = 0.95
#: Processes a request may match, and how close to the best one they must score.
_MAX_PROCESSES = 2
_NEAR_BEST = 0.75
#: Nodes the model is shown when it predicts where a document or a rule belongs.
_MAX_NODES = 150
#: Background extractions read at the same time.
_CONCURRENT = 2
#: A background extraction still "pending" after this was cut off by a restart.
_STALE_AFTER = timedelta(minutes=30)

SYSTEM_PROMPT = """\
You extract BUSINESS RULES from a document, for a platform that plans AI agents and workflows.

A business rule is a statement the business holds work to: who or what is eligible, a limit or
threshold, an approval or sign-off that is needed, a check that must pass, how a value is
calculated, a deadline or service level, a document that is required, a separation of duties, what
happens in an exception. The document may be a process description, a policy, a manual, a contract,
a regulation or a set of notes.

NOT business rules — leave them out: a step or role described without a condition or constraint,
background, marketing, definitions, and technical advice about software, prompts, APIs or retries.

Each rule states ONE rule and is self-contained: a planner who reads only that rule can apply it.
Keep every number, unit, limit, role and name exactly as written. Never invent a rule, never
generalise beyond the text, and do not repeat a rule.

Fields per rule:
- title: <= 12 words, stating the rule itself.
- body: 1-3 sentences; "When <condition>, <what must happen>" where the rule has a condition.
- force: mandatory | prohibited | recommended | informational. mandatory/prohibited only when the
  text is categorical (must, shall, required, never, may not, or a hard limit).
- node: the id of the ONE node from the list that the rule belongs to — a rule about one
  subprocess goes on that subprocess, a rule about the process on the process, and a rule goes on
  a domain or industry only when the text says it holds for all work there. "" when unsure.
- jurisdiction: "global", or the region or country the text limits it to (EU, UK, US-CA …).
- as_of: the date or year the rule is stated for (YYYY or YYYY-MM), or "".
- tags: up to 6 search words someone would type.
- page: the page number from the nearest "<!-- page N -->" marker before the passage, or null.
- quote: 5-25 words copied verbatim, without gaps, from the excerpt that supports the rule.
- confidence: high | medium | low — how clearly the excerpt states it.

Return JSON: {{"reasoning": "<one sentence>", "rules": [ ... ]}}. Return "rules": [] when the
excerpt states none.

The document was filed under: {node_path}
Nodes a rule may belong to (id — level — path):
{nodes}
"""

USER_PROMPT = """\
DOCUMENT: {title}
DEFAULT JURISDICTION: {jurisdiction}
EXCERPT {index} of {total}:

{text}
"""

PREDICT_PROMPT = """\
Decide which node of a business catalog a document is about. The levels are industry › domain ›
subdomain › process › subprocess. Choose the most specific node that covers the WHOLE document;
when it spans several, choose the node above them. Answer "" when none fits — never force one.

Nodes (id — level — path):
{nodes}

Return JSON: {{"node": "<id or empty>", "reasoning": "<one sentence>"}}.
"""


# ── Which processes a request is about ─────────────────────────────────────


def processes_for(goal: str, domains: Iterable[str], given: Iterable[str] = ()) -> list[str]:
    """The processes whose rules a plan should follow: those already in use, else the ones the
    request names closely enough. Lexical — no model call."""
    chosen = industry.run_processes(given)
    if chosen:
        return chosen
    from app.process import resolver

    try:
        domains = list(domains)
        candidates = resolver.candidates_for(goal, {"domains": domains} if domains else None)
    except Exception as e:
        logger.warning("Processes for business rules could not be matched: %s", e)
        return []
    threshold = float(industry.setting("PROCESS_MATCH_MIN_SCORE", 3.0))
    named = [c for c in candidates if c["score"] >= threshold and _names(goal, c["concept_id"])]
    if not named:
        return []
    best = named[0]["score"]
    return [c["concept_id"] for c in named if c["score"] >= best * _NEAR_BEST][:_MAX_PROCESSES]


def _names(goal: str, process_id: str) -> bool:
    """Whether the goal has a word of this process that is not just its industry's or domain's:
    "mortgage" says nothing about which of the mortgage processes is meant."""
    from app.catalog import store as catalog_store
    from app.catalog.match import PROCESS_STOPWORDS, tokens

    concept = catalog_store.get_concept(process_id) or {}
    domain = catalog_store.domain_of(process_id)
    shared = tokens(industry.path_label(domain), PROCESS_STOPWORDS) if domain else set()
    goal_words = tokens(goal, PROCESS_STOPWORDS)
    names = tokens(" ".join([concept.get("label") or "", *(concept.get("synonyms") or [])]), PROCESS_STOPWORDS)
    if not names - shared:
        return bool(goal_words & names)
    return bool(goal_words & (names | tokens(concept.get("definition") or "", PROCESS_STOPWORDS)) - shared)


# ── The nodes a document or rule may be filed on ───────────────────────────


def _describe(ids: Iterable[str]) -> list[tuple[str, str, str]]:
    cache: dict[str, str] = {}
    rows = [(cid, industry.level_name(cid), industry.path_label(cid, cache)) for cid in ids]
    return sorted(rows, key=lambda r: r[2].lower())


def _lines(nodes: list[tuple[str, str, str]]) -> str:
    return "\n".join(f"  {cid} — {level} — {path}" for cid, level, path in nodes) or "  (none)"


def line_of(concept_id: str) -> set[str]:
    """The node, everything above it and everything below it — where its document's rules may go."""
    from app.catalog import store as catalog_store

    return ({concept_id} | catalog_store.tree_ancestors(concept_id)
            | catalog_store.tree_descendants(concept_id, include_self=False))


def all_nodes() -> list[str]:
    from app.catalog import store as catalog_store
    from app.catalog.vocab import SYSTEM_DOMAIN, Scheme

    return [c["id"] for scheme in (Scheme.DOMAIN.value, Scheme.PROCESS.value)
            for c in catalog_store.list_concepts(scheme)
            if c["id"] != SYSTEM_DOMAIN and not c["id"].startswith(SYSTEM_DOMAIN + ".")]


def _nearest(nodes: list[tuple[str, str, str]], text: str) -> list[tuple[str, str, str]]:
    """The nodes whose names share the most words with ``text``, when there are too many to show."""
    from app.catalog.match import PROCESS_STOPWORDS, tokens

    if len(nodes) <= _MAX_NODES:
        return nodes
    words = tokens(text[:20000], PROCESS_STOPWORDS)
    ranked = sorted(nodes, key=lambda n: -len(words & tokens(n[2], PROCESS_STOPWORDS)))
    return sorted(ranked[:_MAX_NODES], key=lambda n: n[2].lower())


async def predict_node(client: Any, text: str, title: str) -> str:
    """The node a document is about. Raises KnowledgeError when it cannot be told."""
    from app.config import settings
    from app.core.decision import LONG_TIMEOUT_MS, decide, parse_json

    nodes = _nearest(await asyncio.to_thread(lambda: _describe(all_nodes())), f"{title}\n{text}")
    if not nodes:
        raise store.KnowledgeError("There is no industry yet. Create one on the Processes page first.")
    raw = await decide(
        client, model=_model(settings), system=PREDICT_PROMPT.format(nodes=_lines(nodes)),
        user=f"DOCUMENT: {title or 'untitled'}\n\n{text[:12000]}",
        phase="business rules: which level the document is about",
        timeout_ms=LONG_TIMEOUT_MS, temperature=0.0)
    node = str((parse_json(raw, {}) or {}).get("node") or "").strip()
    if node not in {n[0] for n in nodes}:
        raise store.KnowledgeError("Could not tell which industry, domain or process this document is about. "
                                   "Choose the level and add it again.")
    return node


# ── Extraction ─────────────────────────────────────────────────────────────


def _model(settings: Any) -> str:
    return str(industry.setting("INDUSTRY_DISTILL_MODEL", "") or settings.KNOWLEDGE_DISTILL_MODEL)


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", (text or "").lower()))


def _numbers(text: str) -> set[str]:
    found = re.findall(r"\d+(?:[.,]\d+)*", text or "")
    return {n.replace(",", "").lstrip("0") or "0" for n in found}


def unsupported(item: dict, words: str, numbers: set[str]) -> str:
    """Why a rule cannot be confirmed in its document; "" when its quote and every number are in it."""
    quote = _words(item.get("quote") or "")
    if len(quote.split()) < 3 or f" {quote} " not in f" {words} ":
        return "Its quote was not found word for word in the document."
    missing = sorted(_numbers(f"{item['title']} {item['body']}") - numbers)
    if missing:
        return f"The document does not contain: {', '.join(missing)}."
    return ""


def document_text(content: Any) -> str:
    """A process document as readable text, one heading per section, so it is split between sections."""
    import yaml

    if not isinstance(content, dict):
        return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=1)
    return "\n\n".join(
        f"## {str(key).replace('_', ' ')}\n"
        + (yaml.safe_dump(value, allow_unicode=True, sort_keys=False, width=100000)
           if isinstance(value, (dict, list)) else str(value))
        for key, value in content.items() if value not in (None, "", [], {}))


async def distil(client: Any, text: str, *, title: str, concept_id: str,
                 jurisdiction: str = "global") -> tuple[list[dict], list[str]]:
    """Every business rule in a document, each with its node and whether it was confirmed."""
    from app.config import settings
    from app.core.decision import LONG_TIMEOUT_MS, decide, parse_json
    from app.knowledge.distill import chunks
    from app.knowledge.industry_ingest import _clean

    nodes = await asyncio.to_thread(lambda: _nearest(_describe(line_of(concept_id)), text))
    allowed = {n[0] for n in nodes} | {concept_id}
    system = SYSTEM_PROMPT.format(node_path=industry.path_label(concept_id), nodes=_lines(nodes))
    every = chunks(text)
    limit = max(1, int(industry.setting("INDUSTRY_MAX_EXCERPTS", 40)))
    pieces = every[:limit]
    words, numbers = _words(text), _numbers(text)

    async def one(index: int, piece: str) -> list[dict]:
        raw = await decide(
            client, model=_model(settings), system=system,
            user=USER_PROMPT.format(title=title or "untitled", jurisdiction=jurisdiction or "global",
                                    index=index, total=len(pieces), text=piece),
            phase=f"business rule extraction ({index}/{len(pieces)})",
            timeout_ms=LONG_TIMEOUT_MS, temperature=0.1)
        data = parse_json(raw, {}) or {}
        found = []
        for answer in data.get("rules") or []:
            item = _clean(answer, allowed_nodes=allowed, default_node=concept_id, jurisdiction=jurisdiction)
            if item:
                item["category"] = CATEGORY
                item["unsupported"] = unsupported(item, words, numbers)
                found.append(item)
        return found

    results = await asyncio.gather(*[one(i, p) for i, p in enumerate(pieces, 1)], return_exceptions=True)
    items: list[dict] = []
    notes: list[str] = []
    failures = [r for r in results if isinstance(r, BaseException)]
    if failures and len(failures) == len(results):
        raise store.KnowledgeError(f"The document could not be read for rules: {str(failures[0])[:300]}")
    for i, result in enumerate(results, 1):
        if isinstance(result, BaseException):
            notes.append(f"Excerpt {i} could not be read: {str(result)[:200]}")
        else:
            items.extend(result)
    if len(every) > limit:
        notes.append(f"Only the first {limit} of {len(every)} excerpts were read "
                     "(Settings → Industry knowledge → Excerpts read per document).")
    return items, notes


def _save(items: list[dict], *, source: dict, auto: bool, origin: str) -> tuple[list[int], int, list[str]]:
    """Store the rules; one already on the same node, or above it, is not stored again."""
    from app.catalog import store as catalog_store

    known: dict[str, set[str]] = {}
    for i in store.list_items(kind="reference", category=CATEGORY, limit=100000):
        if i["status"] != "retired":
            known.setdefault(store.content_hash(i["title"], i["body"]), set()).add(i.get("concept_id") or "")
    created: list[int] = []
    skipped = 0
    notes: list[str] = []
    for item in items:
        node = item["concept_id"]
        digest = store.content_hash(item["title"], item["body"])
        if known.get(digest, set()) & ({node} | catalog_store.tree_ancestors(node)):
            skipped += 1
            continue
        doubt = item.get("unsupported") or ""
        approved = auto and not doubt and item["confidence"] == "high"
        try:
            saved = store.create_item({
                **{k: item.get(k) for k in ("title", "body", "strength", "concept_id", "jurisdiction",
                                            "as_of", "tags", "confidence")},
                "kind": "reference", "category": CATEGORY, "audience": "builder",
                "status": "active" if approved else "proposed", "origin": origin,
                "source_id": source["id"], "rationale": doubt,
                "source_ref": {"page": item.get("page"), "quote": item.get("quote"),
                               "document_id": source.get("document_id")},
            })
        except store.KnowledgeError as e:
            notes.append(f"\"{item['title']}\" skipped: {e}")
            continue
        known.setdefault(digest, set()).add(node)
        created.append(saved["id"])
    return created, skipped, notes


def _drop_repeats(created: list[int]) -> list[int]:
    """Delete new rules that say what an approved rule on the same node, or above it, already says.

    Only along one line of the tree: the same limit on two processes is two rules."""
    from app.catalog import store as catalog_store
    from app.knowledge.industry import _cosine

    new = [i for i in store.list_items(ids=created, embedding=True) if i.get("embedding")]
    others = [i for i in store.list_items(kind="reference", category=CATEGORY, status="active", embedding=True)
              if i["id"] not in set(created) and i.get("embedding")]
    dropped = []
    for item in new:
        line = {item["concept_id"]} | catalog_store.tree_ancestors(item["concept_id"])
        if any(o["concept_id"] in line and _cosine(item["embedding"], o["embedding"]) >= _DUPLICATE_SIMILARITY
               for o in others):
            store.delete_item(item["id"])
            dropped.append(item["id"])
    return dropped


async def _finish(client: Any, source: dict, items: list[dict], notes: list[str], *, auto: bool,
                  origin: str, document_type: str) -> dict:
    from app.knowledge import embed

    created, skipped, save_notes = await asyncio.to_thread(
        _save, items, source=source, auto=auto, origin=origin)
    notes = notes + save_notes
    embedded = await embed.embed_missing(client, created) if created else 0
    dropped = await asyncio.to_thread(_drop_repeats, created) if embedded else []
    created = [i for i in created if i not in set(dropped)]
    saved = store.list_items(ids=created)
    waiting = sum(1 for i in saved if i["status"] == "proposed")
    if not items:
        notes.insert(0, "No business rule was found in this document.")
    store.update_source(source["id"], status="distilled", item_count=len(created),
                        message=" ".join(notes)[:2000] or None)
    return {"source_id": source["id"], "document_type": document_type, "created": len(created),
            "approved": len(created) - waiting, "waiting": waiting,
            "skipped_duplicates": skipped, "duplicates": len(dropped), "embedded": embedded,
            "conflicts": 0, "notes": notes, "item_ids": created,
            "by_level": _by_level(saved)}


def _by_level(items: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in items:
        level = industry.level_name(i.get("concept_id"))
        out[level] = out.get(level, 0) + 1
    return out


def _auto(auto_approve: Optional[bool]) -> bool:
    return bool(industry.setting("BUSINESS_RULES_AUTO_APPROVE", True)) if auto_approve is None else auto_approve


async def distil_source(client: Any, source_id: int, *, jurisdiction: str = "global",
                        auto_approve: Optional[bool] = None) -> dict:
    """Read a stored document for rules. Re-running replaces only those still waiting for review."""
    source = store.get_source(source_id, text=True)
    if not source or source.get("purpose") != PURPOSE:
        raise store.KnowledgeError(f"Business rule document {source_id} not found.")
    if not source.get("text"):
        raise store.KnowledgeError("The document has no extracted text.")
    if not source.get("concept_id"):
        node = await predict_node(client, source["text"], source["title"])
        source = {**source, **(store.update_source(source_id, concept_id=node) or {}), "text": source["text"]}
    industry.check_node(source["concept_id"], CATEGORY)

    # Read first: a failed read must not cost the rules that are there.
    items, notes = await distil(client, source["text"], title=source["title"],
                                concept_id=source["concept_id"], jurisdiction=jurisdiction)
    for old in store.list_items(source_id=source_id, status="proposed"):
        store.delete_item(old["id"])
    if items and source.get("source_type") == PROCESS_DOCUMENT:
        await asyncio.to_thread(_supersede, source)
    return await _finish(client, source, items, notes, auto=_auto(auto_approve), origin="distilled",
                         document_type="document")


# ── Documents added on the page ────────────────────────────────────────────


async def add_source(client: Any, *, concept_id: str = "", data: Optional[bytes] = None, filename: str = "",
                     content_type: str = "", url: str = "", text: str = "", title: str = "",
                     jurisdiction: str = "global", auto_approve: Optional[bool] = None) -> dict:
    """Add a document at any level. Without ``concept_id`` the level is predicted from its text."""
    from app.knowledge import extract
    from app.knowledge.industry_ingest import _clean, parse_pack

    if concept_id:
        industry.check_node(concept_id, CATEGORY)
    source_type = "file" if data is not None else "url" if url else "text"
    if source_type == "text" and not text.strip():
        raise store.KnowledgeError("Provide a file, a URL or some text.")
    source = store.create_source(title=title or filename or url or "Pasted text", source_type=source_type,
                                 filename=filename or None, url=url or None, concept_id=concept_id or None,
                                 status="pending", purpose=PURPOSE)
    try:
        pack = parse_pack(data, filename) if data is not None else None
        started = time.monotonic()
        if data is not None:
            extracted, method = await extract.from_bytes(client, data, filename, content_type)
        elif url:
            extracted, method, page_title = await extract.from_url(client, url)
            if not title and page_title:
                store.update_source(source["id"], title=page_title[:300])
        else:
            extracted, method = text, "text"
        store.update_source(source["id"], text=extracted, status="extracted",
                            extraction_seconds=time.monotonic() - started,
                            message=f"Extracted with {method}.")
        if pack is None:
            result = await distil_source(client, source["id"], jurisdiction=jurisdiction,
                                         auto_approve=auto_approve)
        else:
            # A list of rules someone already wrote: stored as written, approved.
            node = concept_id or str(pack.get("node") or "") or await predict_node(client, extracted, title or filename)
            industry.check_node(node, CATEGORY)
            source = store.update_source(source["id"], concept_id=node) or source
            allowed = line_of(node)
            items = [{**i, "confidence": "high"} for i in (
                _clean({**r, "node": r.get("node") or r.get("concept_id")}, allowed_nodes=allowed,
                       default_node=node, jurisdiction=str(pack.get("jurisdiction") or jurisdiction))
                for r in pack["entries"] if isinstance(r, dict)) if i]
            result = await _finish(client, source, items, ["Imported as a list of rules."], auto=True,
                                   origin="user", document_type="rule_list")
    except Exception as e:
        store.update_source(source["id"], status="failed", message=str(e)[:1000])
        if isinstance(e, (store.KnowledgeError, industry.NodeError)):
            raise
        logger.warning("Business rules could not be read from '%s': %s", source["title"], e, exc_info=True)
        raise store.KnowledgeError(f"Could not read the document: {e}") from e
    return {"source": store.get_source(source["id"]), "result": result}


# ── Process documents ──────────────────────────────────────────────────────

_tasks: dict[int, asyncio.Task] = {}
_gate: Optional[tuple[Any, asyncio.Semaphore]] = None


def _semaphore() -> asyncio.Semaphore:
    """One per event loop (tests run several)."""
    global _gate
    loop = asyncio.get_running_loop()
    if _gate is None or _gate[0] is not loop:
        _gate = (loop, asyncio.Semaphore(_CONCURRENT))
    return _gate[1]


def _document_sources(document_id: Any = None, concept_id: Optional[str] = None) -> list[dict]:
    return [s for s in store.list_sources(PURPOSE) if s["source_type"] == PROCESS_DOCUMENT
            and (document_id is None or s["document_id"] == str(document_id))
            and (concept_id is None or s["concept_id"] == concept_id)]


def _retire(source: dict, reason: str) -> int:
    ids = [i["id"] for i in store.list_items(source_id=source["id"], statuses=("active", "proposed"))]
    for item_id in ids:
        store.update_item(item_id, {"status": "retired", "rationale": reason})
    return len(ids)


def _supersede(source: dict) -> None:
    """Retire the rules read from the process's other document versions."""
    for other in _document_sources(concept_id=source["concept_id"]):
        if other["id"] != source["id"]:
            _retire(other, f"Replaced by the rules of \"{source['title']}\".")


def retire_document(document_id: int) -> int:
    """The process document was deleted: plans stop using the rules read from it."""
    return sum(_retire(s, "Its process document was deleted.") for s in _document_sources(document_id))


def schedule_document(client: Any, document: Optional[dict]) -> Optional[dict]:
    """Read a process's active document for rules, in the background. Returns its source, or None
    when there is nothing to read. Must be called from the event loop; never raises."""
    try:
        if (client is None or not document or not document.get("concept_id") or not document.get("is_active")
                or document.get("status") != "valid" or not document.get("content")):
            return None
        title = f"{document.get('title') or 'Process document'} v{document.get('version') or 1}"
        fields = {"title": title, "text": document_text(document["content"]), "status": "pending",
                  "concept_id": document["concept_id"], "filename": document.get("filename"),
                  "message": "Reading the process document for business rules…"}
        existing = _document_sources(document["id"])
        source = (store.update_source(existing[0]["id"], **fields) if existing else
                  store.create_source(**fields, source_type=PROCESS_DOCUMENT, document_id=str(document["id"]),
                                      purpose=PURPOSE))
        if not source or source["id"] in _tasks:
            return source

        async def work() -> None:
            try:
                async with _semaphore():
                    await distil_source(client, source["id"])
            except Exception as e:
                logger.warning("Business rules of process document %s could not be read: %s", document["id"], e)
                store.update_source(source["id"], status="failed", message=str(e)[:1000])
            finally:
                _tasks.pop(source["id"], None)

        # Held until done: a bare task can be garbage-collected mid-run.
        _tasks[source["id"]] = asyncio.create_task(work(), name=f"business-rules:{source['id']}")
        return source
    except Exception as e:
        logger.warning("Business rules of a process document could not be scheduled: %s", e)
        return None


def on_document_active(result: Any) -> None:
    """Called when a process document may have become the active version. Never raises."""
    if not bool(industry.setting("BUSINESS_RULES_FROM_PROCESSES", True)):
        return
    document = result.get("document") if isinstance(result, dict) and "document" in result else result
    try:
        from app.dependencies import get_mistral_client

        client = get_mistral_client()
    except Exception as e:
        logger.info("Business rules not extracted: no model client (%s)", e)
        return
    schedule_document(client, document if isinstance(document, dict) else None)


def unread_documents(concept_id: Optional[str] = None) -> list[dict]:
    """Active process documents (under ``concept_id``) that were never read for rules."""
    from app.catalog import store as catalog_store
    from app.process import store as process_store

    ids = [cid for cid in all_nodes() if industry.run_processes([cid])]
    if concept_id:
        below = catalog_store.tree_descendants(concept_id)
        ids = [cid for cid in ids if cid in below]
    done = {s["document_id"] for s in _document_sources() if s["status"] != "failed"}
    return [d for d in process_store.active_for(ids).values() if str(d["id"]) not in done]


def list_documents() -> list[dict]:
    """The documents read for rules. One a restart cut off is reported as failed."""
    cache: dict[str, str] = {}
    out = []
    for s in store.list_sources(PURPOSE):
        created = _since(s)
        if s["status"] == "pending" and s["id"] not in _tasks and created and created > _STALE_AFTER:
            s = store.update_source(s["id"], status="failed", message="Interrupted. Read it again.") or s
        out.append({**s, "path": industry.path_label(s.get("concept_id"), cache),
                    "level": industry.level_name(s.get("concept_id"))})
    return out


def _since(source: dict) -> Optional[timedelta]:
    """Time since the source last changed (stored in UTC without a zone)."""
    try:
        changed = datetime.fromisoformat(source.get("updated_at") or source["created_at"])
        return datetime.now(timezone.utc).replace(tzinfo=None) - changed
    except (KeyError, TypeError, ValueError):
        return None
