"""Business rules: extracted from documents, filed on any of the five levels, fetched for each plan."""

import asyncio
import json

import pytest

from tests.test_industry_knowledge import _ctx, _item, db  # noqa: F401  (db is a fixture)

PROCESS = "process.mortgage_origination"
CHECK = "process.mortgage_origination.valuation"
CLAIMS = "process.claims_handling"

TEXT = ("Valuation. When the loan to value ratio is above 90 percent, a senior underwriter must approve the offer. "
        "An offer is valid for 30 days after it is issued. The team meets on Mondays.")


@pytest.fixture
def tree(db, monkeypatch):  # noqa: F811
    from app.catalog import store
    from app.config import settings
    from app.knowledge import embed

    store.create_concept(CHECK, "process", "Property valuation", PROCESS)
    store.create_concept(CLAIMS, "process", "Claims handling")
    store.link_concepts(CLAIMS, "domain.health")
    for key, value in {"BUSINESS_RULES_MODE": "auto", "BUSINESS_RULES_AUTO_APPROVE": True,
                       "BUSINESS_RULES_FROM_PROCESSES": True, "BUSINESS_RULES_PACK_SIZE": 20,
                       "BUSINESS_RULES_VIEW_SIZE": 8, "BUSINESS_RULES_CODE_ITEMS": 6}.items():
        monkeypatch.setattr(settings, key, value)

    async def no_vectors(client, ids=None, **kw):
        return 0

    monkeypatch.setattr(embed, "embed_missing", no_vectors)
    return db


def _rule(**kw):
    data = {"category": "business_rule", "concept_id": PROCESS, "title": "Two income proofs are required",
            "body": "Every application needs two proofs of income."}
    data.update(kw)
    return _item(**data)


def _answers(monkeypatch, *answers):
    """Answer each model call in turn; returns the calls."""
    from app.core import decision

    left, calls = list(answers), []

    async def fake(client, **kw):
        calls.append(kw)
        return json.dumps(left.pop(0))

    monkeypatch.setattr(decision, "decide", fake)
    return calls


def _extracted(**kw):
    return {"title": "Senior approval above 90 percent LTV", "force": "mandatory", "node": CHECK,
            "body": "When loan to value is above 90 percent, a senior underwriter must approve the offer.",
            "quote": "above 90 percent, a senior underwriter must approve the offer", "confidence": "high", **kw}


# ── Where a rule may be filed ──────────────────────────────────────────────


def test_only_business_rules_may_be_filed_below_the_domain_tree(tree):
    from app.knowledge import industry

    assert industry.check_node(PROCESS, "business_rule")["id"] == PROCESS
    for category in (None, "regulation"):
        with pytest.raises(industry.NodeError):
            industry.check_node(PROCESS, category)
    assert [industry.level_name(c) for c in (PROCESS, CHECK)] == ["process", "subprocess"]


# ── Extraction ─────────────────────────────────────────────────────────────


def test_rules_go_to_their_predicted_level_and_only_checked_ones_are_approved(tree, monkeypatch):
    from app.knowledge import business_rules, store

    calls = _answers(monkeypatch, {"rules": [
        _extracted(),
        _extracted(title="Offers lapse after 45 days", body="An offer is valid for 45 days.", node=PROCESS,
                   quote="An offer is valid for 30 days after it is issued"),
        _extracted(title="Offers need a manager", body="A manager signs offers.", node="domain.health",
                   quote="a manager signs every single offer"),
        _extracted(title="Offers are valid for 30 days", body="An offer lapses 30 days after issue.",
                   node="domain.lending", quote="valid for 30 days after it is issued", confidence="medium"),
    ]})
    added = asyncio.run(business_rules.add_source(None, concept_id=PROCESS, text=TEXT, title="Manual"))
    assert f"{CHECK} — subprocess — " in calls[0]["system"] and "domain.health" not in calls[0]["system"]

    items = {i["title"]: i for i in store.list_items(ids=added["result"]["item_ids"])}
    good = items["Senior approval above 90 percent LTV"]
    assert (good["concept_id"], good["status"], good["category"]) == (CHECK, "active", "business_rule")
    wrong_number = items["Offers lapse after 45 days"]
    assert wrong_number["status"] == "proposed" and "45" in wrong_number["rationale"]
    outside = items["Offers need a manager"]
    assert outside["concept_id"] == PROCESS and outside["status"] == "proposed"  # not another industry's node
    assert items["Offers are valid for 30 days"]["concept_id"] == "domain.lending"  # above the chosen node
    assert items["Offers are valid for 30 days"]["status"] == "proposed"  # medium confidence
    assert added["result"]["approved"] == 1 and added["result"]["waiting"] == 3
    assert added["result"]["by_level"] == {"subprocess": 1, "process": 2, "domain": 1}


