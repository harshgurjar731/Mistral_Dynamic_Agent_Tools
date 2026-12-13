"""6.5 / 6.6 — the "Mistral managed" deploy target. git and the mistral CLI are
faked: these check what would run, never push or deploy anything."""

import io
import subprocess
import zipfile
from types import SimpleNamespace

import pytest

from app.remote_servers import mistral_managed as mm
from app.remote_servers import store
from app.remote_servers.providers import get_provider


def _manifest(connectors=(), agents=()):
    return SimpleNamespace(connectors=list(connectors), agents=list(agents))


def _zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("backend/worker.py", "print('hi')\n")
    return buf.getvalue()


class _Log:
    def __init__(self):
        self.text = ""

    def write(self, t):
        self.text += t

    def step(self, t):
        self.text += f"== {t}\n"


def test_bindings_and_names():
    assert mm.parse_bindings("A=one\n# c\n\nbad line\n1X=y\nB = two") == [("A", "one"), ("B", "two")]
    assert mm.app_name({}, "Order To Cash") == "order-to-cash"
    assert mm.branch_for({}, "Order To Cash") == "deploy/Order-To-Cash"


def test_deploy_command_from_template_with_bindings_and_hardening():
    config = {"github_repo": "acme/deploys", "secret_bindings": "MISTRAL_API_KEY=prod-key"}
    (label, argv), = mm.commands(config, _manifest(connectors=[object()]), "wf")
    assert argv[:3] == ["mistral", "apps", "deploy"]
    assert argv[argv.index("--repo") + 1] == "https://github.com/acme/deploys"
    assert argv[argv.index("--secret-binding") + 1] == "MISTRAL_API_KEY=prod-key"
    assert "--hardened" in argv, "connectors as the triggering user → hardened (6.6)"
    (_, plain), = mm.commands({**config, "hardened": "off"}, _manifest(connectors=[object()]), "wf")
    assert "--hardened" not in plain
    (_, none), = mm.commands(config, _manifest(), "wf")
    assert "--hardened" not in none


def test_agent_command_runs_per_sdk_agent():
    config = {"github_repo": "acme/d", "agent_command": "mistral agents deploy --agent {agent}"}
    agents = [SimpleNamespace(name="summariser", runtime="sdk"), SimpleNamespace(name="x", runtime="beta_api")]
    cmds = mm.commands(config, _manifest(agents=agents), "wf")
    assert [c[0] for c in cmds] == ["deploy workflow", "deploy agent summariser"]
    assert cmds[1][1] == ["mistral", "agents", "deploy", "--agent", "summariser"]


def test_bad_placeholder_is_reported():
    with pytest.raises(mm.ManagedDeployError, match="placeholder"):
        mm.commands({"github_repo": "a/b", "deploy_command": "mistral {nope}"}, _manifest(), "wf")


def test_deploy_pushes_then_runs_the_cli_and_never_logs_the_token(monkeypatch):
    ran = []

    def fake_run(argv, cwd, capture_output, text, timeout, env):
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, f"ok {' '.join(argv)}\n", "")

    monkeypatch.setattr(mm.subprocess, "run", fake_run)
    monkeypatch.setattr(mm.shutil, "which", lambda name: f"/usr/bin/{name}")
    log = _Log()
    mm.deploy(log, {"github_repo": "acme/d", "secret_bindings": "K=s"}, {"github_token": "ghp_SECRET"},
              "wf", _manifest(), _zip())
    assert [a[1] for a in ran[:5]] == ["init", "checkout", "add", "-c", "push"]
    assert any("x-access-token:ghp_SECRET@github.com/acme/d.git" in a for a in ran[4])
    assert ran[5][:3] == ["mistral", "apps", "deploy"]
    assert "ghp_SECRET" not in log.text and "***" in log.text
    assert "Secrets bound by name: K" in log.text


def test_cli_failure_and_missing_token(monkeypatch):
    with pytest.raises(mm.ManagedDeployError, match="token"):
        mm.push_package(_zip(), {"github_repo": "a/b"}, {}, "wf", lambda t: None, workdir=".")

    def failing(argv, **kw):
        return subprocess.CompletedProcess(argv, 0 if argv[0] == "git" else 2, "", "boom")

    monkeypatch.setattr(mm.subprocess, "run", failing)
    monkeypatch.setattr(mm.shutil, "which", lambda name: name)
    with pytest.raises(mm.ManagedDeployError, match="mistral exited with 2"):
        mm.deploy(_Log(), {"github_repo": "a/b"}, {"github_token": "t"}, "wf", _manifest(), _zip())


def test_provider_saves_without_a_url():
    provider = get_provider("mistral_managed")
    assert provider["transport"] == "mistral"
    assert {f["group"] for f in provider["fields"]} <= {"connection", "provider", "deployment"}
    config, secrets = store.normalise("mistral_managed", "workflow",
                                      {"github_repo": "acme/d"}, {"github_token": "t"})
    assert config["github_repo"] == "acme/d" and secrets["github_token"] == "t"
    assert store.display_address("mistral_managed", config) == "https://github.com/acme/d"
    with pytest.raises(store.ValidationError):
        store.normalise("mistral_managed", "workflow", {"github_repo": "nope"}, {"github_token": "t"})
