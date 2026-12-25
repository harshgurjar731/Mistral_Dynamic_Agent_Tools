"""
Code policy — what generated code may import and call.

The single source for these lists. The codegen prompt renders its "allowed" and
"forbidden" sections from here, and the static verifier enforces from here.
They used to be two hand-kept copies that disagreed: the prompt forbade
``pathlib``, ``tempfile``, ``asyncio``, ``pickle`` and ``open()``, while the
verifier checked ten modules and four builtins — so the model was told one set
of rules and graded against another.
"""

from __future__ import annotations

#: Standard-library modules generated code may import.
ALLOWED_STDLIB: tuple[str, ...] = (
    "json", "re", "math", "cmath", "datetime", "calendar", "zoneinfo", "hashlib",
    "hmac", "base64", "binascii", "urllib", "html", "csv", "io", "collections",
    "itertools", "functools", "decimal", "fractions", "statistics", "uuid",
    "string", "textwrap", "difflib", "typing", "dataclasses", "enum", "copy",
    "operator", "time", "random", "unicodedata", "numbers", "bisect", "heapq",
    "xml", "ipaddress", "email",
)

#: Third-party packages installed in the sandbox (sandbox_requirements.txt).
#: Keys are import names, values are what the prompt calls them.
ALLOWED_THIRD_PARTY: dict[str, str] = {
    "requests": "requests",
    "pandas": "pandas",
    "numpy": "numpy",
    "bs4": "beautifulsoup4 (import bs4)",
    "lxml": "lxml",
}

#: Never importable, even though some are stdlib. Checked before the allow-list
#: so the diagnostic can say "forbidden" rather than "not permitted".
FORBIDDEN_MODULES: frozenset[str] = frozenset({
    "os", "subprocess", "socket", "shutil", "sys", "ctypes", "multiprocessing",
    "threading", "signal", "importlib", "pathlib", "tempfile", "glob", "asyncio",
    "pickle", "marshal", "shelve", "dbm", "pty", "tty", "termios", "fcntl",
    "resource", "builtins", "inspect", "gc", "code", "codeop", "runpy", "sqlite3",
    "sqlalchemy", "http", "ftplib", "smtplib", "telnetlib", "socketserver",
    "concurrent", "atexit", "platform", "webbrowser", "zipimport",
})

FORBIDDEN_BUILTINS: frozenset[str] = frozenset({
    "eval", "exec", "compile", "open", "__import__", "vars", "locals", "globals",
    "setattr", "delattr", "input", "breakpoint", "exit", "quit", "memoryview",
})

#: Dunder attributes whose access is the usual route out of a sandbox.
FORBIDDEN_ATTRIBUTES: frozenset[str] = frozenset({
    "__subclasses__", "__globals__", "__builtins__", "__code__", "__bases__",
    "__mro__", "__getattribute__", "__loader__", "__spec__",
})
# ``__class__`` is deliberately absent: ``type(e).__name__`` and
# ``e.__class__.__name__`` are the idiomatic way to name an exception in an
# error envelope, and rejecting them cost repair attempts on correct code.

#: Modules that break an activity's determinism unless it is an HTTP activity.
NONDETERMINISTIC_FOR_ACTIVITIES: frozenset[str] = frozenset({"random", "uuid", "requests"})


#: Contract v3 (design §5.6): the platform's ports SDK is the one platform import.
PORTS_MODULE = "ports"

#: Contract v3 code reaches systems only through ports, so every I/O library is
#: forbidden even where v2 allowed it (``requests`` for HTTP activities).
V3_FORBIDDEN_MODULES: frozenset[str] = frozenset({
    "requests", "httpx", "urllib3", "aiohttp", "boto3", "botocore", "psycopg2", "psycopg", "pymysql",
    "pymssql", "pyodbc", "cx_Oracle", "oracledb", "redis", "pymongo", "paramiko", "ftplib", "smtplib",
    "imaplib", "poplib", "xmlrpc", "websocket", "websockets", "grpc", "google", "azure",
})

#: Calls v3 code must not make: the run's clock and randomness come from ports
#: (``ports.clock.now()``, ``ports.random``), so tests can freeze and seed them.
V3_FORBIDDEN_CALLS: dict[str, str] = {
    "datetime.now": "ports.clock.now()", "datetime.utcnow": "ports.clock.now()",
    "datetime.today": "ports.clock.now()", "date.today": "ports.clock.today()",
    "datetime.datetime.now": "ports.clock.now()", "datetime.datetime.utcnow": "ports.clock.now()",
    "datetime.date.today": "ports.clock.today()", "time.time": "ports.clock.now()",
    "time.time_ns": "ports.clock.now()", "time.monotonic": "ports.clock.now()",
}


#: What the backend writes in an example input for text a model will write at
#: run time (``scenario_blueprint_layer.TEXT_PLACEHOLDER``). Real data never
#: holds it, so code that looks for it handles the tests, not the work.
EXAMPLE_STAND_IN = "text written by an earlier step"


def module_root(name: str) -> str:
    return (name or "").split(".")[0]


def is_allowed_module(name: str, contract: str = "v2") -> bool:
    root = module_root(name)
    if contract == "v3":
        if root == PORTS_MODULE:
            return True
        if root in V3_FORBIDDEN_MODULES or (name or "").startswith("urllib.request"):
            return False
    if root in FORBIDDEN_MODULES:
        return False
    return root in ALLOWED_STDLIB or root in ALLOWED_THIRD_PARTY


def render_imports_section(contract: str = "v2") -> str:
    """The prompt's "allowed / forbidden imports" section, from the lists above."""
    stdlib = ", ".join(sorted(ALLOWED_STDLIB))
    third_party = {k: v for k, v in ALLOWED_THIRD_PARTY.items()
                   if not (contract == "v3" and k in V3_FORBIDDEN_MODULES)}
    third = ", ".join(third_party[k] for k in sorted(third_party))
    if contract == "v3":
        third = f"{third}; and `from ports import Ports` (the platform's ports SDK)"
    forbidden_set = FORBIDDEN_MODULES | (V3_FORBIDDEN_MODULES if contract == "v3" else frozenset())
    forbidden = ", ".join(sorted(forbidden_set)) + (", urllib.request" if contract == "v3" else "")
    builtins = ", ".join(f"{b}()" for b in sorted(FORBIDDEN_BUILTINS))
    attrs = ", ".join(sorted(FORBIDDEN_ATTRIBUTES))
    return (
        "ALLOWED IMPORTS — anything not listed here is rejected:\n"
        f"  Standard library: {stdlib}\n"
        f"  Third-party: {third}\n\n"
        "FORBIDDEN — rejected by static analysis before your code ever runs:\n"
        f"  Modules: {forbidden}\n"
        f"  Builtins: {builtins}\n"
        f"  Attributes: {attrs}\n"
        "  Any file I/O, environment access, process or thread creation."
    )
