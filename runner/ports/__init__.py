"""
The Ports SDK — the only way generated code reaches a system (design §5.4).

A code step is written as::

    from ports import Ports

    def run(inputs: dict, ports: Ports) -> dict:
        shipment = ports.db.call("O2C_DB.fetch_shipment", {"shipment_no": inputs["shipment_no"]})
        if not shipment.ok:
            return {"status": "error", "error_type": shipment.error_type, "message": shipment.message}
        ...

Every ``call`` goes to the Connection Gateway with the run token the runner was
given; the gateway checks the grant, mode, copy and limits again, so nothing
here is a security boundary — it is the contract, and it fails fast:

* a ``ref`` outside the step's grant returns ``Result(ok=False,
  error_type="not_permitted")`` without a network call;
* the same write made twice in one invocation without distinct ``item_key``\\ s
  raises :class:`PortUsageError` — a programming error that must fail
  verification, not be silently deduplicated;
* system failures never raise: they come back as ``Result(ok=False, …)`` with
  the gateway's ``error_type`` and ``retryable`` flag.

``ports.clock`` is the run's clock: frozen at the scenario's ``as_of`` in
copy, replay and simulate modes, real time when live. ``ports.random`` is
seeded per run. Generated code must use them instead of ``datetime.now()``
and ``random`` (the verifier rejects those).

Standard library only, synchronous, no state between invocations.
"""

from __future__ import annotations

import http.client
import json
import random as _random
import time
import uuid
from datetime import date, datetime, timezone
from typing import Any, Iterator, Optional
from urllib.parse import urlsplit

__all__ = ["Ports", "Result", "PortUsageError", "WRITE_EFFECTS", "PROVENANCE_ORDER"]

#: Effects that change something outside the step.
WRITE_EFFECTS = frozenset({"write", "external"})

#: Strongest first. A step's result carries the weakest of its calls (design §4.7.3).
PROVENANCE_ORDER = ("live", "copy", "replay", "simulated")


class PortUsageError(Exception):
    """The code used a port wrongly (a repeated write without an item key)."""


class Result:
    """The outcome of one port call. Truthy when it succeeded."""

    __slots__ = ("ok", "data", "error_type", "message", "retryable", "provenance", "envelope")

    def __init__(self, ok: bool, data: Any = None, error_type: Optional[str] = None, message: str = "",
                 retryable: bool = False, provenance: str = "live", envelope: Optional[dict] = None):
        self.ok = ok
        self.data = data
        self.error_type = error_type
        self.message = message
        self.retryable = retryable
        self.provenance = provenance
        self.envelope = envelope or {}

    def __bool__(self) -> bool:
        return self.ok

    def __repr__(self) -> str:
        if self.ok:
            return f"Result(ok=True, provenance={self.provenance!r})"
        return f"Result(ok=False, error_type={self.error_type!r}, message={self.message!r})"

    def error_envelope(self) -> dict:
        """The error envelope a step returns when it cannot continue without this call."""
        return {"status": "error", "error_type": self.error_type or "upstream_error",
                "message": self.message, "detail": self.envelope.get("detail")}

    @classmethod
    def from_envelope(cls, envelope: Any) -> "Result":
        if not isinstance(envelope, dict):
            return cls(False, error_type="internal_error", message="The gateway's answer was not an envelope.")
        provenance = str(envelope.get("provenance") or "live")
        if envelope.get("status") == "success":
            return cls(True, data=envelope.get("data"), provenance=provenance, envelope=envelope)
        return cls(False, error_type=str(envelope.get("error_type") or "upstream_error"),
                   message=str(envelope.get("message") or ""), retryable=bool(envelope.get("retryable")),
                   provenance=provenance, envelope=envelope)