def test_a_document_without_a_level_is_placed_by_prediction(tree, monkeypatch):
    from app.knowledge import business_rules, store

    calls = _answers(monkeypatch, {"node": PROCESS}, {"rules": [_extracted()]})
    added = asyncio.run(business_rules.add_source(None, text=TEXT, title="Manual"))
    assert added["source"]["concept_id"] == PROCESS and added["result"]["created"] == 1
    assert CLAIMS in calls[0]["system"]  # every level of every industry is offered

    _answers(monkeypatch, {"node": "process.invented"})
    with pytest.raises(store.KnowledgeError, match="Choose the level"):
        asyncio.run(business_rules.add_source(None, text=TEXT, title="Other"))
    assert {s["status"] for s in store.list_sources("business_rules")} == {"distilled", "failed"}


def test_the_same_rule_is_not_stored_twice_along_one_line_of_the_tree(tree, monkeypatch):
    from app.knowledge import business_rules

    same = _extracted()
    _answers(monkeypatch, {"rules": [{**same, "node": PROCESS}]}, {"rules": [same]},
             {"rules": [{**same, "node": CLAIMS}]})
    assert asyncio.run(business_rules.add_source(None, concept_id=PROCESS, text=TEXT))["result"]["created"] == 1
    again = asyncio.run(business_rules.add_source(None, concept_id=CHECK, text=TEXT))["result"]
    assert again["created"] == 0 and again["skipped_duplicates"] == 1
    # The same limit on another process is another rule.
    assert asyncio.run(business_rules.add_source(None, concept_id=CLAIMS, text=TEXT))["result"]["created"] == 1


def test_a_failed_read_keeps_the_rules_that_are_there(tree, monkeypatch):
    from app.core import decision
    from app.knowledge import business_rules, store

    _answers(monkeypatch, {"rules": [_extracted(confidence="low")]})
    source = asyncio.run(business_rules.add_source(None, concept_id=PROCESS, text=TEXT))["source"]

    async def down(client, **kw):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(decision, "decide", down)
    with pytest.raises(store.KnowledgeError, match="model unavailable"):
        asyncio.run(business_rules.distil_source(None, source["id"]))
    assert len(store.list_items(source_id=source["id"])) == 1


def test_a_process_document_is_read_and_its_new_version_replaces_the_rules(tree, monkeypatch):
    from app.knowledge import business_rules, store

    def document(doc_id, version, **kw):
        return {"id": doc_id, "concept_id": PROCESS, "version": version, "is_active": True, "status": "valid",
                "title": "Origination", "content": {"business_rules": [TEXT]}, **kw}

    async def read(doc):
        source = business_rules.schedule_document(object(), doc)
        await asyncio.gather(*business_rules._tasks.values())
        return source

    _answers(monkeypatch, {"rules": [_extracted()]},
             {"rules": [_extracted(title="Senior approval over 90 percent", body="Above 90 percent a senior signs.")]},
             {"rules": []})
    first = asyncio.run(read(document(1, 1)))
    [rule] = store.list_items(source_id=first["id"])
    assert rule["status"] == "active" and store.get_source(first["id"])["status"] == "distilled"

    second = asyncio.run(read(document(2, 2)))
    assert store.get_item(rule["id"])["status"] == "retired"
    [newer] = store.list_items(source_id=second["id"])
    # A version in which nothing was found does not wipe out the rules in use.
    asyncio.run(read(document(3, 3)))
    assert store.get_item(newer["id"])["status"] == "active"

    for skipped in ({"is_active": False}, {"status": "invalid"}, {"concept_id": None}):
        assert business_rules.schedule_document(object(), document(9, 9, **skipped)) is None
    assert business_rules.retire_document(2) == 1 and store.get_item(newer["id"])["status"] == "retired"


