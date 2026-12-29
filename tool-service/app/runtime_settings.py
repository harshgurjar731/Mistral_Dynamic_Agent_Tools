"""
The Tool Service's settings as the backend's Settings page shows them.

Values are persisted to ``db/runtime_settings.json`` (the ``tool-db`` volume),
so a change survives a container rebuild, and every worker process picks up a
change within a couple of seconds. ``used_in`` says where each value is read
and ``impact`` what it changes for a user — keep both current.
"""

from __future__ import annotations

import os
from typing import Any, Optional

from app.runtime_config import Section, SettingDef, SettingsStore

#: ``category`` is the page of Settings a section is on (see the backend's
#: app_settings/registry.py, whose sections share those pages).
SECTIONS = [
    Section("ts_model_routes", "Writing and checking code",
            "The models that write, repair and check the code of every tool and activity.",
            "route", "models"),
    Section("ts_model_calls", "Model calls while building code",
            "When a second model is asked as well, and how failed calls are retried.",
            "refresh", "performance"),
    Section("ts_synthesis", "Building tools",
            "Approval, attempts and time allowed when a tool or activity is built.",
            "wrench", "tools"),
    Section("ts_checks", "Checking generated code",
            "The checks code must pass besides its own tests.", "shield", "tools"),
    Section("ts_runtime", "Running tools",
            "Time, memory and secrets a tool gets when it runs.", "box", "tools"),
]

_EFFORT_LABELS = (
    ("high", "High — reasoning on"),
    ("none", "None — reasoning off"),
    ("omit", "Omit — do not send the parameter"),
)
_BUILD = ("Tool & activity synthesis",)

