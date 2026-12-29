"""What a build needs from its user, and how each need was settled."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

#: credential / endpoint / configuration are held in the vault; information is a
#: fact given in the answer itself; integration is an external application the
#: work reaches through a connector / MCP server or through code (the user
#: chooses); database is one of the user's databases, reached through a
#: database connection (app.db_connections).
CATEGORIES = ("credential", "endpoint", "configuration", "information", "integration", "database")
VAULT_CATEGORIES = ("credential", "endpoint", "configuration")

#: pending   — not settled yet
#: vault     — a vault entry supplies it (``secret_name``)
#: answered  — the user gave the fact (``value``; information items only)
#: skipped   — proceed without it (``instruction``: what to do instead)
#: environment — the Tool Service's environment supplies it (allow-listed there)
#: deferred  — build anyway; the code reports a configuration error until it
#:             is added to the vault under ``secret_name`` (a database: until a
#:             connection named ``name`` is connected)
#: connector — integration through a Mistral connector (``connector_id``) — an
#:             MCP server the user registered counts, it becomes a connector
#: code      — integration built as activity / tool code calling the service's API;
#:             the credentials it needs (``integration`` = this key) are asked
#: database  — a database connection supplies it (``connection_id``/``connection_name``)
#: not_needed — a credential for an integration that goes through a connector,
#:             or that the user chose to do without
STATUSES = ("pending", "vault", "environment", "answered", "skipped", "deferred",
            "connector", "code", "database", "not_needed")

#: Kept in ``ctx.metadata`` under this key.
METADATA_KEY = "build_prerequisites"


@dataclass
class PrereqItem:
    key: str
    category: str = "credential"
    label: str = ""
    service: str = ""
    why: str = ""
    #: The name code reads it by (vault categories), UPPER_SNAKE_CASE.
    name: str = ""
    secret_kind: str = "api_key"
    sensitive: bool = True
    required: bool = True
    format_hint: str = ""
    #: How the work could be done without it, if at all.
    alternative: str = ""
    #: A sensible value for an information item, offered as the answer's default.
    default: str = ""
    #: Capability ids (workflow) that need it; empty = the whole build.
    used_by: list[str] = field(default_factory=list)
    #: Vault entries that could satisfy it, best first (see vault.store.candidates).
    candidates: list[dict] = field(default_factory=list)
    #: A credential / endpoint / setting needed only when the integration with
    #: this key is built as code.
    integration: str = ""

    #: An information item that clarifies one of the user's requirements: its id
    #: (``req:…``). The answer is kept with the requirement (ledger.clarify).
    requirement: str = ""

    # ── integration items ──
    #: Connectors that could serve it, best first: {id, name, title, description,
    #: is_authenticated, is_directory, match}.
    connectors: list[dict] = field(default_factory=list)
    #: What the steps do with the service ("read tickets, post comments").
    operations: str = ""
    connector_id: Optional[str] = None
    connector_name: Optional[str] = None
    #: 5.10: the API's OpenAPI 3.x document, when the planner knows it — the user
    #: may register an HTTP connector from it (HTTP_CONNECTORS_ENABLED).
    openapi_url: str = ""

    # ── database items ──
    #: postgresql | mysql | mariadb | mssql | sqlite | "" (unknown)
    engine: str = ""
    #: Tables / entities the work reads or writes, as far as the request says.
    tables: list[str] = field(default_factory=list)
    #: read_only | read_write
    access: str = "read_only"
    #: Connections that could serve it: {id, name, label, engine, database, access, status, match}.
    connections: list[dict] = field(default_factory=list)
    connection_id: Optional[str] = None
    connection_name: Optional[str] = None

    status: str = "pending"
    #: True when resolved without asking (certain vault match).
    auto: bool = False
    secret_id: Optional[str] = None
    secret_name: Optional[str] = None
    #: An information item's answer. Never set for a vault category.
    value: Optional[str] = None
    instruction: str = ""

    @property
    def in_vault(self) -> bool:
        return self.category in VAULT_CATEGORIES

    @property
    def settled(self) -> bool:
        return self.status != "pending"

    @property
    def needed(self) -> bool:
        """False once the integration it serves no longer needs it."""
        return self.status != "not_needed"

    def as_dict(self) -> dict:
        return asdict(self)

    def public(self) -> dict:
        """For the question and the timeline: no value of a vault category, ever."""
        out = self.as_dict()
        if self.in_vault:
            out["value"] = None
        return out

    @classmethod
    def from_dict(cls, data: dict) -> "PrereqItem":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


def summary(items: list[PrereqItem]) -> dict:
    counts = {s: 0 for s in STATUSES}
    for item in items:
        counts[item.status] = counts.get(item.status, 0) + 1
    return counts