class _Transport:
    """POST /v1/invoke to the gateway with the run token."""

    def __init__(self, url: Optional[str], token: Optional[str], deadline_ms: int = 0,
                 timeout_seconds: float = 30.0):
        self.url = (url or "").rstrip("/")
        self.token = token or ""
        self.deadline_ms = int(deadline_ms or 0)
        self.timeout_seconds = float(timeout_seconds)

    def invoke(self, ref: str, args: dict, item_key: Optional[str]) -> dict:
        if not self.url or not self.token:
            return {"status": "error", "error_type": "configuration_error", "retryable": False,
                    "message": "This step was given no gateway: it cannot call systems."}
        parts = urlsplit(self.url)
        body = json.dumps({"call_id": uuid.uuid4().hex, "ref": ref, "args": args, "item_key": item_key,
                           "deadline_ms": self.deadline_ms or None}, default=str).encode("utf-8")
        timeout = self.timeout_seconds
        if self.deadline_ms:
            timeout = max(0.5, min(timeout, self.deadline_ms / 1000 - time.time()))
        conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(parts.hostname, parts.port, timeout=timeout)
        try:
            conn.request("POST", f"{parts.path}/v1/invoke", body=body,
                         headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
            response = conn.getresponse()
            raw = response.read()
        except TimeoutError:
            return {"status": "error", "error_type": "timeout", "retryable": True,
                    "message": f"The gateway did not answer {ref} before the deadline."}
        except OSError as e:
            return {"status": "error", "error_type": "network_error", "retryable": True,
                    "message": f"Could not reach the gateway: {type(e).__name__}."}
        finally:
            conn.close()
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return {"status": "error", "error_type": "internal_error", "retryable": False,
                    "message": f"The gateway answered {response.status} with something that is not JSON."}


class _Port:
    """One kind of system: data, API, files … All share the grant and the call log."""

    def __init__(self, ports: "Ports", kind: str):
        self._ports = ports
        self._kind = kind

    def call(self, ref: str, args: Optional[dict] = None, *, item_key: Optional[str] = None) -> Result:
        return self._ports._call(self._kind, ref, args or {}, item_key)


class ApiPort(_Port):
    def paginate(self, ref: str, args: Optional[dict] = None, *, max_items: int = 1000,
                 items_field: str = "items", cursor_field: str = "next_cursor",
                 cursor_arg: str = "cursor") -> Iterator[dict]:
        """Every item of a paginated read, up to ``max_items``. Stops at the first failure."""
        args = dict(args or {})
        seen = 0
        while seen < max_items:
            page = self.call(ref, args)
            if not page.ok or not isinstance(page.data, dict):
                return
            for item in page.data.get(items_field) or []:
                yield item
                seen += 1
                if seen >= max_items:
                    return
            cursor = page.data.get(cursor_field)
            if not cursor:
                return
            args[cursor_arg] = cursor


class ClockPort:
    """The run's clock. Frozen at ``as_of`` outside live runs."""

    def __init__(self, as_of: Optional[str]):
        self._frozen: Optional[datetime] = None
        if as_of:
            text = str(as_of).replace("Z", "+00:00")
            frozen = datetime.fromisoformat(text)
            self._frozen = frozen if frozen.tzinfo else frozen.replace(tzinfo=timezone.utc)

    @property
    def frozen(self) -> bool:
        return self._frozen is not None

    def now(self) -> datetime:
        """An aware datetime in UTC."""
        return self._frozen or datetime.now(timezone.utc)

    def today(self) -> date:
        return self.now().date()

    def now_iso(self) -> str:
        return self.now().isoformat().replace("+00:00", "Z")


class RandomPort:
    """Seeded per run, so a test run is repeatable."""

    def __init__(self, seed: Any):
        self._rng = _random.Random(seed)

    def random(self) -> float:
        return self._rng.random()

    def randint(self, a: int, b: int) -> int:
        return self._rng.randint(a, b)

    def choice(self, seq):
        return self._rng.choice(seq)

    def uuid(self) -> str:
        return str(uuid.UUID(int=self._rng.getrandbits(128), version=4))


class LogPort:
    """Structured log lines that go to the run's trace (at most 200 kept)."""

    def __init__(self):
        self.lines: list[dict] = []

    def _add(self, level: str, message: str, fields: dict) -> None:
        if len(self.lines) < 200:
            self.lines.append({"level": level, "message": str(message)[:1000],
                               **{k: v for k, v in list(fields.items())[:10]}})

    def info(self, message: str, **fields) -> None:
        self._add("info", message, fields)

    def warning(self, message: str, **fields) -> None:
        self._add("warning", message, fields)

    def error(self, message: str, **fields) -> None:
        self._add("error", message, fields)


class Ports:
    """What one invocation of a code step may use. Made fresh for every invocation."""

    def __init__(self, *, gateway_url: Optional[str] = None, token: Optional[str] = None,
                 grant: Optional[dict] = None, mode: str = "live", as_of: Optional[str] = None,
                 seed: Any = 0, deadline_ms: int = 0, transport: Any = None):
        #: ``{ref: effect}`` — the operations this step may call.
        self._grant = dict(grant or {})
        self._transport = transport or _Transport(gateway_url, token, deadline_ms)
        self._writes: set = set()
        self.mode = mode
        self.calls: list[dict] = []
        self.db = _Port(self, "db")
        self.api = ApiPort(self, "api")
        self.files = _Port(self, "files")
        self.mail = _Port(self, "mail")
        self.queue = _Port(self, "queue")
        self.web = _Port(self, "web")
        self.clock = ClockPort(as_of if mode != "live" else None)
        self.random = RandomPort(seed)
        self.log = LogPort()

    def _call(self, kind: str, ref: str, args: dict, item_key: Optional[str]) -> Result:
        started = time.monotonic()
        if not isinstance(args, dict):
            result = Result(False, error_type="validation_error", message=f"{ref}: args must be an object.")
        elif ref not in self._grant:
            result = Result(False, error_type="not_permitted",
                            message=f"This step may not call {ref}; it may call: "
                                    f"{', '.join(sorted(self._grant)) or 'nothing'}.")
        else:
            if self._grant[ref] in WRITE_EFFECTS:
                marker = (ref, item_key)
                if marker in self._writes:
                    raise PortUsageError(
                        f"{ref} was called twice in one step without distinct item_key values. Pass "
                        f"item_key=<the item's business key> for a write repeated per item.")
                self._writes.add(marker)
            result = Result.from_envelope(self._transport.invoke(ref, args, item_key))
        self.calls.append({"port": kind, "ref": ref, "status": "success" if result.ok else "error",
                           "error_type": result.error_type, "provenance": result.provenance,
                           "ms": int((time.monotonic() - started) * 1000)})
        return result

    def provenance(self) -> Optional[str]:
        """The weakest provenance among the calls made; None when no call reached a system."""
        seen = [c["provenance"] for c in self.calls if c["status"] == "success"
                and c["provenance"] in PROVENANCE_ORDER]
        if not seen:
            return None
        return max(seen, key=PROVENANCE_ORDER.index)