DEFS: list[SettingDef] = [
    # ── ts_synthesis ──
    SettingDef("AUTO_APPROVE_DYNAMIC_TOOLS", "ts_synthesis", "Auto-approve new tools",
               "Activate synthesised tools as soon as they pass verification. Off: each new tool "
               "waits for approval on the Tools page.", type="bool",
               impact=("Tools page — pending approvals", "Agents using new tools"),
               used_in=("app/synthesis/layers/finalize.py",)),
    SettingDef("TOOL_SYNTHESIS_MAX_ATTEMPTS", "ts_synthesis", "Generate / repair passes",
               "How many times a candidate is generated or repaired before the job is reported "
               "as failed. More passes succeed more often but take longer.",
               type="int", minimum=1, maximum=20, unit="passes",
               impact=_BUILD + ("Workflow planning (missing tools)",),
               used_in=("app/synthesis/layers/build.py",)),
    SettingDef("SYNTHESIS_WALL_CLOCK_SECONDS", "ts_synthesis", "Job time budget",
               "Hard wall-clock limit for one synthesis job across all its attempts, so a slow "
               "reasoning model cannot hold a worker indefinitely.",
               type="int", minimum=60, maximum=7200, unit="seconds",
               impact=_BUILD, used_in=("app/synthesis/pipeline.py",)),
    SettingDef("SYNTHESIS_WORKERS", "ts_synthesis", "Concurrent synthesis jobs",
               "Jobs built at once. Each holds a model call and a sandbox process.",
               type="int", minimum=1, maximum=16, apply="restart", unit="jobs",
               impact=_BUILD + ("Tool Service load",), used_in=("app/synthesis/jobs.py",)),
    SettingDef("SYNTHESIZE_WAIT_SECONDS", "ts_synthesis", "Blocking request wait",
               "How long the legacy blocking /synthesize call waits before answering with a "
               "job id to poll. Keep below the backend's 180 s HTTP timeout.",
               type="int", minimum=1, maximum=170, unit="seconds",
               impact=_BUILD, used_in=("app/routes/synthesis.py",),
               advanced=True),
    SettingDef("STRICT_ACTIVITY_SPEC", "ts_synthesis", "Strict activity specs",
               "Require every activity spec to carry an output schema and worked examples. "
               "Turn off only while migrating older callers.", type="bool",
               impact=("Activity synthesis",), used_in=("app/synthesis/layers/intake.py",),
               advanced=True),
    SettingDef("ORACLE_ARBITRATION", "ts_synthesis", "Oracle arbitration",
               "When generated code disagrees with one of its own worked examples, write an "
               "independent reference implementation to decide which of the two is wrong.",
               type="bool", impact=("Activity synthesis accuracy",),
               used_in=("app/synthesis/layers/build.py",),
               advanced=True),
    SettingDef("ORACLE_AUTOCORRECT", "ts_synthesis", "Oracle auto-correct",
               "When the reference implementation and the code agree against an example, "
               "correct the example (and report it) instead of failing the spec.",
               type="bool", impact=("Activity synthesis accuracy",),
               used_in=("app/synthesis/layers/build.py",),
               advanced=True),
    SettingDef("STRUCTURED_OUTPUTS", "ts_synthesis", "Schema-checked JSON answers",
               "Ask the model for the test plan in a JSON schema built from the tool's own "
               "inputs, so every generated case has the right shape. Off: plain JSON mode, "
               "and cases that break the schema are dropped afterwards.",
               type="bool", impact=_BUILD,
               used_in=("app/llm/client.py — complete_json", "app/synthesis/layers/planning.py"),
               advanced=True),
    SettingDef("PROMPT_REGISTRY_ALIAS", "ts_synthesis", "Prompts registry alias",
               "Take the test-plan, reference-implementation and shared code-writing prompts "
               "from Mistral's prompts registry, at this alias (for example production or "
               "staging), so they can be changed and rolled back without a deploy. Empty: the "
               "prompts built into the Tool Service. A prompt missing from the registry, or a "
               "registry that cannot be reached, falls back to the built-in text.",
               type="string", impact=_BUILD,
               used_in=("app/prompt_registry.py", "app/synthesis/layers/planning.py",
                        "app/synthesis/layers/build.py", "app/synthesis/prompts/common.py"),
               advanced=True),
    SettingDef("SYNTHESIS_AGENT_LOOP", "ts_synthesis", "Agent build session",
               "Build each tool as one agent session: the model gets verify and run_cases tools "
               "and tests its own module before handing it in. The verifier stays the gate, and "
               "the usual repair loop carries on from the session's code when it fails. "
               "Compare the two with the synthesis.agent_loop.* metrics.",
               type="bool", impact=_BUILD,
               used_in=("app/synthesis/agent_loop.py", "app/synthesis/layers/build.py"),
               advanced=True),
    SettingDef("RULE_TESTS", "ts_synthesis", "Test every rule",
               "Before an activity's code is written, a model that never sees the code writes a test "
               "for every rule, formula, limit and exception the activity carries out. A test counts "
               "only when an independent program computes the same answer. Rules with no such test "
               "are reported by name. Costs two or three model calls per activity.",
               type="bool", impact=_BUILD,
               used_in=("app/synthesis/rule_tests.py",)),
    SettingDef("SYNTHESIS_AGENT_LOOP_TURNS", "ts_synthesis", "Agent session turns",
               "Model turns one agent build session may take (each may call verify or "
               "run_cases) before it must hand in its module.",
               type="int", minimum=2, maximum=30, unit="turns", impact=_BUILD,
               used_in=("app/synthesis/agent_loop.py",),
               advanced=True),

    # ── ts_checks ──
    SettingDef("VERIFY_TYPES", "ts_checks", "Type-check generated code",
               "Check each candidate with a static type checker (pyright, else mypy) and send type "
               "errors back for repair. Skipped when neither is installed.",
               type="enum", options=("auto", "off"),
               option_labels=(("auto", "On — when a checker is installed"), ("off", "Off")),
               impact=_BUILD, used_in=("app/synthesis/verifiers.py — type_problems",)),
    SettingDef("VERIFY_REVIEW", "ts_checks", "Second-model code review",
               "A second model reads code that passed its tests, looking for invented data, "
               "hard-coded answers and inputs it ignores; what it finds is sent back for repair. "
               "Costs one more model call per tool or activity.",
               type="bool", impact=_BUILD, used_in=("app/synthesis/verifiers.py — review",)),
    SettingDef("VERIFY_PROPERTY_CASES", "ts_checks", "Random input checks",
               "Random inputs the activity's input schema allows, each run against passing code; "
               "every one must return a well-formed result rather than crash (0 = off).",
               type="int", minimum=0, maximum=50, unit="cases", impact=_BUILD,
               used_in=("app/synthesis/profiles/base.py", "app/synthesis/verifiers.py")),
    SettingDef("VERIFY_DETERMINISM_RERUN", "ts_checks", "Check results repeat",
               "Run the passing cases again in a new process and reject code whose results differ "
               "(for example, code that depends on set order or the clock).",
               type="bool", impact=_BUILD, used_in=("app/synthesis/verifiers.py",)),
    SettingDef("SYNTHESIS_LIVE_SANDBOX", "ts_checks", "Live run of HTTP tools",
               "After an HTTP tool passes the network-blocked sandbox, run it once more in a "
               "throw-away Docker container with the network on and its libraries installed, "
               "and add the outcome to the build report. Advisory: it never fails a build and "
               "gets no credentials. Empty: off; docker: on (needs Docker on the host).",
               type="string", impact=_BUILD,
               used_in=("app/synthesis/live_sandbox.py", "app/synthesis/pipeline.py"),
               advanced=True),
    SettingDef("SYNTHESIS_LIVE_SANDBOX_IMAGE", "ts_checks", "Live run image",
               "The container image the live run uses (it needs python and pip).",
               type="string", impact=_BUILD, used_in=("app/synthesis/live_sandbox.py",),
               advanced=True),
    SettingDef("SYNTHESIS_LIVE_SANDBOX_TIMEOUT", "ts_checks", "Live run time limit",
               "Seconds one live run may take, installing its libraries included.",
               type="int", minimum=30, maximum=1800, unit="seconds", impact=_BUILD,
               used_in=("app/synthesis/live_sandbox.py",),
               advanced=True),

    # ── ts_runtime ──
    SettingDef("TOOL_RUNTIME_FALLBACK", "ts_runtime", "LLM fallback for failed tools",
               "When an agent tool fails at runtime, return a clearly labelled, model-written "
               "degraded answer instead of an error. Never applies to workflow activities.",
               type="bool", impact=("Agent tool calls",),
               used_in=("app/synthesis/profiles/tool.py", "app/services/llm_fallback.py")),
    SettingDef("SANDBOX_TIMEOUT_SECONDS", "ts_runtime", "Sandbox timeout",
               "Longest one tool execution may run before it is killed.",
               type="int", minimum=1, maximum=600, unit="seconds",
               impact=("Tool execution", "Synthesis tests"), used_in=("app/synthesis/sandbox.py",)),
    SettingDef("SANDBOX_MEMORY_MB", "ts_runtime", "Sandbox memory",
               "Memory limit for one tool execution.",
               type="int", minimum=64, maximum=8192, unit="MB",
               impact=("Tool execution", "Synthesis tests"), used_in=("app/synthesis/sandbox.py",)),
    SettingDef("SECRETS_ALLOWLIST", "ts_runtime", "Secrets allow-list",
               "Comma-separated environment variables a tool may receive — only when its spec "
               "names them.", type="string",
               impact=("Tools that call external APIs",),
               used_in=("app/services/execution_service.py", "app/routes/management.py")),
    SettingDef("SANDBOX_USER", "ts_runtime", "Sandbox user",
               "Unprivileged user code runs as. Created by the Dockerfile.",
               type="string", apply="restart", editable=False,
               impact=("Tool execution security",), used_in=("app/synthesis/sandbox.py",),
               advanced=True),
    SettingDef("RUNNER_URL", "ts_runtime", "Runner service",
               "Where contract v3 code is tested (runner/service/main.py). Empty: the runner's files "
               "run in a child process of this service (process isolation, for development only).",
               type="string", impact=("Activity synthesis tests",),
               used_in=("app/synthesis/runner_client.py",),
               advanced=True),
    SettingDef("LEGACY_ACTIVITIES_IN_PROCESS", "ts_runtime", "Run old activities in this service",
               "Old-style (contract v2) activities run in this service's sandbox, as before, instead "
               "of in the runner with no network. Turn on while activities that call an API or use a "
               "secret themselves are rebuilt as v3, and turn on the backend's setting of the same "
               "name too.", type="bool",
               impact=("Workflow activities built before contract v3",),
               used_in=("app/services/execution_service.py",),
               advanced=True),
    SettingDef("MCP_SERVER_TOKEN", "ts_runtime", "MCP server token",
               "Kept in tool-service/.env only, never sent to the browser. Set: approved tools are "
               "also offered over MCP, to callers that send it. Must equal the backend's "
               "TOOL_SERVICE_MCP_TOKEN.",
               type="secret", apply="restart", editable=False,
               impact=("Tool Service as a connector",), used_in=("app/routes/mcp_server.py",),
               advanced=True),
    SettingDef("RUNNER_TOKEN", "ts_runtime", "Runner token",
               "Kept in tool-service/.env only, never sent to the browser. Must match the runner's.",
               type="secret", apply="restart", editable=False, impact=("Activity synthesis tests",),
               used_in=("app/synthesis/runner_client.py",),
               advanced=True),
    SettingDef("RUNNER_HOME", "ts_runtime", "Runner files",
               "Where the runner's files are when no runner service is set (default: ../runner).",
               type="string", apply="restart", editable=False, impact=("Activity synthesis tests",),
               used_in=("app/synthesis/runner_client.py — home",),
               advanced=True),
    SettingDef("DYNAMIC_TOOLS_DIR", "ts_runtime", "Dynamic tools directory",
               "Where generated tool modules are stored.", type="string", apply="restart",
               editable=False, impact=("Tool storage",), used_in=("app/synthesis/registry.py",),
               advanced=True),
    SettingDef("DATABASE_URL", "ts_runtime", "Database URL", "Set in tool-service/.env.",
               type="string", apply="restart", editable=False, impact=("Tool storage",),
               used_in=("app/database.py",),
               advanced=True),
    SettingDef("MISTRAL_API_KEY", "ts_runtime", "Mistral API key",
               "Kept in tool-service/.env only, never sent to the browser.",
               type="secret", apply="restart", editable=False, impact=_BUILD,
               used_in=("app/llm/client.py", "app/services/mcp_publisher.py"),
               advanced=True),
    SettingDef("MISTRAL_API_BASE_URL", "ts_runtime", "Mistral API base URL",
               "Where this service's own key is used. Calls made for a workspace go to that "
               "workspace's base URL, which the backend sends with its key.",
               type="string", apply="restart", editable=False, impact=_BUILD,
               used_in=("app/workspace_key.py", "app/llm/client.py"),
               advanced=True),

    # ── ts_model_calls ──
    SettingDef("TOOL_MODEL_HEDGE_SECONDS", "ts_model_calls", "Model call hedge",
               "When a model has not answered after this long, the route's fallback model is "
               "asked as well and the first good answer is used. A model that keeps losing is "
               "skipped for 15 minutes. 0 turns it off.",
               type="int", minimum=0, maximum=600, unit="seconds",
               impact=_BUILD, used_in=("app/llm/client.py — complete", "app/llm/speed.py")),
    SettingDef("TOOL_MODEL_MAX_ATTEMPTS", "ts_model_calls", "Model call attempts",
               "Retries of one model call on a transport error before the route's fallback "
               "model is tried.", type="int", minimum=1, maximum=10, unit="attempts",
               impact=_BUILD, used_in=("app/llm/client.py — complete",)),
    SettingDef("TOOL_MODEL_RATE_LIMIT_ATTEMPTS", "ts_model_calls", "Attempts after a rate limit",
               "Tries of one model call that Mistral answers with 'rate limit exceeded' (429) before "
               "the fallback model is asked. Waits double from 4 seconds, and every build using "
               "that model pauses together.", type="int", minimum=1, maximum=12, unit="attempts",
               impact=_BUILD, used_in=("app/llm/client.py — _Retries",),
               advanced=True),
    SettingDef("TOOL_MODEL_RATE_LIMIT_MAX_DELAY", "ts_model_calls", "Longest wait after a rate limit",
               "The longest pause between two tries of a rate-limited model call (Mistral's "
               "Retry-After is used when it sends one, up to this).", type="float", minimum=1,
               maximum=300, unit="seconds", impact=_BUILD, used_in=("app/llm/client.py — _Retries",),
               advanced=True),
]

