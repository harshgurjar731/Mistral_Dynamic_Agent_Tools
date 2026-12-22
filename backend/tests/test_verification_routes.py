"""The verify route answers a workflow with nothing to verify with 409, not 500."""
import asyncio

import pytest
from fastapi import HTTPException


def test_no_scenarios_is_a_conflict_not_a_server_error(monkeypatch):
    from app.routes import verification as routes
    from app.verification import run

    async def no_scenarios(name, **kw):
        raise run.VerificationError(f"{name} has no scenarios to verify. Add or generate some first.")

    monkeypatch.setattr(routes, "_workflow_or_404", lambda name: {"name": name})
    monkeypatch.setattr(run, "verify", no_scenarios)
    with pytest.raises(HTTPException) as e:
        asyncio.run(routes.verify("wf", routes.VerifyRequest()))
    assert e.value.status_code == 409 and "no scenarios" in e.value.detail


def _collect(response) -> list[tuple[str, dict]]:
    import json

    async def read():
        out = []
        async for chunk in response.body_iterator:
            text = chunk if isinstance(chunk, str) else chunk.decode()
            event = text.split("\n")[0].split(": ", 1)[1]
            data = json.loads(text.split("\n")[1].split(": ", 1)[1])
            out.append((event, data))
        return out
    return read


def test_the_stream_sends_progress_then_the_report(monkeypatch):
    from app.routes import verification as routes
    from app.verification import run

    async def fake_verify(name, *, version=None, scenario_ids=None, progress=None):
        progress({"type": "start", "scenarios": 2})
        progress({"type": "scenario", "id": "a", "passed": True})
        await asyncio.sleep(0)
        progress({"type": "scenario", "id": "b", "passed": False})
        return {"status": "failed", "passed": 1}

    monkeypatch.setattr(routes, "_workflow_or_404", lambda name: {"name": name})
    monkeypatch.setattr(run, "verify", fake_verify)

    async def go():
        response = await routes.verify_stream("wf", routes.VerifyRequest())
        return await _collect(response)()
    events = asyncio.run(go())
    assert [e for e, _ in events] == ["start", "scenario", "scenario", "report", "done"]
    assert events[2][1]["passed"] is False and events[3][1]["status"] == "failed"


def test_the_stream_reports_an_error_instead_of_breaking(monkeypatch):
    from app.routes import verification as routes
    from app.verification import run

    async def no_scenarios(name, **kw):
        raise run.VerificationError("wf has no scenarios to verify.")

    monkeypatch.setattr(routes, "_workflow_or_404", lambda name: {"name": name})
    monkeypatch.setattr(run, "verify", no_scenarios)

    async def go():
        return await _collect(await routes.verify_stream("wf", routes.VerifyRequest()))()
    events = asyncio.run(go())
    assert events[0] == ("error", {"kind": "conflict", "detail": "wf has no scenarios to verify."})
    assert events[-1][0] == "done"


def test_a_gap_design_is_stored_only_when_its_rows_bind(monkeypatch):
    from types import SimpleNamespace

    from app.verification import gaps, scenarios

    definition = SimpleNamespace(input_schema=[], steps=[])
    monkeypatch.setattr("app.workflow_inputs.run_input.check", lambda d, v: [])
    raw = {"name": "Held order", "target": "decision:check:2",
           "preconditions": [{"entity": "orders", "bind": "o", "where": {"status": "held"}}],
           "run_input": {"from": "template", "template": {"order": {"id": "$o.id"}}},
           "expect": [{"path": "step_check_output.result.decision", "equals": "hold"}]}

    def bound(designed, connection, copy_set):
        return {"o": {"id": 7}}, {"order": {"id": 7}}

    form, why = gaps.check_design(raw, "SHOP", definition, index=0, ground=bound)
    assert why == "" and form["source"] == "gap:decision:check:2" and form["connection"] == "SHOP"
    assert form["expect"]["outputs"] == {"step_check_output.result.decision": "hold"}
    assert scenarios.trusted(scenarios.decision_provenance(scenarios.normalise({**form, "id": "x"}),
                                                           "check", "hold")) is False

    def no_rows(designed, connection, copy_set):
        raise scenarios.BindError("Precondition o: orders has 0 row(s)")

    form, why = gaps.check_design(raw, "SHOP", definition, index=0, ground=no_rows)
    assert form is None and "0 row" in why


def test_gaps_are_the_targets_no_scenario_claims(monkeypatch):
    from types import SimpleNamespace

    from app.verification import gaps, scenarios
    from app.workflow_revisions import store

    monkeypatch.setattr(scenarios, "coverage_targets", lambda d: [
        {"id": "decision:check:1", "kind": "decision", "step": "check", "rule": 1},
        {"id": "decision:check:2", "kind": "decision", "step": "check", "rule": 2},
        {"id": "effect:save", "kind": "effect", "step": "save"}])
    monkeypatch.setattr(store, "list_versions", lambda w: [])
    monkeypatch.setattr(scenarios, "list_for", lambda w, **k: [{"id": "a", "source": "decision:check:1"},
                                                              {"id": "b", "source": "gap:effect:save"}])
    assert [g["id"] for g in gaps.missing("wf", SimpleNamespace())] == ["decision:check:2"]
