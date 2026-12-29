"""
Tool Service Configuration — loaded from environment variables.
"""

import os

from pydantic_settings import BaseSettings


#: Set below, once the settings store exists: a workspace's own value of a setting.
_workspace_attr = None
_MISSING = None


class Settings(BaseSettings):
    """Tool Service configuration."""

    def __getattribute__(self, name: str):
        # A workspace's own value (Settings page) wins for work done in that
        # workspace, so every ``settings.X`` read follows it.
        if _workspace_attr is not None and name[:1].isupper():
            own = _workspace_attr(name)
            if own is not _MISSING:
                return own
        return super().__getattribute__(name)

    # Mistral Platform
    MISTRAL_API_KEY: str = ""
    #: Where this service's own key is used. A caller's key comes with its own
    #: base URL (app/workspace_key.py).
    MISTRAL_API_BASE_URL: str = "https://api.mistral.ai"

    # Retired for synthesis — models are chosen per job in app/llm/routes.py
    # (override with ROUTE_<ROLE>_MODEL). Kept so an existing .env still loads.
    MISTRAL_CODING_MODEL: str = ""

    # ── Code synthesis ──────────────────────────────────────────────────
    # Transport retries per model call, before the route's fallback model.
    TOOL_MODEL_MAX_ATTEMPTS: int = 3
    # A rate limit (429) has its own budget: attempts per model call, the waits
    # doubling from 4 s up to this cap (or the server's Retry-After), and every
    # caller of the model paused together.
    TOOL_MODEL_RATE_LIMIT_ATTEMPTS: int = 6
    TOOL_MODEL_RATE_LIMIT_MAX_DELAY: float = 60.0
    #: A model call not answered after this many seconds is also sent to the
    #: fallback model; the first good answer is used. 0: never. Only a primary
    #: expected to be the slower one is raced, so this is how long the large
    #: model gets (it needs 140-190 s; less and the medium model takes over its jobs).
    TOOL_MODEL_HEDGE_SECONDS: int = 300
    # Generate/repair passes per job.
    TOOL_SYNTHESIS_MAX_ATTEMPTS: int = 4
    # Hard wall-clock budget per job, across every attempt. Reasoning calls are
    # slow; an attempt budget alone let one job hold a worker for many minutes.
    SYNTHESIS_WALL_CLOCK_SECONDS: int = 900
    # Concurrent synthesis jobs. Each holds a model call and a sandbox process.
    SYNTHESIS_WORKERS: int = 5
    # How long the legacy blocking POST /synthesize waits before answering 202
    # with a job id. Below the backend's 180s HTTP timeout on purpose.
    SYNTHESIZE_WAIT_SECONDS: int = 150

    # Activities must carry output_schema and worked examples. Off only while
    # callers that predate SynthesisSpec v2 are migrated.
    STRICT_ACTIVITY_SPEC: bool = True
    # G7: when an activity disagrees with one of its own examples, run an
    # independently written reference implementation to decide which is wrong.
    ORACLE_ARBITRATION: bool = True
    # When the reference implementation and the generated code agree against
    # an example, correct the example (and report it) instead of sending the
    # spec back. Worked examples are hand arithmetic by a model; code is not.
    ORACLE_AUTOCORRECT: bool = True
    # Ask for JSON answers in a JSON schema (response_format json_schema)
    # rather than free JSON, so a test plan arrives in the shape it is read in.
    # A model that refuses the schema is asked again in plain JSON mode.
    STRUCTURED_OUTPUTS: bool = True
    # Prompts registry (Mistral /v1/prompts): the alias whose version of each
    # static synthesis prompt is used, e.g. "production". Empty: the prompts
    # written in this code base are used, and the registry is never called.
    PROMPT_REGISTRY_ALIAS: str = ""
    # 5.6: build as one agent session — the model calls verify / run_cases
    # itself before handing in its module. The verifier stays the gate, and the
    # classic loop repairs from the session's code when it fails. Compare the
    # two through the metrics synthesis.agent_loop.*.
    SYNTHESIS_AGENT_LOOP: bool = True
    SYNTHESIS_AGENT_LOOP_TURNS: int = 8
    # A test for every rule an activity carries out, written before its code by
    # a model that never sees the code, and held only where an independent
    # reference implementation computes the same (app/synthesis/rule_tests.py).
    RULE_TESTS: bool = True
    # 5.7: after an HTTP tool passes the own (network-blocked) sandbox, run it
    # once more for information: "docker" = a throw-away container with the
    # network on and its imports pip-installed. Empty = off. Never fails a build.
    SYNTHESIS_LIVE_SANDBOX: str = ""
    SYNTHESIS_LIVE_SANDBOX_IMAGE: str = "python:3.12-slim"
    SYNTHESIS_LIVE_SANDBOX_TIMEOUT: int = 180

    # Tool synthesis safety
    AUTO_APPROVE_DYNAMIC_TOOLS: bool = False

    # ── Runtime ─────────────────────────────────────────────────────────
    # A labelled, LLM-written "degraded" answer when an *agent tool* fails.
    # Never applies to activities: a workflow step must fail, not be invented.
    TOOL_RUNTIME_FALLBACK: bool = False
    # Environment variables a tool may receive through ``_secrets``, and only
    # when its spec names them. Comma-separated.
    SECRETS_ALLOWLIST: str = ""
    # 5.8: bearer token for POST /mcp-server, the MCP endpoint a Mistral custom
    # connector calls (app/routes/mcp_server.py). Empty: the endpoint is off.
    # Environment only — never a runtime setting, never returned by the API.
    MCP_SERVER_TOKEN: str = ""

    # ── Sandbox ─────────────────────────────────────────────────────────
    SANDBOX_TIMEOUT_SECONDS: int = 600
    # ── Verification ladder extras (design §10.5) ───────────────────────
    # V2: a static type check (pyright, else mypy, when installed). auto | off.
    VERIFY_TYPES: str = "auto"
    # V7: random inputs the input schema allows, each held to "returns an envelope".
    VERIFY_PROPERTY_CASES: int = 8
    # V8: run the successful cases again in a new process with another hash seed.
    VERIFY_DETERMINISM_RERUN: bool = True
    # V9: a second model reviews passing code for invented data and ignored inputs.
    VERIFY_REVIEW: bool = True
    SANDBOX_MEMORY_MB: int = 5120
    # Unprivileged user the sandbox runs as when the service runs as root
    # (the Dockerfile creates it). Ignored where not applicable.
    SANDBOX_USER: str = "sandboxuser"

    # The isolated step runner (../runner, design §5) — contract v3 code is
    # tested there, never in this service's sandbox. RUNNER_URL empty: the
    # runner's files at RUNNER_HOME run in a child process (process isolation,
    # development only).
    RUNNER_URL: str = ""
    # Phase 7: an activity never runs in this process. A legacy (contract v2)
    # activity runs in the runner with no gateway and no network; one that
    # reaches a system itself (secrets, an HTTP client) must be rebuilt as v3.
    # True keeps the old in-process execution while activities are migrated.
    LEGACY_ACTIVITIES_IN_PROCESS: bool = False
    RUNNER_TOKEN: str = ""
    RUNNER_HOME: str = ""
    DYNAMIC_TOOLS_DIR: str = "dynamic_tools"

    # Database
    DATABASE_URL: str = "sqlite:////app/db/tool_service.db"

    # MCP
    MCP_SERVERS_ENABLED: bool = False
    MCP_REGISTRY_PATH: str = "db/mcp_registry.json"

    # Mistral Connector (auto-populated after first MCP connector registration)
    MISTRAL_CONNECTOR_ID: str = ""

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"

    @property
    def secrets_allowlist(self) -> set[str]:
        return {s.strip() for s in self.SECRETS_ALLOWLIST.split(",") if s.strip()}


def env_file() -> str | None:
    """The .env file settings and model routes read: ``APP_ENV_FILE``, else ``.env``.

    Empty: none. The test suite sets it empty so a developer's own ``.env`` (real
    models, a real key) never changes what the tests see.
    """
    value = os.environ.get("APP_ENV_FILE")
    return ".env" if value is None else (value or None)


settings = Settings(_env_file=env_file())

# Overrides saved from the backend's Settings page win over the environment.
from app.runtime_config import MISSING as _MISSING  # noqa: E402
from app.runtime_settings import apply_overrides, get_store  # noqa: E402

apply_overrides(settings)
_workspace_attr = get_store().workspace_attr
