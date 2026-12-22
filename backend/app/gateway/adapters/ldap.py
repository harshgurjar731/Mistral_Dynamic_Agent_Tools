"""
The LDAP adapter (design §4.6.4): directory look-ups as gateway operations —
who a person is, which groups they are in, who their manager is.

Connection ``config``::

    {"server": "ldaps://dc1.example.com", "base_dn": "dc=example,dc=com",
     "attributes": ["cn", "mail", "department", "manager", "memberOf"],
     "max_entries": 200}

The credential is ``<bind DN>:<password>`` (an empty credential binds
anonymously). Plain ``ldap://`` is refused unless ``config.start_tls`` is set:
the bind password must never cross the network in clear.

Built-in operations, both read-only:

* ``search`` — ``{"filter": {"attribute": value, …}, "base"?: "ou=…", "attributes"?: […]}``:
  entries whose attributes equal every given value. Values are escaped
  (RFC 4515), so an input cannot change the filter's meaning; ``*`` in a value
  is matched literally.
* ``get`` — ``{"dn": "cn=…"}``: one entry by its distinguished name, which must
  lie under ``base_dn``.

Only the attributes the connection lists are returned. The ``ldap3`` package
is imported when used; tests replace :data:`clients`.
"""

from __future__ import annotations

import time
from typing import Any, Callable, ClassVar, Optional

from app.gateway.adapters.base import Secret, TestResult
from app.gateway.envelope import AdapterResult, Cost

DEFAULT_MAX_ENTRIES = 200


