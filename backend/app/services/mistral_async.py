"""
Await a Mistral SDK call without parking a thread on it.

Every SDK operation has a native coroutine twin: ``client.chat.complete`` and
``client.chat.complete_async``, ``client.beta.agents.get`` and
``client.beta.agents.get_async``. The backend used to run the sync method in
``asyncio.to_thread``, which holds one thread of the default pool (a few dozen
threads at most) for the whole model call — minutes for a slow model. Parallel
steps, concurrent users and the hedge race then queued for threads instead of
waiting on the network.

:func:`call` takes the sync method as written at the call site and awaits its
``*_async`` twin when there is one. Anything else — a test double, a plain
function, a partial — still runs in a thread, so callers never need to know
which kind of client they hold.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from typing import Any, Callable


def async_twin(fn: Callable[..., Any]) -> Callable[..., Any] | None:
    """The coroutine twin of a bound SDK method, or None when it has none."""
    owner = getattr(fn, "__self__", None)
    name = getattr(fn, "__name__", "")
    if owner is None or not name or name.endswith("_async"):
        return None
    twin = getattr(owner, f"{name}_async", None)
    return twin if twin is not None and inspect.iscoroutinefunction(twin) else None


async def call(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """``await fn(*args, **kwargs)``: natively when ``fn`` has an async twin, else in a thread."""
    if isinstance(fn, functools.partial):
        return await call(fn.func, *fn.args, *args, **{**fn.keywords, **kwargs})
    twin = async_twin(fn)
    if twin is not None:
        return await twin(*args, **kwargs)
    return await asyncio.to_thread(fn, *args, **kwargs)
