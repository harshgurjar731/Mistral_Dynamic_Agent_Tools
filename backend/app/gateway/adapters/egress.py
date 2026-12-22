"""
The egress guard (design §4.6.2, §12.3): where an HTTP call may go.

Every request the HTTP, web and MCP-over-HTTP adapters send passes
:func:`check` first, and is then sent to the address that was checked
(:class:`Target` — the URL with the IP in place of the host name, the
``Host`` header and the TLS server name kept), so a DNS answer that changes
between the check and the connection (rebinding) cannot reach another host.

Rules:

1. ``http`` or ``https`` only; no user or password in the URL.
2. The host is the connection's own (its ``base_url``) or one it allows
   (``config.allowed_hosts``; ``*.example.com`` covers sub-domains, never the
   bare parent). The web adapter's ``public`` connections allow any host.
3. Every address the host resolves to is public: loopback, private,
   link-local (the cloud metadata service lives there), carrier-grade NAT,
   multicast, reserved and unspecified addresses are refused — unless the
   connection was marked ``private_network`` by an administrator, for systems
   inside the company network. The metadata addresses are refused even then.
4. Path values are percent-encoded whole; a value that would leave the path
   (``..``, ``/``, ``\\``, control characters) is refused before encoding.
5. Redirects are not followed by the client: the adapter follows at most
   :data:`MAX_REDIRECTS`, only for GET/HEAD, and each target passes this guard.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass, field
from typing import Callable, Optional
from urllib.parse import quote, urlsplit, urlunsplit

MAX_REDIRECTS = 3

#: Always refused, whatever the connection says.
_METADATA = {ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("fd00:ec2::254"),
             ipaddress.ip_address("100.100.100.200")}
_CGNAT = ipaddress.ip_network("100.64.0.0/10")

#: Replaced in tests; ``(host, port) -> [ip text, …]``.
resolver: Callable[[str, int], list] = None  # type: ignore[assignment]


class EgressError(ValueError):
    """A request the guard refuses. ``reason`` is shown to the user."""


@dataclass
class Target:
    url: str                    # what is sent: the checked IP in place of the host
    host: str                   # the original host name
    headers: dict = field(default_factory=dict)       # Host
    extensions: dict = field(default_factory=dict)    # sni_hostname for https
    ip: str = ""


def _resolve(host: str, port: int) -> list[str]:
    if resolver is not None:
        return list(resolver(host, port))
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise EgressError(f"{host} does not resolve ({e.strerror or e}).") from None
    return list(dict.fromkeys(info[4][0] for info in infos))


def _host_allowed(host: str, allowed: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for pattern in allowed:
        pattern = str(pattern or "").lower().strip().rstrip(".")
        if not pattern:
            continue
        if pattern == "*":
            return True
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and host != pattern[2:]:
                return True
        elif host == pattern:
            return True
    return False


def address_problem(ip_text: str, *, private_network: bool) -> Optional[str]:
    """Why ``ip_text`` may not be called, or None."""
    try:
        ip = ipaddress.ip_address(ip_text.split("%", 1)[0])
    except ValueError:
        return f"{ip_text} is not an address"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip in _METADATA:
        return f"{ip} is a cloud metadata address"
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        return f"{ip} is not a host address"
    if private_network:
        return None
    if ip.is_loopback:
        return f"{ip} is this machine (loopback)"
    if ip.is_link_local:
        return f"{ip} is a link-local address"
    if ip.is_private or (isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT):
        return f"{ip} is a private network address"
    if not ip.is_global:
        return f"{ip} is not a public address"
    return None


def allowed_hosts(conn_config: dict) -> list[str]:
    base = urlsplit(str(conn_config.get("base_url") or ""))
    hosts = [base.hostname] if base.hostname else []
    return hosts + [h for h in conn_config.get("allowed_hosts") or [] if isinstance(h, str)]


def check(url: str, conn_config: dict, *, public: bool = False) -> Target:
    """The checked target for ``url`` under the connection's configuration."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise EgressError(f"Only http and https are allowed, not '{parts.scheme or '(none)'}'.")
    if parts.username or parts.password:
        raise EgressError("A URL may not carry a user name or password; use the connection's credential.")
    host = (parts.hostname or "").lower()
    if not host:
        raise EgressError("The URL has no host.")
    if not public and not _host_allowed(host, allowed_hosts(conn_config)):
        raise EgressError(f"{host} is not this connection's host or one it allows.")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise EgressError("The URL's port is not a number.") from None
    private = bool(conn_config.get("private_network")) and not public
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
        addresses = [str(literal)]
    except ValueError:
        addresses = _resolve(host, port)
    if not addresses:
        raise EgressError(f"{host} does not resolve.")
    for ip in addresses:
        problem = address_problem(ip, private_network=private)
        if problem:
            raise EgressError(f"{host} resolves to {problem}; calls there are refused"
                              + ("" if private or public else
                                 " (an administrator can mark the connection as being on the private network)")
                              + ".")
    ip = addresses[0]
    netloc_ip = f"[{ip}]" if ":" in ip else ip
    default_port = (parts.scheme == "https" and port == 443) or (parts.scheme == "http" and port == 80)
    netloc = netloc_ip if default_port else f"{netloc_ip}:{port}"
    host_header = host if default_port else f"{host}:{port}"
    pinned = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))
    extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
    return Target(url=pinned, host=host, headers={"Host": host_header}, extensions=extensions, ip=ip)


def path_value(name: str, value) -> str:
    """One path parameter, encoded so it stays one path segment."""
    text = "" if value is None else (str(value).lower() if isinstance(value, bool) else str(value))
    if text in ("", ".", "..") or any(c in text for c in "/\\") or any(ord(c) < 32 or ord(c) == 127 for c in text):
        raise EgressError(f"Path parameter '{name}' has a value that would change the path: {text[:40]!r}.")
    return quote(text, safe="")


def join(base_url: str, path: str) -> str:
    """``base_url`` + ``path``; a path that names another host (``//evil``) or climbs out is refused."""
    if not path.startswith("/") or path.startswith("//"):
        raise EgressError(f"The operation path must start with one '/': {path[:60]!r}.")
    if any(seg in ("..", ".") for seg in path.split("?", 1)[0].split("/")):
        raise EgressError("The operation path may not contain '.' or '..' segments.")
    return base_url.rstrip("/") + path
