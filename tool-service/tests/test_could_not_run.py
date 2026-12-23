"""When the runner returns no result, the error says why: "could not run"
alone left five Receive-and-verify activities failing the same unexplained way."""

from types import SimpleNamespace

import pytest
from app.services import execution_service
from app.synthesis import runner_client


@pytest.mark.parametrize("outcome, kind, says", [
    ({"phase": "timeout", "ok": False, "hung_case": "run"}, "timeout", "did not finish within"),
    ({"phase": "runner", "ok": False, "error": "The runner cannot use 'gvisor' isolation: runsc missing"},
     "runner_unavailable", "cannot use 'gvisor'"),
    ({"phase": "import", "ok": False, "error": "ModuleNotFoundError: No module named 'pandas'"},
     "runtime_crash", "No module named 'pandas'"),
])
def test_the_reason_is_in_the_message(monkeypatch, outcome, kind, says):
    monkeypatch.setattr(runner_client, "run", lambda payload: outcome)
    record = SimpleNamespace(name="derive_flags", source_code="def run(inputs, ports): ...",
                             purpose="activity", version_no=3, output_schema_json=None,
                             input_schema_json=None)
    spec = SimpleNamespace(grant={})
    out = execution_service._execute_ported(record, spec, {"x": 1}, None)
    result = out["result"]
    assert result["error_type"] == kind
    assert result["message"].startswith("derive_flags could not run: ") and says in result["message"]


def test_an_unreachable_runner_is_the_platform_not_the_code(monkeypatch):
    def down(payload):
        raise ConnectionError("connection refused")

    monkeypatch.setattr(runner_client, "run", down)
    record = SimpleNamespace(name="derive_flags", source_code="def run(inputs, ports): ...",
                             purpose="activity", version_no=3, output_schema_json=None,
                             input_schema_json=None)
    out = execution_service._execute_ported(record, SimpleNamespace(grant={}), {"x": 1}, None)
    assert out["result"]["error_type"] == "runner_unavailable"
