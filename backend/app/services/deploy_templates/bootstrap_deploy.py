"""
bootstrap_deploy.py — Set up this workflow on the target Mistral workspace.
Runs before the worker on every start (the Docker image and run.sh both do
this); safe to repeat — connectors and agents are matched by name, and the
knowledge graph is loaded once.

In order:
  1. connectors — found by name; a custom one missing on the target is
     created; credentials from .env are stored; each is activated. One that
     still needs an OAuth sign-in prints its authorization link.
  2. agents — created if missing, with their connectors attached by name;
     an agent the platform runs on the Agents SDK runtime (or with another
     model provider) gets the same choice recorded here (agent_definitions).
  3. rules — the platform's rules and the agents' selections (seed/rules.json),
     re-keyed to the agents' ids here, so they are held to the same rules.
  4. knowledge — the agents' graph and domain knowledge (seed/knowledge.json),
     loaded into this deployment's Neo4j and database.
  5. databases — the user's database connections and the workflow's database
     query activities (seed/databases.json); each connection's URL is read
     from .env under its name, and each is checked — an unreachable one is
     reported, not fatal (the steps on it fail until it is reachable).
  6. API connections — the gateway connections and operations the api and
     action steps and v3 code call (seed/gateway.json); each credential is
     read from .env under its vault name.

The tool and activity code needs no provisioning: it is bundled into this
backend (app/bundled_tools/) and runs in the runner shipped next to it
(backend/runner/), not in the worker's own process.

Reads its settings from the environment, or from .env here or one level up.
"""

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def fail(message: str) -> None:
    # The deploy flow watches the worker's log for this marker.
    print(f"Bootstrap failed: {message}", flush=True)
    sys.exit(1)


try:
    from dotenv import load_dotenv

    for env_file in (HERE / ".env", HERE.parent / ".env"):
        if env_file.exists():
            load_dotenv(env_file, override=False)
except ImportError:
    pass


def env(key: str) -> str:
    return os.environ.get(key, "").strip().strip("\"'") if key else ""


MISTRAL_API_KEY = env("MISTRAL_API_KEY")
if not MISTRAL_API_KEY or MISTRAL_API_KEY == "your_mistral_api_key_here":
    fail("MISTRAL_API_KEY is not set — put it in .env")

MANIFEST_PATH = HERE / "deploy_manifest.json"
if not MANIFEST_PATH.exists():
    fail(f"{MANIFEST_PATH.name} not found next to this script")
manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

import httpx

http = httpx.Client(
    # The Mistral environment the key belongs to (SERVER_URL in .env).
    base_url=(env("SERVER_URL") or "https://api.mistral.ai").rstrip("/"),
    headers={"Authorization": f"Bearer {MISTRAL_API_KEY}"},
    timeout=60.0,
)

#: Scope the deployment's connector credentials and activation live at.
SCOPE = "workspace"


def api(method: str, path: str, what: str, **kwargs):
    resp = http.request(method, path, **kwargs)
    if resp.status_code == 401:
        fail("MISTRAL_API_KEY was rejected (401)")
    if resp.status_code >= 400:
        raise RuntimeError(f"{what} returned {resp.status_code}: {resp.text[:300]}")
    return resp.json() if resp.content else None


def items(payload) -> list:
    if isinstance(payload, list):
        return payload
    for key in ("data", "items", "connectors"):
        if isinstance(payload, dict) and isinstance(payload.get(key), list):
            return payload[key]
    return []


# ── 1. Connectors ────────────────────────────────────────────────────────


