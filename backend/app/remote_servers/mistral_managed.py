"""
6.5 / 6.6 — the "Mistral managed" deploy target.

Mistral runs the workflow worker itself: the deployment package is pushed to
a GitHub repository the workspace can read (Studio's GitHub connector), and
the ``mistral`` CLI asks Mistral to build and run it from there, with each
secret bound by name from the workspace's Secrets Manager instead of shipped
as a value.

    1. unpack the package into a temp folder
    2. commit it to ``branch`` of ``github_repo`` and force-push
       (the token is used for that push only and never written to the log)
    3. run the deploy command (default ``mistral apps deploy ...``)
    4. for each agent the package runs on the Agents SDK, the agent deploy
       command, if one is configured (``mistral agents deploy ...``)

6.6 hardened deployments: a workflow that uses connectors runs with
``on_behalf_of=True`` (the compiler sets it), so it resolves the triggering
user's connector credentials. Such a deployment adds the ``hardened`` part of
the command (default ``--hardened``) unless the server turns it off.

The CLI's flags are Mistral's to change and could not be verified here (no
``mistral`` CLI was available when this was built), so both commands are
templates on the server's settings, with placeholders:

    {repo} {repo_url} {branch} {name} {workflow} {bindings} {hardened} {agent}

``{bindings}`` expands to one ``--secret-binding ENV=SECRET`` per line of the
server's "Secret bindings". Status and logs are the CLI's output, kept in the
deployment log.
"""

from __future__ import annotations

import io
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import zipfile
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

DEFAULT_DEPLOY_COMMAND = ("mistral apps deploy --repo {repo_url} --branch {branch} --name {name}"
                          "{bindings}{hardened}")
DEFAULT_AGENT_COMMAND = ""
DEFAULT_HARDENED_FLAG = " --hardened"
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ManagedDeployError(RuntimeError):
    pass