# ── Planning ───────────────────────────────────────────────────────────────


def _resolve(goal, concepts=("domain.lending.mortgage",), **kw):
    from app.knowledge import industry

    return asyncio.run(industry.resolve(None, goal=goal, concept_ids=list(concepts), **kw))


def test_a_plan_fetches_the_rules_of_the_process_its_goal_names(tree):
    _rule()
    _rule(title="Valuations expire after 90 days", body="Order a new valuation.", concept_id=CHECK)
    _rule(title="Lending conduct", body="Explain declines in writing.", concept_id="domain.lending")
    _rule(title="Claims need a police report", body="For theft claims.", concept_id=CLAIMS)
    pack = _resolve("automate mortgage origination for new customers")
    assert [p["id"] for p in pack["processes"]] == [PROCESS]
    assert {i["title"]: i["relation"] for i in pack["items"]} == {
        "Two income proofs are required": "exact", "Valuations expire after 90 days": "exact",
        "Lending conduct": "inherited"}


def test_rules_of_a_process_the_goal_does_not_name_stay_out(tree):
    _rule()
    assert _resolve("send a weekly mortgage newsletter") is None
    # Nothing matched at all: only a rule plainly about the same thing.
    _rule(title="Reimburse travel receipts under fifty euros automatically", concept_id=CLAIMS,
          body="Travel receipts under fifty euros are reimbursed automatically.")
    pack = _resolve("reimburse travel receipts under fifty euros", concepts=())
    assert [i["relation"] for i in pack["items"]] == ["matched"]
    assert _resolve("write a poem", concepts=()) is None


def test_rules_and_facts_have_their_own_limits_and_switches(tree, monkeypatch):
    from app.config import settings
    from app.knowledge import industry

    for n in range(4):
        _rule(title=f"Origination rule {n}", body=f"Rule body {n}.")
        _item(title=f"Regulation {n}", body=f"Mortgage regulation body {n}.")
    monkeypatch.setattr(settings, "INDUSTRY_VIEW_SIZE", 2)
    monkeypatch.setattr(settings, "BUSINESS_RULES_VIEW_SIZE", 3)
    pack = _resolve("mortgage origination")
    view = industry.view_items(pack, "decomposition")
    assert [sum(i["category"] == c for i in view) for c in ("regulation", "business_rule")] == [2, 3]
    text = industry.render(pack, "decomposition")
    assert text.index("── INDUSTRY KNOWLEDGE") < text.index("── BUSINESS RULES: BFSI › Lending › Mortgage › "
                                                            "Mortgage origination ──")
    assert text.count("industry_refs") == industry.REFS_INSTRUCTION.count("industry_refs")

    assert {i["category"] for i in _resolve("mortgage origination", mode="off")["items"]} == {"business_rule"}
    monkeypatch.setattr(settings, "BUSINESS_RULES_MODE", "off")
    assert {i["category"] for i in _resolve("mortgage origination")["items"]} == {"regulation"}
    assert industry.rules_event(None)["enabled"] is False