def setup_connectors() -> dict[str, str]:
    """Name → id on this workspace, for every connector the workflow uses."""
    wanted = manifest.get("connectors", [])
    if not wanted:
        return {}
    existing = {c.get("name"): c for c in items(api("GET", "/v1/connectors", "listing connectors",
                                                     params={"page_size": 200}))}
    ids: dict[str, str] = {}
    problems: list[str] = []
    for spec in wanted:
        name = spec["connector_name"]
        keys = spec.get("env_keys") or {}
        connector = existing.get(name)
        if connector:
            print(f"  [reuse]  connector '{name}' -> {connector.get('id')}")
        elif spec.get("is_directory"):
            problems.append(f"'{name}' is a directory connector — install it from Studio on this "
                            "workspace, then restart")
            continue
        elif not spec.get("server"):
            problems.append(f"'{name}' has no server URL to create it with")
            continue
        else:
            body = {"name": name, "description": spec.get("description") or name,
                    "server": spec["server"]}
            if env(keys.get("client_id", "")) and env(keys.get("client_secret", "")):
                body["auth_data"] = {"client_id": env(keys["client_id"]),
                                     "client_secret": env(keys["client_secret"])}
            connector = api("POST", "/v1/connectors", f"creating connector '{name}'", json=body)
            print(f"  [create] connector '{name}' -> {connector.get('id')}")
        cid = connector.get("id")
        ids[name] = cid

        token = env(keys.get("token", ""))
        if token:
            api("POST", f"/v1/connectors/{cid}/{SCOPE}/credentials", f"storing credentials for '{name}'",
                json={"name": spec.get("credentials_name") or "default",
                      "credentials": {"bearer_token": token}, "is_default": True})
            print(f"           credentials stored ({spec.get('credentials_name') or 'default'})")
        try:
            api("POST", f"/v1/connectors/{cid}/{SCOPE}/activate", f"activating '{name}'", json={})
        except RuntimeError as e:
            print(f"           WARNING: could not activate: {e}")

        fresh = api("GET", f"/v1/connectors/{cid}", f"reading '{name}'") or {}
        if spec.get("auth") != "none" and not fresh.get("is_authenticated"):
            if spec.get("auth") == "oauth2":
                params = {"credentials_name": spec["credentials_name"]} if spec.get("credentials_name") else None
                link = (api("GET", f"/v1/connectors/{cid}/auth_url", f"auth link for '{name}'",
                            params=params) or {}).get("auth_url")
                print(f"  ACTION   '{name}' needs a sign-in — open this link once: {link}")
            else:
                print(f"  ACTION   '{name}' has no credentials — set {keys.get('token')} in .env and restart")
    if problems:
        fail("; ".join(problems))
    return ids


# ── 2. Agents ────────────────────────────────────────────────────────────


def existing_agents() -> dict[str, str]:
    """name → id, for every agent already on this workspace."""
    found: dict[str, str] = {}
    token = None
    # Cursor listing: the page-numbered GET /v1/agents is deprecated.
    for _ in range(100):
        params = {"page_size": 100, **({"page_token": token} if token else {})}
        data = api("GET", "/v1/agents/pages", "listing agents", params=params)
        found.update({a["name"]: a["id"] for a in items(data) if a.get("name") and a.get("id")})
        token = data.get("next_page_token") if isinstance(data, dict) else None
        if not token:
            break
    return found


def provision_agents(connector_ids: dict[str, str]) -> dict[str, str]:
    """Source agent id → id on this workspace."""
    agents = manifest.get("agents", [])
    if not agents:
        print("  none")
        return {}
    existing = existing_agents()
    mapping: dict[str, str] = {}
    for spec in agents:
        name = spec["name"]
        if (spec.get("provider") or "mistral") != "mistral":
            # Mistral hosts Mistral models only: an agent on another provider's
            # model is kept as a local definition and runs here.
            local_id = design_external(spec)
            if local_id:
                mapping[spec["source_agent_id"]] = local_id
            continue
        if name in existing:
            print(f"  [reuse]  agent '{name}' -> {existing[name]}")
            mapping[spec["source_agent_id"]] = existing[name]
            continue
        tools = list(spec.get("tool_defs") or [])
        for c in spec.get("connectors") or []:
            cid = connector_ids.get(c.get("connector_name"))
            if cid:
                tool = {"type": "connector", "connector_id": cid}
                if c.get("tool_configuration"):
                    tool["tool_configuration"] = c["tool_configuration"]
                tools.append(tool)
        body = {"model": spec["model"], "name": name, "instructions": spec["instructions"]}
        if spec.get("description"):
            body["description"] = spec["description"]
        if spec.get("tier"):
            body["metadata"] = {"tier": spec["tier"]}
        if tools:
            body["tools"] = tools
        created = api("POST", "/v1/agents", f"creating agent '{name}'", json=body)
        print(f"  [create] agent '{name}' -> {created.get('id')}")
        mapping[spec["source_agent_id"]] = created.get("id")
    return mapping


def install_model_providers() -> None:
    """The connections to other model providers the agents use, with the keys in .env."""
    wanted = manifest.get("model_providers") or []
    if not wanted:
        return
    from app.db_setup import prepare_database
    from app.model_providers import store

    prepare_database(seed_rules=False)
    for p in wanted:
        key = env(p["env_key"])
        if p.get("needs_key") and not key:
            print(f"  WARNING: {p['env_key']} is empty in .env; agents on {p['name']} models will fail")
            continue
        try:
            store.install(p["slug"], kind=p["kind"], name=p["name"], base_url=p["base_url"],
                          models=p["models"], key=key)
            print(f"  [models] {p['name']} connected"
                  + (" (as this VM's Google service account)" if p["kind"] == "vertex" else ""))
        except Exception as e:  # noqa: BLE001 — the other agents still run
            print(f"  WARNING: {p['name']} could not be connected ({type(e).__name__}: {e})")