_ROUTE_JOBS = {
    "codegen": ("Writing code", "Writes the first candidate implementation from the spec.",
                "app/synthesis/layers/build.py — generate"),
    "repair": ("Repairing code", "Fixes a candidate from a targeted diagnostic of its failures.",
               "app/synthesis/layers/build.py — repair"),
    "codegen_fresh": ("Starting over",
                      "Starts over with a clean context when the same failure repeats.",
                      "app/synthesis/layers/build.py — fresh"),
    "testplan": ("Planning tests", "Writes realistic extra test inputs for the candidate.",
                 "app/synthesis/layers/planning.py"),
    "arbiter": ("Settling a disputed result",
                "Independently recomputes an example's expected output to settle a disagreement.",
                "app/synthesis/layers/build.py — arbitration"),
    "review": ("Reviewing code",
               "Reads code that passed its tests, looking for invented data and ignored inputs. "
               "Used when 'Second-model code review' is on.",
               "app/synthesis/verifiers.py — review"),
    "runtime_fallback": ("Answering for a failed tool",
                         "Writes the labelled degraded answer when an agent tool fails.",
                         "app/services/llm_fallback.py"),
}


#: Numeric settings: (at the minimum, at the maximum) — one short sentence each,
#: shown on the backend's Settings page with the default, minimum and maximum.
#: Every int and float setting must have one (tests/test_rebuild_directives.py).
EFFECTS: dict[str, tuple[str, str]] = {
    "VERIFY_PROPERTY_CASES": (
        "No random inputs: code is checked only on its examples and the cases written for it.",
        "50 random inputs per tool or activity — more edge cases caught, slower verification."),
    "SYNTHESIS_AGENT_LOOP_TURNS": (
        "2 turns — one draft and one check; most sessions hand in untested code and the "
        "classic repair loop does the work.",
        "30 turns — the model may verify and rewrite for a long time (and tokens) before the "
        "gate judges it."),
    "SYNTHESIS_LIVE_SANDBOX_TIMEOUT": (
        "30 seconds — installing third-party packages often does not finish; many live checks "
        "report a timeout.",
        "30 minutes — a hanging tool holds a build open that long (the check is advisory)."),
    "TOOL_MODEL_RATE_LIMIT_ATTEMPTS": (
        "One try: a rate-limited call goes straight to the fallback model, or fails the build.",
        "12 tries — a build waits out a long rate limit (minutes) instead of failing."),
    "TOOL_MODEL_RATE_LIMIT_MAX_DELAY": (
        "Retries a second apart — they hit the same per-minute limit again.",
        "Up to 5 minutes between tries; a build can stall that long on a busy workspace."),
    "TOOL_MODEL_MAX_ATTEMPTS": (
        "One try per model call; a brief network error goes straight to the fallback model.",
        "Up to 10 tries per call — a model outage is waited out for a long time."),
    "TOOL_MODEL_HEDGE_SECONDS": (
        "0 — never hedge: a slow model is waited on for its full timeout, every call.",
        "10 minutes — in effect off; a slow model stalls each call for that long."),
    "TOOL_SYNTHESIS_MAX_ATTEMPTS": (
        "One generation, no repair — any first-draft bug fails the build.",
        "Up to 20 generate/repair passes — succeeds more often, but builds can take long."),
    "SYNTHESIS_WALL_CLOCK_SECONDS": (
        "One minute per job — reasoning models rarely finish; most builds fail.",
        "Up to 2 hours per job — a stuck build holds a worker that long."),
    "SYNTHESIS_WORKERS": (
        "One build at a time — tools needed together queue behind each other.",
        "16 builds at once — heavy CPU, memory and model-quota use."),
    "SYNTHESIZE_WAIT_SECONDS": (
        "The legacy call answers with a job id almost at once.",
        "Waits up to 170 s — close to the backend's HTTP timeout."),
    "SANDBOX_TIMEOUT_SECONDS": (
        "Code is killed after 1 s — anything calling an API will time out.",
        "A runaway tool can run for 10 minutes before it is stopped."),
    "SANDBOX_MEMORY_MB": (
        "64 MB — tools using pandas or large data run out of memory.",
        "8 GB per execution — a single tool can starve the container."),
}

