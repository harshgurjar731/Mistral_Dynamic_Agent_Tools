"""
The HTTP adapter (design §4.6.2): REST APIs described by OpenAPI, or
registered by example.

Connection ``config`` (never secret)::

    {"base_url": "https://api.example.com/v2",
     "allowed_hosts": ["files.example.com"],      # besides base_url's host
     "private_network": false,                    # set by an administrator only
     "openapi_url": "/openapi.json",              # or "openapi": {…} inline
     "default_headers": {"Accept": "application/json"},
     "timeout_ms": 30000, "max_response_bytes": 10000000,
     "test_path": "/health"}

Connection ``auth`` and the vault entry (``secret_name``) hold the secret:

    none                          no secret
    api_key {in, name}            the key, sent as header or query parameter ``name``
    bearer                        the token, ``Authorization: Bearer …``
    basic                         "user:password"
    oauth2_client_credentials {token_url, scope?, audience?}
                                  "client_id:client_secret" (or {"client_id", "client_secret"})

Operation ``definition`` (from :mod:`openapi` or registered)::

    {"method", "path": "/pets/{petId}", "params": [{"name", "in"}], "body": {…}|null,
     "success_codes": [...], "keyed": bool, "pagination": {…}?}

Inputs are flat: each parameter by name, the JSON body under ``body``.
Requests go through the egress guard (:mod:`egress`); the client never
follows redirects itself, nor reads proxy settings from the environment.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Any, ClassVar, Optional
from urllib.parse import urljoin

import httpx

from app.gateway.adapters import egress
from app.gateway.adapters.base import Secret, TestResult
from app.gateway.envelope import AdapterResult, Cost, Effect

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_MS = 30_000
DEFAULT_MAX_RESPONSE_BYTES = 10_000_000
DEFAULT_MAX_PAGES = 10
USER_AGENT = "workflow-gateway/1"
_ACTIONS = {"POST": "insert", "PUT": "put", "PATCH": "update", "DELETE": "delete"}

#: (connection, secret digest) → (access token, expires at monotonic)
_tokens: dict[tuple, tuple[str, float]] = {}
_tokens_lock = threading.Lock()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _retry_after_ms(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    try:
        return max(0, int(float(value) * 1000))
    except ValueError:
        from email.utils import parsedate_to_datetime

        try:
            return max(0, int((parsedate_to_datetime(value).timestamp() - time.time()) * 1000))
        except (TypeError, ValueError):
            return None


def _short(body: Any) -> str:
    text = body if isinstance(body, str) else json.dumps(body, default=str)
    return text[:300]


def error_for(status: int, body: Any, headers: Optional[dict] = None) -> AdapterResult:
    """The gateway error for an HTTP status (design A.3)."""
    detail = {"status": status, "body": body if not isinstance(body, str) else body[:2000]}
    if status in (400, 422):
        return AdapterResult.error("validation_error", f"The API refused the request ({status}): {_short(body)}",
                                   detail=detail)
    if status == 401:
        return AdapterResult.error("auth_error", "The API did not accept the connection's credential (401).",
                                   detail=detail)
    if status == 403:
        return AdapterResult.error("not_permitted", "The API refused this call for the connection's account (403).",
                                   detail=detail)
    if status == 404:
        return AdapterResult.error("not_found", f"The API found nothing at this address (404): {_short(body)}",
                                   detail=detail)
    if status in (409, 412):
        return AdapterResult.error("conflict", f"The API reported a conflict ({status}): {_short(body)}",
                                   detail=detail)
    if status == 429:
        return AdapterResult.error("rate_limited", "The API is rate limiting calls (429).", detail=detail,
                                   retry_after_ms=_retry_after_ms((headers or {}).get("retry-after")))
    if status >= 500:
        return AdapterResult.error("upstream_error", f"The API failed ({status}).", detail=detail, retryable=True,
                                   retry_after_ms=_retry_after_ms((headers or {}).get("retry-after")))
    return AdapterResult.error("upstream_error", f"The API answered {status}.", detail=detail, retryable=False)


def _secret_parts(secret: Secret) -> tuple[str, str]:
    raw = secret.reveal()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return str(data.get("client_id") or data.get("username") or ""), \
                str(data.get("client_secret") or data.get("password") or "")
    except ValueError:
        pass
    user, _, password = raw.partition(":")
    return user, password


def _get(data: Any, path: str) -> Any:
    for part in [p for p in str(path or "").split(".") if p]:
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


class _Response:
    def __init__(self, status: int, headers: dict, body: Any, nbytes: int):
        self.status, self.headers, self.body, self.nbytes = status, headers, body, nbytes


class HttpAdapter:
    kind: ClassVar[str] = "http"
    supports: ClassVar[frozenset] = frozenset({"pagination", "discover", "keyed_idempotency"})
    config_schema: ClassVar[dict] = {
        "type": "object", "required": ["base_url"],
        "properties": {"base_url": {"type": "string"}, "allowed_hosts": {"type": "array"},
                       "private_network": {"type": "boolean"}, "openapi_url": {"type": "string"},
                       "openapi": {"type": "object"}, "default_headers": {"type": "object"},
                       "timeout_ms": {"type": "integer"}, "max_response_bytes": {"type": "integer"},
                       "test_path": {"type": "string"}}}
    #: The web adapter calls any public host.
    public: ClassVar[bool] = False

    def is_public(self, conn) -> bool:
        """Any public host (the web adapter), unless the connection lists its hosts."""
        return self.public and not (conn.config or {}).get("allowed_hosts")

    # ── Sending ─────────────────────────────────────────────────────────

    def _auth(self, conn, secret: Secret, headers: dict, query: list, *, refresh: bool = False) -> None:
        auth = conn.auth or {}
        kind = str(auth.get("kind") or "none")
        if kind in ("none", "") or not secret.reveal():
            return
        if kind == "api_key":
            name = str(auth.get("name") or "X-API-Key")
            if auth.get("in") == "query":
                query.append((name, secret.reveal()))
            else:
                headers[name] = secret.reveal()
        elif kind == "bearer":
            headers["Authorization"] = f"Bearer {secret.reveal()}"
        elif kind == "basic":
            import base64

            user, password = _secret_parts(secret)
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        elif kind == "oauth2_client_credentials":
            headers["Authorization"] = f"Bearer {self._token(conn, secret, refresh=refresh)}"
        else:
            raise egress.EgressError(f"Unknown auth kind '{kind}' on connection {conn.name}.")

    def _token(self, conn, secret: Secret, *, refresh: bool = False) -> str:
        key = (conn.name, _digest(secret.reveal()))
        now = time.monotonic()
        with _tokens_lock:
            hit = _tokens.get(key)
            if hit and hit[1] > now + 30 and not refresh:
                return hit[0]
        auth = conn.auth or {}
        token_url = str(auth.get("token_url") or "")
        if not token_url:
            raise egress.EgressError(f"Connection {conn.name} uses OAuth2 but names no token_url.")
        client_id, client_secret = _secret_parts(secret)
        form = {"grant_type": "client_credentials"}
        for extra in ("scope", "audience"):
            if auth.get(extra):
                form[extra] = str(auth[extra])
        token_host = httpx.URL(token_url).host
        cfg = {**conn.config, "allowed_hosts": [*(conn.config.get("allowed_hosts") or []), token_host]}
        target = egress.check(token_url, cfg)
        with httpx.Client(follow_redirects=False, trust_env=False, timeout=15) as client:
            resp = client.post(target.url, data=form, auth=(client_id, client_secret),
                               headers={**target.headers, "User-Agent": USER_AGENT}, extensions=target.extensions)
        if resp.status_code != 200:
            raise PermissionError(f"The token endpoint refused the client credentials ({resp.status_code}).")
        body = resp.json()
        token = str(body.get("access_token") or "")
        if not token:
            raise PermissionError("The token endpoint returned no access_token.")
        with _tokens_lock:
            _tokens[key] = (token, now + float(body.get("expires_in") or 300))
        return token

    def _send(self, conn, method: str, url: str, *, headers: dict, query: list, body: Any,
              timeout_s: float, has_body: bool, secret_headers: frozenset = frozenset()) -> _Response:
        cfg = conn.config or {}
        max_bytes = int(cfg.get("max_response_bytes") or DEFAULT_MAX_RESPONSE_BYTES)
        auth_host = httpx.URL(url).host
        for hop in range(egress.MAX_REDIRECTS + 1):
            target = egress.check(url, cfg, public=self.is_public(conn))
            send_headers = {"User-Agent": USER_AGENT, **headers, **target.headers}
            if target.host != auth_host:
                # Never carry a credential to another host, whatever header it travels in.
                for name in secret_headers | {"Authorization"}:
                    send_headers.pop(name, None)
            with httpx.Client(follow_redirects=False, trust_env=False, timeout=timeout_s) as client:
                # Raw text or bytes (SOAP's XML) go as they are; anything else as JSON.
                kwargs = ({"content": body} if isinstance(body, (bytes, str)) else {"json": body}) \
                    if has_body else {}
                with client.stream(method, target.url, params=query or None, headers=send_headers,
                                   extensions=target.extensions, **kwargs) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                        if method not in ("GET", "HEAD"):
                            raise egress.EgressError(f"The API redirected a {method} ({resp.status_code}); "
                                                     "writes are not redirected.")
                        url = urljoin(url, resp.headers["location"])
                        query = []
                        continue
                    chunks, size = [], 0
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise OverflowError(f"The response is larger than {max_bytes} bytes.")
                        chunks.append(chunk)
                    raw = b"".join(chunks)
                    hdrs = {k.lower(): v for k, v in resp.headers.items()}
                    text = raw.decode(resp.encoding or "utf-8", errors="replace")
                    parsed: Any = text
                    if "json" in hdrs.get("content-type", "") or text[:1] in ("{", "["):
                        try:
                            parsed = json.loads(text) if text.strip() else None
                        except ValueError:
                            parsed = text
                    return _Response(resp.status_code, hdrs, parsed, size)
        raise egress.EgressError(f"More than {egress.MAX_REDIRECTS} redirects.")

    def build(self, conn, op, args: dict) -> dict:
        """The request ``op`` makes for ``args``, without credentials."""
        d = op.definition or {}
        path = str(d.get("path") or "/")
        query: list = []
        headers = {str(k): str(v) for k, v in ((conn.config or {}).get("default_headers") or {}).items()}
        for p in d.get("params") or []:
            name, where = p.get("name"), p.get("in")
            value = args.get(name)
            if value is None:
                continue
            if where == "path":
                path = path.replace("{" + name + "}", egress.path_value(name, value))
            elif where == "query":
                values = value if isinstance(value, list) else [value]
                rendered = [str(v).lower() if isinstance(v, bool) else
                            json.dumps(v) if isinstance(v, (dict, list)) else str(v) for v in values]
                if isinstance(value, list) and p.get("explode") is False:
                    query.append((name, ",".join(rendered)))
                else:
                    query += [(name, v) for v in rendered]
            elif where == "header":
                text = str(value)
                if "\r" in text or "\n" in text:
                    raise egress.EgressError(f"Header '{name}' may not contain a line break.")
                headers[name] = text
        if "{" in path:
            raise egress.EgressError(f"Path parameter(s) missing in {path}.")
        has_body = bool(d.get("body")) and "body" in args
        return {"method": str(d.get("method") or "GET").upper(), "path": path, "query": query,
                "headers": headers, "body": args.get("body") if has_body else None, "has_body": has_body}

    def _call(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str],
              extra_query: Optional[list] = None, url: Optional[str] = None) -> tuple[_Response, dict]:
        req = self.build(conn, op, args)
        query = req["query"] + list(extra_query or [])
        headers = dict(req["headers"])
        if key and (op.definition or {}).get("keyed"):
            headers["Idempotency-Key"] = key
        cfg = conn.config or {}
        timeout_s = min(float(cfg.get("timeout_ms") or DEFAULT_TIMEOUT_MS), float(ctx.remaining_ms() or 1)) / 1000
        target_url = url or egress.join(str(cfg.get("base_url") or ""), req["path"])
        for attempt in (1, 2):
            auth_headers, auth_query = dict(headers), list(query if not url else [])
            self._auth(conn, secret, auth_headers, auth_query, refresh=attempt == 2)
            resp = self._send(conn, req["method"], target_url, headers=auth_headers, query=auth_query,
                              body=req["body"], timeout_s=max(timeout_s, 0.5), has_body=req["has_body"],
                              secret_headers=frozenset(set(auth_headers) - set(headers)))
            if resp.status == 401 and attempt == 1 and (conn.auth or {}).get("kind") == "oauth2_client_credentials":
                continue
            return resp, req
        return resp, req

    def _guarded(self, fn) -> AdapterResult:
        try:
            return fn()
        except egress.EgressError as e:
            return AdapterResult.error("not_permitted", str(e))
        except PermissionError as e:
            return AdapterResult.error("auth_error", str(e))
        except OverflowError as e:
            return AdapterResult.error("limit_exceeded", str(e))
        except httpx.TimeoutException:
            return AdapterResult.error("timeout", "The API did not answer before the deadline.", retryable=True)
        except httpx.TransportError as e:
            return AdapterResult.error("network_error", f"The API could not be reached: {type(e).__name__}.",
                                       retryable=True)

    # ── The adapter protocol ────────────────────────────────────────────

    def execute(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str]) -> AdapterResult:
        return self._guarded(lambda: self._execute(conn, secret, op, args, ctx, key))

    def _execute(self, conn, secret, op, args, ctx, key) -> AdapterResult:
        started = time.monotonic()
        pagination = (op.definition or {}).get("pagination")
        if pagination and not op.writes:
            return self._paginate(conn, secret, op, args, ctx, pagination, started)
        resp, req = self._call(conn, secret, op, args, ctx, key)
        if not 200 <= resp.status < 300:
            return error_for(resp.status, resp.body, resp.headers)
        effects = [Effect(entity=str((op.definition or {}).get("path") or op.name),
                          action=_ACTIONS.get(req["method"], "send"), count=1)] if op.writes else []
        return AdapterResult(ok=True, data=resp.body, effects=effects,
                             cost=Cost(calls=1, bytes=resp.nbytes, ms=int((time.monotonic() - started) * 1000)))

    def _paginate(self, conn, secret, op, args, ctx, p: dict, started: float) -> AdapterResult:
        kind = str(p.get("kind") or "cursor")
        items_path = str(p.get("items_path") or "")
        max_pages = int(args.get("max_pages") or p.get("max_pages") or DEFAULT_MAX_PAGES)
        items: list = []
        extra: list = []
        url = None
        pages, nbytes, complete = 0, 0, False
        page_no = int(p.get("start") or 1)
        offset = 0
        limit = int(p.get("limit") or 100)
        while pages < max_pages:
            if kind == "page":
                extra = [(str(p.get("page_param") or "page"), str(page_no))]
            elif kind == "offset":
                extra = [(str(p.get("offset_param") or "offset"), str(offset)),
                         (str(p.get("limit_param") or "limit"), str(limit))]
            resp, _ = self._call(conn, secret, op, args, ctx, None, extra_query=extra, url=url)
            if not 200 <= resp.status < 300:
                return error_for(resp.status, resp.body, resp.headers)
            pages += 1
            nbytes += resp.nbytes
            batch = _get(resp.body, items_path) if items_path else resp.body
            batch = batch if isinstance(batch, list) else []
            items += batch
            if kind == "cursor":
                cursor = _get(resp.body, str(p.get("next_path") or "next_cursor"))
                if not cursor:
                    complete = True
                    break
                extra = [(str(p.get("cursor_param") or "cursor"), str(cursor))]
            elif kind == "link":
                nxt = _next_link(resp.headers.get("link", ""))
                if not nxt:
                    complete = True
                    break
                url = urljoin(str((conn.config or {}).get("base_url") or ""), nxt)
            elif kind == "page":
                if not batch:
                    complete = True
                    break
                page_no += 1
            elif kind == "offset":
                if len(batch) < limit:
                    complete = True
                    break
                offset += limit
            else:
                complete = True
                break
        return AdapterResult(ok=True, data={"items": items, "pages": pages, "complete": complete},
                             truncated=not complete,
                             cost=Cost(calls=pages, rows=len(items), bytes=nbytes,
                                       ms=int((time.monotonic() - started) * 1000)))

    def execute_many(self, conn, secret, items: list, ctx, transaction: bool) -> list:
        if transaction:
            return [AdapterResult.error("not_permitted", "An HTTP API cannot run several calls in one transaction.")
                    for _ in items]
        return [self.execute(conn, secret, op, args, ctx, None) for op, args in items]

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        """A write in a dry run: the request it would send, checked, not sent."""
        try:
            req = self.build(conn, op, args)
            egress.join(str((conn.config or {}).get("base_url") or ""), req["path"])
        except egress.EgressError as e:
            return AdapterResult.error("not_permitted", str(e))
        return AdapterResult(ok=True, data={"simulated": True, "request": self.canonical_request(op, args)},
                             effects=[Effect(entity=str((op.definition or {}).get("path") or op.name),
                                             action=_ACTIONS.get(req["method"], "send"), count=1)])

    def probe(self, conn, secret, op, args, ctx) -> Optional[bool]:
        return None

    def check_output(self, op, data: Any) -> list[str]:
        schema = op.output_schema or {}
        if not schema or (op.definition or {}).get("pagination"):
            return []
        from jsonschema import Draft202012Validator

        try:
            errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda e: list(e.path))
        except Exception:  # noqa: BLE001 — an unreadable schema is not the call's fault
            return []
        return [f"{'.'.join(str(p) for p in e.path) or '(root)'}: {e.message[:200]}" for e in errors[:5]]

    def canonical_request(self, op, args: dict) -> dict:
        d = op.definition or {}
        try:
            class _C:  # build() reads only config.default_headers, which is not part of the request identity
                config: dict = {}
            req = self.build(_C, op, args)
            return {"method": req["method"], "path": req["path"], "query": sorted(req["query"]),
                    "body": req["body"]}
        except egress.EgressError:
            return {"method": str(d.get("method") or "GET").upper(), "path": d.get("path"), "args": args}

    def secret_values(self, secret: Secret) -> dict[str, str]:
        if not secret.reveal():
            return {}
        out = {secret.name: secret.reveal()}
        user, password = _secret_parts(secret)
        if password and len(password) >= 4:
            out[f"{secret.name}:password"] = password
        digest = _digest(secret.reveal())
        with _tokens_lock:
            for (_, d), (token, _) in _tokens.items():
                if d == digest:
                    out[f"{secret.name}:token"] = token
        return out

    def test(self, conn, secret: Secret) -> TestResult:
        cfg = conn.config or {}
        started = time.monotonic()

        class _Op:
            name, writes, definition, output_schema = "test", False, {
                "method": "GET", "path": str(cfg.get("test_path") or "/")}, {}

        class _Ctx:
            @staticmethod
            def remaining_ms() -> int:
                return 10_000

        result = self._guarded(lambda: self._test(conn, secret, _Op, _Ctx))
        ms = int((time.monotonic() - started) * 1000)
        if result.ok or result.error_type in ("not_found", "validation_error"):
            return TestResult(True, f"{conn.name} answered.", ms)
        return TestResult(False, result.message, ms)

    def _test(self, conn, secret, op, ctx) -> AdapterResult:
        resp, _ = self._call(conn, secret, op, {}, ctx, None)
        return AdapterResult(ok=True) if resp.status < 400 else error_for(resp.status, resp.body, resp.headers)

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        """The operations the connection's OpenAPI document describes."""
        from app.gateway.adapters import openapi

        cfg = conn.config or {}
        doc = cfg.get("openapi")
        if not isinstance(doc, dict):
            location = str(cfg.get("openapi_url") or "")
            if not location:
                raise openapi.OpenApiError(f"Connection {conn.name} has no openapi_url or inline openapi document.")

            class _Op:
                name, writes, output_schema = "openapi", False, {}
                definition = {"method": "GET", "path": "/"}

            class _Ctx:
                @staticmethod
                def remaining_ms() -> int:
                    return 20_000

            url = location if "://" in location else egress.join(str(cfg.get("base_url") or ""), location)
            result: dict = {}

            def fetch():
                resp, _ = self._call(conn, secret, _Op, {}, _Ctx, None, url=url)
                if resp.status != 200:
                    return error_for(resp.status, resp.body, resp.headers)
                result["doc"] = resp.body
                return AdapterResult(ok=True)

            outcome = self._guarded(fetch)
            if not outcome.ok:
                raise openapi.OpenApiError(f"The API description could not be read: {outcome.message}")
            doc = result["doc"]
            if isinstance(doc, str):
                import yaml

                doc = yaml.safe_load(doc)
        return {"operations": openapi.operations(doc), "title": str(((doc or {}).get("info") or {}).get("title") or "")}

    def builtin_operations(self, conn) -> list:
        return []


def _next_link(header: str) -> Optional[str]:
    for part in header.split(","):
        if 'rel="next"' in part or "rel=next" in part:
            start, end = part.find("<"), part.find(">")
            if 0 <= start < end:
                return part[start + 1:end]
    return None