def escape_value(value: Any) -> str:
    """RFC 4515 escaping of a filter value."""
    out = []
    for ch in str(value):
        if ch in "*()\\\x00":
            out.append("\\%02x" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def build_filter(conditions: dict) -> str:
    """``{"mail": "a@b", "objectClass": "person"}`` → ``(&(mail=a@b)(objectClass=person))``."""
    if not conditions:
        raise ValueError("A search needs at least one attribute to match.")
    parts = []
    for name, value in conditions.items():
        if not str(name).replace("-", "").isalnum():
            raise ValueError(f"'{name}' is not an attribute name.")
        values = value if isinstance(value, list) else [value]
        alts = [f"({name}={escape_value(v)})" for v in values]
        parts.append(alts[0] if len(alts) == 1 else "(|" + "".join(alts) + ")")
    return parts[0] if len(parts) == 1 else "(&" + "".join(parts) + ")"


def _under(dn: str, base: str) -> bool:
    norm = lambda s: ",".join(p.strip().lower() for p in s.split(","))  # noqa: E731
    return bool(base) and (norm(dn) == norm(base) or norm(dn).endswith("," + norm(base)))


class Directory:
    def search(self, base: str, filter_text: str, attributes: list[str], limit: int) -> list[dict]: ...

    def close(self) -> None: ...


class _Ldap3(Directory):
    def __init__(self, conn, secret: Secret):
        import ldap3  # noqa: PLC0415

        cfg = conn.config or {}
        server_url = str(cfg.get("server") or "")
        tls = bool(cfg.get("start_tls"))
        if not server_url.startswith("ldaps://") and not tls:
            raise PermissionError("Plain ldap:// sends the password in clear: use ldaps:// or set start_tls.")
        # The bind DN, then the password (which may itself hold a colon).
        user, _, password = secret.reveal().partition(":")
        server = ldap3.Server(server_url, get_info=ldap3.NONE, connect_timeout=10)
        self._c = ldap3.Connection(server, user=user or None, password=password or None, auto_bind=False,
                                   receive_timeout=15, read_only=True)
        if tls:
            self._c.open()
            self._c.start_tls()
        if not self._c.bind():
            raise PermissionError("The directory refused the bind credential.")
        self._ldap3 = ldap3

    def search(self, base, filter_text, attributes, limit):
        self._c.search(base, filter_text, search_scope=self._ldap3.SUBTREE, attributes=attributes,
                       size_limit=limit)
        return [{"dn": e.entry_dn, **{a: (e[a].values if len(e[a].values) != 1 else e[a].value)
                                      for a in attributes if a in e}} for e in self._c.entries]

    def close(self):
        try:
            self._c.unbind()
        except Exception:  # noqa: BLE001
            pass


def _default_clients(conn, secret: Secret) -> Directory:
    return _Ldap3(conn, secret)


#: ``(conn, secret) -> Directory``; replaced in tests.
clients: Callable[[Any, Secret], Directory] = _default_clients


class LdapAdapter:
    kind: ClassVar[str] = "ldap"
    supports: ClassVar[frozenset] = frozenset()
    config_schema: ClassVar[dict] = {"type": "object", "required": ["server", "base_dn"],
                                     "properties": {"server": {"type": "string"}, "base_dn": {"type": "string"},
                                                    "attributes": {"type": "array", "items": {"type": "string"}},
                                                    "max_entries": {"type": "integer"},
                                                    "start_tls": {"type": "boolean"}}}

    def _open(self, conn, secret: Secret) -> tuple[Optional[Directory], Optional[AdapterResult]]:
        try:
            return clients(conn, secret), None
        except ImportError:
            return None, AdapterResult.error("configuration_error", "The ldap3 package is not installed on the gateway.")
        except PermissionError as e:
            return None, AdapterResult.error("auth_error", str(e))
        except Exception as e:  # noqa: BLE001 — never the server's message (it may echo the bind DN)
            return None, AdapterResult.error("network_error", f"The directory could not be reached: "
                                                              f"{type(e).__name__}.", retryable=True)

    def _attributes(self, conn, asked: Any) -> list[str]:
        allowed = [str(a) for a in (conn.config or {}).get("attributes") or ["cn", "mail"]]
        if isinstance(asked, list) and asked:
            return [a for a in asked if a in allowed] or allowed
        return allowed

    def execute(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str]) -> AdapterResult:
        started = time.monotonic()
        cfg = conn.config or {}
        base_dn = str(cfg.get("base_dn") or "")
        args = args or {}
        limit = max(1, min(int(cfg.get("max_entries") or DEFAULT_MAX_ENTRIES), 1000))
        try:
            if op.name == "search":
                base = str(args.get("base") or base_dn)
                if not _under(base, base_dn):
                    return AdapterResult.error("not_permitted", f"{base} is not under {base_dn}.")
                filter_text = build_filter(args.get("filter") or {})
            elif op.name == "get":
                base = str(args.get("dn") or "")
                if not _under(base, base_dn):
                    return AdapterResult.error("not_permitted", f"{base or '(no dn)'} is not under {base_dn}.")
                filter_text = "(objectClass=*)"
                limit = 1
            else:
                return AdapterResult.error("not_found", f"No directory operation '{op.name}'.")
        except ValueError as e:
            return AdapterResult.error("validation_error", str(e))
        directory, failed = self._open(conn, secret)
        if failed:
            return failed
        try:
            entries = directory.search(base, filter_text, self._attributes(conn, args.get("attributes")), limit + 1)
        except Exception as e:  # noqa: BLE001
            return AdapterResult.error("upstream_error", f"The directory search failed: {type(e).__name__}.",
                                       retryable=True)
        finally:
            directory.close()
        ms = int((time.monotonic() - started) * 1000)
        if op.name == "get":
            if not entries:
                return AdapterResult.error("not_found", f"No entry {base}.")
            return AdapterResult(ok=True, data=entries[0], cost=Cost(calls=1, ms=ms))
        return AdapterResult(ok=True, data={"entries": entries[:limit], "truncated": len(entries) > limit},
                             cost=Cost(calls=1, ms=ms))

    def execute_many(self, conn, secret, items: list, ctx, transaction: bool) -> list:
        return [self.execute(conn, secret, op, args, ctx, None) for op, args in items]

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        return self.execute(conn, secret, op, args, ctx, None)      # read-only: the same call

    def probe(self, conn, secret, op, args, ctx) -> Optional[bool]:
        return None

    def check_output(self, op, data: Any) -> list[str]:
        return []

    def canonical_request(self, op, args: dict) -> dict:
        return {"operation": op.name, "args": args}

    def secret_values(self, secret: Secret) -> dict[str, str]:
        if not secret.reveal():
            return {}
        out = {secret.name: secret.reveal()}
        _, _, password = secret.reveal().partition(":")
        if len(password) >= 4:
            out[f"{secret.name}:password"] = password
        return out

    def test(self, conn, secret: Secret) -> TestResult:
        started = time.monotonic()
        directory, failed = self._open(conn, secret)
        if failed:
            return TestResult(False, failed.message)
        directory.close()
        return TestResult(True, "The directory accepted the bind.", int((time.monotonic() - started) * 1000))

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        return {"operations": [], "title": f"Directory {(conn.config or {}).get('base_dn')}"}

    def builtin_operations(self, conn) -> list:
        from app.gateway.operations import OperationInfo

        attrs = {"type": "array", "items": {"type": "string",
                                            "enum": [str(a) for a in (conn.config or {}).get("attributes") or []]}}
        return [
            OperationInfo(ref=f"{conn.name}.search", connection=conn.name, name="search", source="builtin",
                          effect="read", idempotency="natural",
                          input_schema={"type": "object", "required": ["filter"],
                                        "properties": {"filter": {"type": "object"}, "base": {"type": "string"},
                                                       "attributes": attrs}}),
            OperationInfo(ref=f"{conn.name}.get", connection=conn.name, name="get", source="builtin",
                          effect="read", idempotency="natural",
                          input_schema={"type": "object", "required": ["dn"],
                                        "properties": {"dn": {"type": "string"}, "attributes": attrs}}),
        ]


__all__ = ["LdapAdapter", "build_filter", "escape_value", "clients"]