@pytest.mark.parametrize("subject", ["workflow", "agent"])
def test_the_planning_page_is_told_which_rules_were_fetched_and_used(tree, monkeypatch, subject):
    from app.core.specs import WorkflowSpec
    from app.knowledge import industry_pipeline
    from app.layers.agent.inventory_layer import INVENTORY_KEY
    from app.layers.industry_knowledge_layer import IndustryKnowledgeLayer

    rule = _rule()
    inventory = {"scope": {"scoped": True, "domains": ["domain.lending.mortgage"]}}
    ctx = _ctx(query="automate mortgage origination")
    ctx.metadata[INVENTORY_KEY] = inventory
    if subject == "workflow":
        ctx.workflow_spec = WorkflowSpec(goal=ctx.query, inventory=inventory)
        ctx.workflow_spec.definition = {"steps": []}
    events = []
    ctx.emit = lambda kind, data=None: events.append((kind, data))

    async def downstream(c):
        assert "Two income proofs" in industry_pipeline.block(c, "decomposition")
        industry_pipeline.record_refs(c, "goal_decomposition",
                                      {"industry_refs": [{"ref": f"industry:{rule['id']}", "how": "added a step"}]})
        # Told while planning goes on, not only when it ends.
        assert any(k == "business_rules_applied" for k, _ in events)
        return c

    asyncio.run(IndustryKnowledgeLayer(subject).process(ctx, downstream))
    fetched = json.loads(next(d for k, d in events if k == "business_rules"))
    assert [r["id"] for r in fetched["rules"]] == [rule["id"]] and fetched["processes"][0]["id"] == PROCESS
    used = json.loads(next(d for k, d in events if k == "business_rules_applied"))["usage"]
    assert used["goal_decomposition"][0]["how"] == "added a step"


def test_both_planners_fetch_rules_before_they_design():
    from app.layers import chat_pipeline, workflow_pipeline

    for pipeline, first_decision in ((chat_pipeline, "archetype"), (workflow_pipeline, "goal_decomposition")):
        names = [layer.name for layer in pipeline._layers]
        assert names.index("industry_knowledge") < min(i for i, n in enumerate(names) if first_decision in n)


# ── API ────────────────────────────────────────────────────────────────────


def test_api_levels_items_and_preview(tree):
    from fastapi.testclient import TestClient

    from app.dependencies import get_mistral_client
    from app.main import app

    app.dependency_overrides[get_mistral_client] = lambda: None
    try:
        client = TestClient(app)
        created = client.post("/api/business-rules/items", json={
            "concept_id": CHECK, "title": "Valuations expire", "body": "After 90 days order a new valuation."})
        assert created.status_code == 200, created.text
        assert created.json()["category"] == "business_rule" and created.json()["level"] == "subprocess"
        rule_id = created.json()["id"]

        nodes = {n["id"]: n for n in client.get("/api/business-rules/tree").json()["nodes"]}
        assert [nodes[i]["level"] for i in ("domain.bfsi", "domain.lending", "domain.lending.mortgage", PROCESS,
                                            CHECK)] == ["industry", "domain", "subdomain", "process", "subprocess"]
        assert nodes[PROCESS]["parent_id"] == "domain.lending.mortgage"
        assert nodes["domain.bfsi"]["counts"]["below"] == 1 and nodes[CHECK]["counts"]["active"] == 1

        def titles(**params):
            return [i["title"] for i in client.get("/api/business-rules/items", params=params).json()["items"]]

        assert titles(concept_id="domain.bfsi") == [] and titles(concept_id="domain.bfsi", below=True)
        # A process's rules are on this page only.
        industry_page = client.get("/api/industry-knowledge/items").json()["items"]
        assert industry_page == []
        assert client.get("/api/industry-knowledge/tree").json()["totals"]["active"] == 0

        preview = client.post("/api/business-rules/preview",
                              json={"goal": "automate mortgage origination property valuation"}).json()
        assert [r["id"] for r in preview["rules"]] == [rule_id]
        moved = client.put(f"/api/business-rules/items/{rule_id}", json={"concept_id": "domain.lending"})
        assert moved.json()["level"] == "domain"
        assert client.put(f"/api/business-rules/items/{_item()['id']}", json={"title": "x"}).status_code == 404
        assert client.post("/api/business-rules/items/status",
                           json={"ids": [rule_id], "status": "retired"}).json()["updated"] == 1
        assert client.delete(f"/api/business-rules/items/{rule_id}").json() == {"deleted": 1}
    finally:
        app.dependency_overrides.pop(get_mistral_client, None)
