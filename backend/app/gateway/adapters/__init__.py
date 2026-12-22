"""
Adapters: one per kind of system (design §4.6): SQL (phase 1); HTTP, web, MCP,
files and mail (phase 4); GraphQL, SOAP, remote MCP servers by URL, queues and
LDAP directories.

Adapters are platform code, reviewed like any other; they are never generated.
"""

from __future__ import annotations

import threading
from typing import Optional

_adapters: dict[str, object] = {}
_lock = threading.Lock()


#: kind → (module, class). Imported on first use.
_REGISTRY = {
    "sql": ("app.gateway.adapters.sql", "SqlAdapter"),
    "http": ("app.gateway.adapters.http", "HttpAdapter"),
    "web": ("app.gateway.adapters.web", "WebAdapter"),
    "mcp": ("app.gateway.adapters.mcp", "McpAdapter"),
    "files": ("app.gateway.adapters.files", "FilesAdapter"),
    "mail": ("app.gateway.adapters.mail", "MailAdapter"),
    "graphql": ("app.gateway.adapters.graphql", "GraphqlAdapter"),
    "soap": ("app.gateway.adapters.soap", "SoapAdapter"),
    "mcp_remote": ("app.gateway.adapters.mcp_remote", "McpRemoteAdapter"),
    "queue": ("app.gateway.adapters.queue", "QueueAdapter"),
    "ldap": ("app.gateway.adapters.ldap", "LdapAdapter"),
}


def get(kind: str) -> Optional[object]:
    """The adapter for ``kind`` (one instance per process), or None."""
    with _lock:
        if kind not in _adapters:
            if kind not in _REGISTRY:
                return None
            import importlib

            module, cls = _REGISTRY[kind]
            _adapters[kind] = getattr(importlib.import_module(module), cls)()
        return _adapters[kind]


def kinds() -> list[str]:
    return list(_REGISTRY)
