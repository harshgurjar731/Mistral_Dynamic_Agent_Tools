"""
The adapter protocol (design §4.5).

Phase 1 note: adapter methods are synchronous. The gateway core runs each call
in a worker thread (``client.invoke`` awaits ``asyncio.to_thread``), because
the only adapter so far — SQL — drives blocking SQLAlchemy drivers. An
adapter with a native async client (HTTP, phase 4) runs its coroutine to
completion inside that thread. The method set and meanings are the design's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar, Optional, Protocol

from app.gateway.context import CallContext
from app.gateway.envelope import AdapterResult


class Secret:
    """A resolved credential. ``str()`` and ``repr()`` never show the value;
    adapters read it with :meth:`reveal` and must not log it."""

    __slots__ = ("name", "_value")

    def __init__(self, name: str, value: str):
        self.name = name
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"<secret {self.name}>"

    __str__ = __repr__

    def __reduce__(self):  # never pickled with its value
        raise TypeError("A Secret cannot be serialised.")


@dataclass
class TestResult:
    ok: bool
    message: str = ""
    latency_ms: int = 0
    detail: dict = field(default_factory=dict)


class Adapter(Protocol):
    kind: ClassVar[str]
    config_schema: ClassVar[dict]
    #: "transactions", "keyed_idempotency", "pagination", "streaming", "copy", "discover"
    supports: ClassVar[frozenset]

    def test(self, conn, secret: Secret) -> TestResult: ...

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict: ...

    def builtin_operations(self, conn) -> list: ...

    def execute(self, conn, secret: Secret, op, args: dict, ctx: CallContext,
                key: Optional[str]) -> AdapterResult: ...

    def execute_many(self, conn, secret: Secret, items: list, ctx: CallContext,
                     transaction: bool) -> list[AdapterResult]: ...

    def simulate(self, conn, secret: Secret, op, args: dict, ctx: CallContext) -> AdapterResult: ...

    def probe(self, conn, secret: Secret, op, args: dict, ctx: CallContext) -> Optional[bool]: ...

    def check_output(self, op, data: Any) -> list[str]: ...

    def canonical_request(self, op, args: dict) -> dict: ...

    def secret_values(self, secret: Secret) -> dict[str, str]: ...
