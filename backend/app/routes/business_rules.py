"""
Business rules routes — the rules of an industry, domain, subdomain, process or subprocess.

    GET    /business-rules/config                 what the page needs from Settings
    GET    /business-rules/tree                   all five levels, with the rules filed on each
    GET    /business-rules/items                  list (?concept_id= &inherit= &below= &status= &source_id= &q=)
    POST   /business-rules/items                  write one by hand, at any level
    PUT    /business-rules/items/{id}             edit, or move to another level
    DELETE /business-rules/items/{id}
    POST   /business-rules/items/status           approve / retire many {ids, status}
    GET    /business-rules/items/{id}/usage       the builds that used it
    GET    /business-rules/sources                the documents read for rules
    POST   /business-rules/sources                upload a document at any level; no level: predicted
    POST   /business-rules/sources/{id}/distill   read it again (replaces what waits for review)
    DELETE /business-rules/sources/{id}           with its rules (?items=false keeps them)
    POST   /business-rules/from-processes         read the process documents not read yet
    POST   /business-rules/preview                the rules a request would be planned with

A rule is an industry-knowledge item of category ``business_rule``; the
technical rules agents and workflows are checked against are ``/rules``.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.config import settings
from app.dependencies import get_mistral_client
from app.knowledge import business_rules, industry, store
from app.routes.industry_knowledge import StatusBody, _bad, _decorate

router = APIRouter(prefix="/business-rules", tags=["Business rules"])


class RuleBody(BaseModel):
    concept_id: str
    title: str
    body: str
    strength: Optional[str] = "must"
    jurisdiction: Optional[str] = "global"
    as_of: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    status: str = "active"


class RulePatch(BaseModel):
    concept_id: Optional[str] = None
    title: Optional[str] = None
    body: Optional[str] = None
    strength: Optional[str] = None
    jurisdiction: Optional[str] = None
    as_of: Optional[str] = None
    tags: Optional[list[str]] = None
    status: Optional[str] = None


class FromProcessesBody(BaseModel):
    concept_id: Optional[str] = None


class PreviewBody(BaseModel):
    goal: str = Field(min_length=1)


def _rule(item_id: int) -> dict:
    item = store.get_item(item_id)
    if not item or item["kind"] != "reference" or item["category"] != business_rules.CATEGORY:
        raise HTTPException(status_code=404, detail=f"Business rule {item_id} not found.")
    return item


def _source(source_id: int) -> dict:
    source = store.get_source(source_id)
    if not source or source.get("purpose") != business_rules.PURPOSE:
        raise HTTPException(status_code=404, detail=f"Business rule document {source_id} not found.")
    return source


@router.get("/config")
async def config():
    return {
        "mode": settings.BUSINESS_RULES_MODE,
        "pack_size": settings.BUSINESS_RULES_PACK_SIZE,
        "view_size": settings.BUSINESS_RULES_VIEW_SIZE,
        "from_processes": settings.BUSINESS_RULES_FROM_PROCESSES,
        "auto_approve": settings.BUSINESS_RULES_AUTO_APPROVE,
        "source_max_mb": settings.INDUSTRY_SOURCE_MAX_MB,
        "max_excerpts": settings.INDUSTRY_MAX_EXCERPTS,
    }


def _tree() -> dict:
    from app.catalog import store as catalog_store
    from app.catalog.vocab import SYSTEM_DOMAIN, Scheme

    links = {link["source"]: link["target"] for link in catalog_store.all_links("part_of_domain")}
    concepts = [c for c in catalog_store.list_concepts(Scheme.DOMAIN.value)
                if c["id"] != SYSTEM_DOMAIN and not c["id"].startswith(SYSTEM_DOMAIN + ".")]
    ids = {c["id"] for c in concepts}
    processes = catalog_store.list_concepts(Scheme.PROCESS.value)
    parent = {c["id"]: c.get("parent_id") for c in concepts}
    parent.update({p["id"]: p.get("parent_id") or links.get(p["id"]) for p in processes})
    # A process linked to no industry has no place in this tree.
    changed = True
    placed = []
    while changed:
        changed = False
        for p in processes:
            if p["id"] not in ids and parent[p["id"]] in ids:
                ids.add(p["id"])
                placed.append(p)
                changed = True

    counts = store.industry_counts_by_concept(business_rules.CATEGORY)
    children: dict[Optional[str], list[str]] = {}
    for cid in ids:
        children.setdefault(parent.get(cid), []).append(cid)

    def below(cid: str) -> int:
        return sum(counts.get(k, {}).get("active", 0) + below(k) for k in children.get(cid, []))

    def domain_level(cid: str) -> str:
        depth, cursor = 1, parent.get(cid)
        while cursor and depth < 9:
            depth, cursor = depth + 1, parent.get(cursor)
        return {1: "industry", 2: "domain"}.get(depth, "subdomain")

    nodes = [{
        "id": c["id"], "label": c.get("label") or c["id"], "parent_id": parent.get(c["id"]),
        "definition": c.get("definition") or "",
        "level": (c.get("level_name") or "process") if c.get("scheme_id") == Scheme.PROCESS.value
        else domain_level(c["id"]),
        "counts": {**{s: counts.get(c["id"], {}).get(s, 0) for s in store.STATUSES}, "below": below(c["id"])},
    } for c in [*concepts, *placed]]
    nodes.sort(key=lambda n: n["label"].lower())
    return {"nodes": nodes,
            "totals": {s: sum(v.get(s, 0) for v in counts.values()) for s in store.STATUSES},
            "sources": len(store.list_sources(business_rules.PURPOSE)),
            "unread_process_documents": len(business_rules.unread_documents())}


@router.get("/tree")
async def tree():
    return await asyncio.to_thread(_tree)


def _items(concept_id: Optional[str], inherit: bool, below: bool, status: Optional[str],
           source_id: Optional[int], q: str, limit: int) -> dict:
    from app.catalog import store as catalog_store

    relation: Optional[dict[str, str]] = None
    if concept_id:
        relation = {concept_id: industry.EXACT}
        if inherit:
            relation.update({a: industry.INHERITED for a in catalog_store.tree_ancestors(concept_id)})
        if below:
            relation.update({d: industry.NARROWER
                             for d in catalog_store.tree_descendants(concept_id, include_self=False)})
    items = store.list_items(kind="reference", category=business_rules.CATEGORY, status=status,
                             source_id=source_id, limit=limit)
    if relation is not None:
        items = [i for i in items if (i.get("concept_id") or "") in relation]
    text = q.strip().lower()
    if text:
        items = [i for i in items if text in f"{i['title']} {i['body']} {' '.join(i['tags'])}".lower()]
    return {"items": _decorate(items, relation), "count": len(items)}


@router.get("/items")
async def list_items(concept_id: Optional[str] = None, inherit: bool = True, below: bool = False,
                     status: Optional[str] = None, source_id: Optional[int] = None, q: str = "",
                     limit: int = Query(2000, le=10000)):
    return await asyncio.to_thread(_items, concept_id, inherit, below, status, source_id, q, limit)


@router.post("/items")
async def create_item(body: RuleBody, client=Depends(get_mistral_client)):
    from app.knowledge import embed

    try:
        industry.check_node(body.concept_id, business_rules.CATEGORY)
        item = store.create_item({**body.model_dump(), "kind": "reference",
                                  "category": business_rules.CATEGORY, "origin": "user"})
    except (store.KnowledgeError, industry.NodeError) as e:
        raise _bad(e)
    await embed.embed_missing(client, [item["id"]])
    return _decorate([store.get_item(item["id"]) or item])[0]


@router.put("/items/{item_id}")
async def update_item(item_id: int, body: RulePatch, client=Depends(get_mistral_client)):
    from app.knowledge import embed

    _rule(item_id)
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        if "concept_id" in patch:
            industry.check_node(patch["concept_id"], business_rules.CATEGORY)
        item = store.update_item(item_id, patch)
    except (store.KnowledgeError, industry.NodeError) as e:
        raise _bad(e)
    if not item.get("has_embedding"):
        await embed.embed_missing(client, [item_id])
    return _decorate([store.get_item(item_id) or item])[0]


@router.delete("/items/{item_id}")
async def delete_item(item_id: int):
    _rule(item_id)
    return {"deleted": int(store.delete_item(item_id))}


@router.post("/items/status")
async def set_status(body: StatusBody):
    ids = [i["id"] for i in store.list_items(kind="reference", category=business_rules.CATEGORY, ids=body.ids)]
    try:
        return {"updated": store.set_status(ids, body.status)}
    except store.KnowledgeError as e:
        raise _bad(e)


@router.get("/items/{item_id}/usage")
async def item_usage(item_id: int):
    from app.routes import industry_knowledge

    _rule(item_id)
    return await industry_knowledge.item_usage(item_id)


@router.get("/sources")
async def list_sources():
    return {"sources": await asyncio.to_thread(business_rules.list_documents)}


@router.post("/sources")
async def add_source(
    concept_id: str = Form(""),
    file: Optional[UploadFile] = File(None),
    url: str = Form(""),
    text: str = Form(""),
    title: str = Form(""),
    jurisdiction: str = Form("global"),
    auto_approve: Optional[bool] = Form(None),
    client=Depends(get_mistral_client),
):
    data, filename, content_type = None, "", ""
    if file is not None:
        limit = settings.INDUSTRY_SOURCE_MAX_MB * 1024 * 1024
        # One byte over the limit is enough to refuse it.
        data = await file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(status_code=413,
                                detail=f"Files are limited to {settings.INDUSTRY_SOURCE_MAX_MB} MB "
                                       "(Settings → Industry knowledge).")
        filename, content_type = file.filename or "upload", file.content_type or ""
    try:
        added = await business_rules.add_source(
            client, concept_id=concept_id.strip(), data=data, filename=filename, content_type=content_type,
            url=url.strip(), text=text, title=title.strip(), jurisdiction=jurisdiction or "global",
            auto_approve=auto_approve)
    except (store.KnowledgeError, industry.NodeError) as e:
        raise _bad(e)
    source = added["source"] or {}
    return {**added, "source": {**source, "path": industry.path_label(source.get("concept_id")),
                                "level": industry.level_name(source.get("concept_id"))}}


@router.post("/sources/{source_id}/distill")
async def redistill(source_id: int, jurisdiction: str = "global", client=Depends(get_mistral_client)):
    _source(source_id)
    try:
        return await business_rules.distil_source(client, source_id, jurisdiction=jurisdiction)
    except (store.KnowledgeError, industry.NodeError) as e:
        raise _bad(e)


@router.delete("/sources/{source_id}")
async def delete_source(source_id: int, items: bool = True):
    _source(source_id)
    try:
        return store.delete_source(source_id, items=items)
    except store.KnowledgeError as e:
        raise _bad(e)


@router.post("/from-processes", status_code=202)
async def from_processes(body: FromProcessesBody, client=Depends(get_mistral_client)):
    """Read every active process document (under a node) that was never read for rules."""
    from app.process import store as process_store

    pending = await asyncio.to_thread(business_rules.unread_documents, body.concept_id)
    started = [business_rules.schedule_document(client, process_store.get_document(d["id"])) for d in pending]
    return {"started": sum(1 for s in started if s)}


@router.post("/preview")
async def preview(body: PreviewBody, client=Depends(get_mistral_client)):
    """The rules a plan for this request would be given — the same resolution planning uses."""
    from app.catalog import match

    scope = await asyncio.to_thread(match.scope_for_goal, body.goal)
    pack = await industry.resolve(client, goal=body.goal, concept_ids=scope.get("domains") or [], mode="off")
    return industry.rules_event(pack)
