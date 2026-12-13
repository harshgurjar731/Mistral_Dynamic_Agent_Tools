"""Phase 7 — schedules, webhooks and the chat-assistant flag."""

from types import SimpleNamespace

import pytest

from app.services import remote_workflows, workflow_triggers as wt


@pytest.mark.parametrize("text,cron", [
    ("Send the report every Monday at 9am", "0 9 * * 1"),
    ("run this daily at 18:30", "30 18 * * *"),
    ("every hour check the queue", "0 * * * *"),
    ("each weekday at 8", "0 8 * * 1-5"),
    ("monthly on the 15th at 7am", "0 7 15 * *"),
    ("every 15 minutes poll the inbox", "*/15 * * * *"),
    ("every Monday and every Thursday at 10am", "0 10 * * 1,4"),
    ("weekly digest", "0 9 * * 1"),
    ("process every invoice that arrives", None),
    ("summarise this document", None),
])
def test_schedule_suggestions(text, cron):
    got = wt.suggest_schedule(text)
    assert (got or {}).get("cron") == cron


@pytest.mark.parametrize("expr,ok", [
    ("0 9 * * 1", True), ("*/5 * * * *", True), ("0 9 * * mon-fri", True), ("0 9 1,15 * *", True),
    ("0 9 * *", False), ("every monday", False), ("0 9 * * 1 extra", False),
])
def test_cron_validation(expr, ok):
    assert wt.valid_cron(expr) is ok


def test_schedule_store_and_apply(monkeypatch):
    wt.forget_workflow("wf_sched")
    row = wt.set_schedule("wf_sched", cron="0 9 * * 1", input={"a": 1})
    assert row["cron"] == "0 9 * * 1" and row["enabled"] and not row["applied"]
    with pytest.raises(ValueError):
        wt.set_schedule("wf_sched", cron="nope")

    calls = []

    class Schedules:
        def schedule_workflow(self, **kw):
            calls.append(("schedule", kw))
            return SimpleNamespace(schedule_id=kw["schedule_id"])

        def unschedule_workflow(self, **kw):
            calls.append(("unschedule", kw))

    monkeypatch.setattr("app.auth.workers.current_deployment_name", lambda: "ws-queue")
    client = SimpleNamespace(workflows=SimpleNamespace(schedules=Schedules()))
    applied = wt.apply_schedule(client, "wf_sched")
    kind, kw = calls[0]
    assert kind == "schedule" and kw["workflow_identifier"] == "wf_sched"
    assert kw["schedule"] == {"input": {"a": 1}, "cron_expressions": ["0 9 * * 1"], "time_zone_name": "UTC"}
    assert kw["deployment_name"] == "ws-queue" and applied["applied"]

    # Applying again replaces it; disabling takes it off Mistral.
    wt.set_schedule("wf_sched", cron="0 9 * * 1", enabled=False)
    off = wt.apply_schedule(client, "wf_sched")
    assert calls[-1][0] == "unschedule" and not off["applied"]

    assert wt.remove_schedule(client, "wf_sched") and wt.get_schedule("wf_sched") is None


def test_apply_errors_are_recorded_not_raised():
    wt.forget_workflow("wf_err")
    wt.set_schedule("wf_err", cron="0 * * * *")

    class Broken:
        def schedule_workflow(self, **kw):
            raise RuntimeError("404 workflow not registered")

    row = wt.apply_schedule(SimpleNamespace(workflows=SimpleNamespace(schedules=Broken())), "wf_err")
    assert "404" in row["remote_error"] and not row["applied"]
    wt.forget_workflow("wf_err")


def test_webhook_tokens_are_hashed_rotated_and_disabled():
    wt.forget_workflow("wf_hook")
    row, token = wt.create_webhook("wf_hook", "jira")
    assert token.startswith("wfh_") and token not in str(row)
    assert wt.resolve_webhook(token)["workflow_name"] == "wf_hook"
    assert wt.resolve_webhook("wfh_wrong") is None and wt.resolve_webhook("nope") is None
    _, new = wt.rotate_webhook(row["id"])
    assert wt.resolve_webhook(token) is None and wt.resolve_webhook(new)
    wt._update(row["id"], enabled=False)
    assert wt.resolve_webhook(new) is None
    wt.forget_workflow("wf_hook")


def test_metadata_body_carries_the_chat_flag_only_when_given():
    assert "available_in_chat_assistant" not in remote_workflows.metadata_body("a_b", "d")
    body = remote_workflows.metadata_body("a_b", "d", True)
    assert body["available_in_chat_assistant"] is True and body["display_name"] == "A B"


def test_webhook_route_starts_the_workflow_in_its_workspace(monkeypatch):
    import asyncio

    from app.auth.context import current_workspace_id
    from app.routes import workflow_triggers as routes
    from app.routes import workflows as wf_routes

    seen = {}

    async def fake_execute(name, request):
        seen.update(name=name, input=request.input, workspace=current_workspace_id())
        return SimpleNamespace(execution_id="ex1", workflow_name=name, status="RUNNING", source="mistral")

    monkeypatch.setattr(wf_routes, "execute_workflow_endpoint", fake_execute)
    monkeypatch.setattr(wt, "resolve_webhook",
                        lambda token: {"id": "trg_1", "workflow_name": "wf", "workspace_id": "ws_9"})

    class Req:
        async def json(self):
            return {"ticket": "JIRA-1"}

    out = asyncio.run(routes.fire_webhook("wfh_x", Req()))
    assert out["execution_id"] == "ex1"
    assert seen == {"name": "wf", "input": {"ticket": "JIRA-1"}, "workspace": "ws_9"}


def test_webhook_path_is_public_and_triggers_need_deploy_permission():
    from app.auth import permissions

    def rule(method, path):
        return next(r for r in permissions.RULES if method in r.methods and r.pattern.match(path))

    assert rule("POST", "/hooks/workflows/wfh_abc").access == "public"
    # Triggers start runs with nobody pressing "Run": deploy permission, like publish.
    for method, path in [("PUT", "/workflows/wf/schedule"), ("POST", "/workflows/wf/schedule/run"),
                         ("POST", "/workflows/wf/webhooks"), ("PATCH", "/workflows/wf/webhooks/t1"),
                         ("POST", "/workflows/wf/webhooks/t1/rotate"),
                         ("PUT", "/workflows/wf/chat-assistant")]:
        assert rule(method, path).perms == ("workflows.deploy",), path
    assert rule("GET", "/workflows/wf/triggers").perms == ("workflows.view",)


def test_webhook_routes_never_touch_another_workflows_hook():
    import asyncio

    from fastapi import HTTPException

    from app.routes import workflow_triggers as routes

    row, token = wt.create_webhook("wf_owner")

    class Req:
        base_url = "http://test/"

    for call in (lambda: routes.rotate_webhook("wf_other", row["id"], Req()),
                 lambda: routes.enable_webhook("wf_other", row["id"], routes.EnabledRequest(enabled=False)),
                 lambda: routes.delete_webhook("wf_other", row["id"])):
        with pytest.raises(HTTPException) as caught:
            asyncio.run(call())
        assert caught.value.status_code == 404
    hook = wt.resolve_webhook(token)
    assert hook is not None and hook["enabled"], "the old token still works and the hook is still on"
    wt.forget_workflow("wf_owner")
