"""Run-ready plan, phase 0: the benchmark's measures (no model is called)."""

import asyncio
import json
from types import SimpleNamespace

from app.core import decision
from app.core.decision import fit_json, track_calls


# ── Decision-call tally ─────────────────────────────────────────────────────


def test_track_calls_counts_calls_prompt_size_and_phase(monkeypatch):
    async def fake_complete(client, model, system, user, temperature, timeout_ms, effort, fallback):
        message = SimpleNamespace(content='{"ok": true}')
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    monkeypatch.setattr(decision, "_complete", fake_complete)

    async def run():
        await decision.decide(object(), model="m", system="s", user="x" * 100, phase="alpha")
        # Concurrent calls (as parallel layers make them) land in the same tally.
        await asyncio.gather(
            decision.decide(object(), model="m", system="s", user="y" * 10, phase="beta"),
            decision.decide(object(), model="m", system="s", user="z" * 5, phase="beta"))

    with track_calls() as stats:
        asyncio.run(run())
    assert stats["calls"] == 3 and stats["chars_in"] == 115
    assert stats["by_phase"]["alpha"]["calls"] == 1
    assert stats["by_phase"]["beta"] == {"calls": 2, "chars_in": 15, "seconds": stats["by_phase"]["beta"]["seconds"]}


def test_calls_outside_a_tally_are_not_counted(monkeypatch):
    async def fake_complete(*args):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))])

    monkeypatch.setattr(decision, "_complete", fake_complete)
    asyncio.run(decision.decide(object(), model="m", system="s", user="u", phase="p"))
    with track_calls() as stats:
        pass
    assert stats["calls"] == 0


# ── fit_json ────────────────────────────────────────────────────────────────


def test_fit_json_returns_everything_when_it_fits():
    value = {"a": [1, 2, 3]}
    assert json.loads(fit_json(value, 1000)) == value


def test_fit_json_drops_whole_entries_and_stays_valid_json():
    value = {"records": [{"id": i, "text": "x" * 50} for i in range(200)], "goal": "keep me"}
    text = fit_json(value, 2000)
    parsed = json.loads(text)  # never a cut-off document
    assert len(text) <= 2200
    assert parsed["goal"] == "keep me"
    assert 0 < len(parsed["records"]) < 200
    assert parsed["records"] == value["records"][:len(parsed["records"])]  # the first ones kept
    assert "omitted" in parsed["_omitted"]


def test_fit_json_on_a_list_marks_the_omission_as_an_entry():
    parsed = json.loads(fit_json([{"n": i} for i in range(500)], 500))
    assert parsed[-1]["_omitted"].endswith("omitted to fit")


# ── Benchmark helpers ───────────────────────────────────────────────────────


def test_long_goals_carry_a_whole_process_document():
    from evals.planner_benchmark import long_goals

    goals = long_goals()
    assert set(goals) == {"long_mortgage_approval", "long_kyc_onboarding"}
    assert all(len(text) > 15_000 for text in goals.values())
    assert "{" not in goals["long_kyc_onboarding"][:2000]  # rendered as text, not pasted JSON


def test_as_document_renders_nested_values_as_indented_text():
    from evals.planner_benchmark import as_document

    text = as_document({"stage_one": {"rules": ["a", "b"], "limit": 43}})
    assert text.splitlines() == ["stage one:", "  rules:", "    - a", "    - b", "  limit: 43"]


def test_compare_reports_old_to_new_for_shared_goals():
    from evals.planner_benchmark import compare

    old = {"g": {"valid": False, "dry_run": False, "seconds": 900, "decisions": {"calls": 40},
                 "activities": {"first_pass": 1, "total": 4}}}
    new = {"g": {"valid": True, "dry_run": True, "seconds": 600, "decisions": {"calls": 30},
                 "activities": {"first_pass": 4, "total": 4}}, "other": {}}
    [line] = compare(old, new)
    assert line.startswith("g: ")
    assert "valid False→True" in line and "seconds 900→600" in line and "calls 40→30" in line
    assert "activities first-pass 1/4→4/4" in line


def test_database_goals_are_skipped_without_a_connection(monkeypatch):
    from evals import planner_benchmark

    monkeypatch.delenv("O2C_DATABASE_URL", raising=False)
    monkeypatch.setattr(planner_benchmark, "_dotenv_value", lambda key: "")
    assert planner_benchmark.ensure_o2c_connection() is None