def parse_bindings(text: Optional[str]) -> list[tuple[str, str]]:
    """``ENV=SECRET`` per line (``#`` comments, blanks ignored)."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        env, secret = (part.strip() for part in line.split("=", 1))
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env) and secret:
            out.append((env, secret))
    return out


def app_name(config: dict, workflow_name: str) -> str:
    name = (config.get("app_name") or "").strip() or workflow_name
    return re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:63] or "workflow"


def branch_for(config: dict, workflow_name: str) -> str:
    branch = (config.get("branch") or "").strip()
    return branch or f"deploy/{re.sub(r'[^A-Za-z0-9._-]+', '-', workflow_name)}"


def hardened(config: dict, manifest: Any) -> bool:
    """6.6: connectors used as the triggering user need a hardened deployment."""
    if str(config.get("hardened") or "auto") == "off":
        return False
    if str(config.get("hardened") or "auto") == "on":
        return True
    return bool(getattr(manifest, "connectors", None))


def render(template: str, **values: str) -> list[str]:
    """A command template filled in and split into argv (values are quoted)."""
    quoted = {k: (v if k in ("bindings", "hardened") else shlex.quote(v)) for k, v in values.items()}
    try:
        command = template.format(**quoted)
    except (KeyError, IndexError) as e:
        raise ManagedDeployError(f"Unknown placeholder {e} in the command template") from e
    return shlex.split(command)


def commands(config: dict, manifest: Any, workflow_name: str) -> list[tuple[str, list[str]]]:
    """``(label, argv)`` for the deploy command, then one per SDK agent."""
    repo = (config.get("github_repo") or "").strip()
    bindings = "".join(f" --secret-binding {shlex.quote(f'{e}={s}')}"
                       for e, s in parse_bindings(config.get("secret_bindings")))
    values = {
        "repo": repo, "repo_url": f"https://github.com/{repo}", "branch": branch_for(config, workflow_name),
        "name": app_name(config, workflow_name), "workflow": workflow_name, "bindings": bindings,
        "hardened": (config.get("hardened_flag") or DEFAULT_HARDENED_FLAG)
        if hardened(config, manifest) else "",
    }
    out = [("deploy workflow", render(config.get("deploy_command") or DEFAULT_DEPLOY_COMMAND,
                                      agent="", **values))]
    agent_template = (config.get("agent_command") or DEFAULT_AGENT_COMMAND).strip()
    if agent_template:
        for agent in getattr(manifest, "agents", None) or []:
            if getattr(agent, "runtime", "beta_api") == "sdk":
                out.append((f"deploy agent {agent.name}",
                            render(agent_template, agent=agent.name, **values)))
    return out


def _mask(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _run(argv: list[str], *, cwd: str, write: Callable[[str], None], secret: str = "",
         timeout: int = 900, env: Optional[dict] = None) -> None:
    shown = _mask(" ".join(shlex.quote(a) for a in argv), secret)
    write(f"$ {shown}\n")
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              env=env)
    except FileNotFoundError as e:
        raise ManagedDeployError(f"'{argv[0]}' is not installed on the backend host") from e
    except subprocess.TimeoutExpired as e:
        raise ManagedDeployError(f"'{argv[0]}' did not finish within {timeout}s") from e
    output = _mask((proc.stdout or "") + (proc.stderr or ""), secret)
    if output.strip():
        write(output[-8000:] + ("\n" if not output.endswith("\n") else ""))
    if proc.returncode != 0:
        raise ManagedDeployError(f"{argv[0]} exited with {proc.returncode}")


def push_package(zip_bytes: bytes, config: dict, secrets: dict, workflow_name: str,
                 write: Callable[[str], None], *, workdir: str) -> str:
    """Commit the unpacked package to the deploy branch and force-push it. Returns the branch."""
    repo = (config.get("github_repo") or "").strip()
    token = (secrets.get("github_token") or "").strip()
    if not _REPO_RE.match(repo):
        raise ManagedDeployError("GitHub repository must be owner/name")
    if not token:
        raise ManagedDeployError("A GitHub token with push access to the repository is required")
    if not shutil.which("git"):
        raise ManagedDeployError("git is not installed on the backend host")
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        archive.extractall(workdir)
    branch = branch_for(config, workflow_name)
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    author = ["-c", "user.name=Workflow deploy", "-c", "user.email=deploy@localhost"]
    remote = f"https://x-access-token:{token}@github.com/{repo}.git"
    _run(["git", "init", "-q"], cwd=workdir, write=write, env=env)
    _run(["git", "checkout", "-q", "-B", branch], cwd=workdir, write=write, env=env)
    _run(["git", "add", "-A"], cwd=workdir, write=write, env=env)
    _run(["git", *author, "commit", "-q", "-m", f"Deploy {workflow_name}"], cwd=workdir,
         write=write, env=env)
    _run(["git", "push", "-q", "-f", remote, f"{branch}:{branch}"], cwd=workdir, write=write,
         secret=token, env=env)
    write(f"Pushed to github.com/{repo} branch {branch}\n")
    return branch


def deploy(log: Any, config: dict, secrets: dict, workflow_name: str, manifest: Any,
           zip_bytes: bytes) -> None:
    """Run a managed deployment, writing to ``log`` (``write`` / ``step``)."""
    workdir = tempfile.mkdtemp(prefix="managed_")
    try:
        log.step("Pushing the package to GitHub")
        push_package(zip_bytes, config, secrets, workflow_name, log.write, workdir=workdir)
        if hardened(config, manifest):
            log.write("Hardened deployment: the workflow uses connectors as the triggering user "
                      "(on_behalf_of)\n")
        cli_env = {**os.environ}
        if secrets.get("mistral_api_key"):
            cli_env["MISTRAL_API_KEY"] = secrets["mistral_api_key"]
        for label, argv in commands(config, manifest, workflow_name):
            log.step(f"Mistral: {label}")
            _run(argv, cwd=workdir, write=log.write, env=cli_env,
                 secret=secrets.get("mistral_api_key") or "")
        bound = [env for env, _ in parse_bindings(config.get("secret_bindings"))]
        if bound:
            log.write(f"Secrets bound by name: {', '.join(bound)}\n")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def check(config: dict, secrets: dict, report: Any) -> None:
    """Diagnostics for the server page: CLI and git present, repository reachable."""
    import httpx

    cli = (shlex.split(config.get("deploy_command") or DEFAULT_DEPLOY_COMMAND) or ["mistral"])[0]
    report.add("cli", "Mistral CLI", "pass" if shutil.which(cli) else "fail",
               f"{cli} found" if shutil.which(cli) else f"'{cli}' is not installed on the backend host")
    report.add("git", "git", "pass" if shutil.which("git") else "fail",
               "git found" if shutil.which("git") else "git is not installed on the backend host")
    repo = (config.get("github_repo") or "").strip()
    token = (secrets.get("github_token") or "").strip()
    if not _REPO_RE.match(repo):
        report.add("repo", "GitHub repository", "fail", "Set it as owner/name")
        return
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(f"https://api.github.com/repos/{repo}",
                                        headers={"Authorization": f"Bearer {token}",
                                                 "Accept": "application/vnd.github+json"})
    except httpx.HTTPError as e:
        report.add("repo", "GitHub repository", "fail", f"GitHub unreachable: {e}")
        return
    if response.status_code != 200:
        report.add("repo", "GitHub repository", "fail",
                   f"GitHub answered {response.status_code} for {repo}")
        return
    can_push = bool((response.json().get("permissions") or {}).get("push"))
    report.add("repo", "GitHub repository", "pass" if can_push else "warn",
               f"{repo} reachable" + ("" if can_push else " — the token cannot push to it"))