#: Settings with one value for everyone, and why; the Settings page shows it. The
#: rest are read while working for one workspace (app.workspace_key), which may
#: have its own value. Anything .env-only or read at start is platform level too.
_HOST = "It protects the machine every workspace's code runs on."
_SHARED_TOOLS = "Tools are shared by every workspace."
PLATFORM_KEYS = {
    "AUTO_APPROVE_DYNAMIC_TOOLS": _SHARED_TOOLS,
    "SECRETS_ALLOWLIST": _SHARED_TOOLS,
    "SYNTHESIS_LIVE_SANDBOX": _HOST,
    "SYNTHESIS_LIVE_SANDBOX_IMAGE": _HOST,
    "SYNTHESIS_LIVE_SANDBOX_TIMEOUT": _HOST,
    "SANDBOX_TIMEOUT_SECONDS": _HOST,
    "SANDBOX_MEMORY_MB": _HOST,
    "RUNNER_URL": "Every workspace's code is tested in the same step runner.",
    "LEGACY_ACTIVITIES_IN_PROCESS": _HOST,
}


def _with_level(defn: SettingDef) -> SettingDef:
    from dataclasses import replace

    if not defn.editable or defn.type == "secret":
        return replace(defn, scope_reason="Set in the deployment's environment (.env), "
                                          "not on this page.")
    if defn.apply == "restart":
        return replace(defn, scope_reason="Read once when the service starts, and every "
                                          "workspace uses the same service.")
    if defn.key in PLATFORM_KEYS:
        return replace(defn, scope_reason=PLATFORM_KEYS[defn.key])
    return replace(defn, scope="workspace")