def design_external(spec: dict) -> str | None:
    """A local definition (agents_runtime.definitions) for an agent on another
    provider's model; returns its local id, or None when it cannot be stored."""
    try:
        from app.agents_runtime import definitions
        from app.db_setup import prepare_database

        prepare_database(seed_rules=False)
        _provider, _, model = str(spec.get("model") or "").partition(":")
        row = definitions.create_design(
            spec["name"], model=model or spec.get("model") or "", provider=spec.get("provider") or "openai",
            runtime="sdk", origin="package", description=spec.get("description") or "",
            spec={"instructions": spec.get("instructions") or "",
                  "tools": list(spec.get("tool_defs") or [])})
        print(f"  [local]  agent '{spec['name']}' -> {row['local_id']} "
              f"({spec.get('provider')})")
        return row["local_id"]
    except Exception as e:  # noqa: BLE001
        print(f"  WARNING: agent '{spec.get('name')}' could not be stored ({type(e).__name__}: {e}); "
              "its steps will fail")
        return None


def record_runtimes(agent_ids: dict[str, str]) -> None:
    """Record the runtime and provider of every agent that does not run Mistral-hosted.

    Agents without a row run Mistral-hosted (beta_api), as on the platform,
    so only the others need one. A failure here leaves the agent Mistral-hosted.
    """
    # Agents on another provider were stored by design_external already.
    moved = [a for a in manifest.get("agents", [])
             if (a.get("runtime") or "beta_api") != "beta_api" and (a.get("provider") or "mistral") == "mistral"]
    if not moved:
        return
    try:
        from app.agents_runtime import definitions
        from app.db_setup import prepare_database

        prepare_database(seed_rules=False)
        for spec in moved:
            agent_id = agent_ids.get(spec["source_agent_id"])
            if not agent_id:
                continue
            definitions.record(agent_id, spec["name"], model=spec.get("model") or "", origin="package",
                               runtime=spec.get("runtime") or "beta_api",
                               provider=spec.get("provider") or "mistral")
            print(f"  [runtime] agent '{spec['name']}' -> {spec.get('runtime')} ({spec.get('provider')})")
    except Exception as e:  # noqa: BLE001 — the agents still run, Mistral-hosted
        print(f"  WARNING: agent runtimes not recorded ({type(e).__name__}: {e}); "
              "those agents run Mistral-hosted")


# ── 3. Rules and knowledge ───────────────────────────────────────────────


def load_rules(agent_ids: dict[str, str]) -> None:
    seed = HERE / "seed" / "rules.json"
    if not seed.exists():
        return
    from app.services import deploy_knowledge

    print("Rules:")
    print(f"  {deploy_knowledge.import_rules(json.loads(seed.read_text(encoding='utf-8')), agent_ids)}")


def load_knowledge(agent_ids: dict[str, str]) -> None:
    seed = HERE / "seed" / "knowledge.json"
    if not seed.exists():
        return
    from app.services import deploy_knowledge

    print("Knowledge:")
    data = json.loads(seed.read_text(encoding="utf-8"))
    print(f"  {deploy_knowledge.import_knowledge(data, agent_ids)}")


def load_databases() -> None:
    seed = HERE / "seed" / "databases.json"
    if not seed.exists():
        return
    from app.db_connections import portable

    print("Databases:")
    for line in portable.import_seed(json.loads(seed.read_text(encoding="utf-8"))):
        print(f"  {line}")


def load_gateway() -> None:
    """API connections and operations (seed/gateway.json); secrets come from .env."""
    seed = HERE / "seed" / "gateway.json"
    if not seed.exists():
        return
    from app.gateway import portable

    print("API connections:")
    for line in portable.import_seed(json.loads(seed.read_text(encoding="utf-8"))):
        print(f"  {line}")


def main() -> None:
    name = manifest["workflow_name"]
    print(f"Bootstrapping '{name}' — queue {env('DEPLOYMENT_NAME') or '(DEPLOYMENT_NAME unset)'}")
    if manifest.get("connectors"):
        print("Connectors:")
    connector_ids = setup_connectors()
    print("Agents:")
    install_model_providers()
    agent_ids = provision_agents(connector_ids)
    record_runtimes(agent_ids)
    load_rules(agent_ids)
    load_knowledge(agent_ids)
    load_databases()
    load_gateway()
    tools = manifest.get("dynamic_tools", [])
    if tools:
        print(f"Bundled code: {', '.join(t['name'] for t in tools)}")
    print("Bootstrap complete.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (httpx.HTTPError, RuntimeError) as e:
        fail(str(e))