#: Every model route's timeout shares these.
ROUTE_TIMEOUT_EFFECT = (
    "5 s — a reasoning model rarely answers in time; calls fail or fall back.",
    "Up to 30 min per call — a hung call holds the build that long.")


def all_defs() -> list[SettingDef]:
    from dataclasses import replace

    out = []
    for d in DEFS + _route_defs():
        effect = EFFECTS.get(d.key) or (
            ROUTE_TIMEOUT_EFFECT if d.key.startswith("ROUTE_") and d.key.endswith("_TIMEOUT_MS")
            else None)
        out.append(replace(d, low_effect=effect[0], high_effect=effect[1]) if effect else d)
    return [_with_level(d) for d in out]


def _code_guard(role: str) -> dict:
    """Refuse Codestral on every route that writes or checks code."""
    from app.llm.routes import CODE_ROLES, EXCLUDED_CODE_MODELS

    if role not in CODE_ROLES:
        return {}
    return {"exclude_models": EXCLUDED_CODE_MODELS,
            "exclude_reason": 'Tool and activity code is written by the general reasoning models chosen here, never by Codestral.'}


def _route_defs() -> list[SettingDef]:
    from app.llm.routes import _ROUTES

    defs = []
    for role, route in _ROUTES.items():
        prefix = f"ROUTE_{role.upper()}"
        title, job, where = _ROUTE_JOBS.get(
            role, (role.replace("_", " ").capitalize(), f"Route '{role}'.", f"Route '{role}'"))
        used = (where, "app/llm/client.py — complete", "app/llm/routes.py — route_for")
        impact = ("Agent tool calls (failures)",) if role == "runtime_fallback" else _BUILD
        defs += [
            SettingDef(f"{prefix}_MODEL", "ts_model_routes", "Model", job, type="model",
                       default=route.model, capability="chat", group=title,
                       impact=impact, used_in=used, **_code_guard(role)),
            SettingDef(f"{prefix}_EFFORT", "ts_model_routes", "Reasoning effort",
                       "High thinks before answering (slower, better); None answers directly; "
                       "Omit leaves it to the model.", type="enum",
                       options=("high", "none", "omit"), option_labels=_EFFORT_LABELS,
                       default=route.reasoning_effort or "omit", group=title, advanced=True,
                       impact=impact, used_in=used),
            SettingDef(f"{prefix}_TIMEOUT_MS", "ts_model_routes", "Timeout",
                       "Longest one call may take.", type="int", unit="ms",
                       minimum=5000, maximum=1_800_000, default=route.timeout_ms, group=title,
                       advanced=True,
                       impact=impact, used_in=used),
            SettingDef(f"{prefix}_FALLBACK", "ts_model_routes", "Fallback model",
                       "Tried once when the primary model fails; 'none' disables.",
                       type="model", default=route.fallback_model or "none", allow_none=True,
                       capability="chat", group=title, impact=impact, used_in=used, **_code_guard(role)),
        ]
    return defs


_store: Optional[SettingsStore] = None


def get_store() -> SettingsStore:
    global _store
    if _store is None:
        path = os.environ.get("RUNTIME_SETTINGS_PATH") or os.path.join("db", "runtime_settings.json")
        _store = SettingsStore(SECTIONS, all_defs(), path, target="tool_service")
        _store.workspace_of = _current_workspace
    return _store


def _current_workspace() -> Optional[str]:
    from app.workspace_key import current_workspace_id

    return current_workspace_id()


def apply_overrides(settings_obj: Any) -> None:
    get_store().install(settings_obj)


def override(key: str) -> Optional[str]:
    from app.runtime_config import MISSING

    store = get_store()
    if key not in store.defs:
        return None
    value = store.workspace_value(key)
    if value is MISSING:
        if not store.is_saved(key):
            return None
        value = store.value(key)
    return None if value is None else str(value)
