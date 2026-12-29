"""
The log of one Refine-with-AI turn: what each layer did, how long it took, and
every warning on the way.

It goes three places: the server log (one searchable prefix per turn,
``refine <workflow> [<id>]``), the revision's record — so the chat can show it
long after the run is gone — and nowhere else. Built as a sink in front of the
turn's event queue, so no layer has to know about it.
"""

from __future__ import annotations

import json
import logging
import time
from contextvars import ContextVar
from typing import Any, Optional

logger = logging.getLogger(__name__)

MAX_ROWS = 200
_CURRENT: ContextVar[Optional["TurnLog"]] = ContextVar("refine_turn_log", default=None)


class TurnLog:
    """``rows``: ``{"ms", "level", "message"}``, ``ms`` counted from the start of the turn."""

    def __init__(self, workflow_name: str, ref: str, inner: Any = None):
        self.rows: list[dict] = []
        self._inner = inner
        self._labels: dict[str, str] = {}
        self._prefix = f"refine {workflow_name} [{ref}]"
        self._started = time.monotonic()
        self._last_status = ""

    # ── Writing ─────────────────────────────────────────────────────────

    def add(self, level: str, message: str) -> None:
        message = " ".join(str(message or "").split())[:600]
        if not message or (self.rows and self.rows[-1]["message"] == message):
            return
        if len(self.rows) >= MAX_ROWS:
            # The end of a turn says how it went: drop from the middle, not the end.
            del self.rows[MAX_ROWS // 2]
        self.rows.append({"ms": round((time.monotonic() - self._started) * 1000), "level": level,
                          "message": message})

    def say(self, level: str, message: str) -> None:
        """A row, and the same line in the server log."""
        self.add(level, message)
        logger.log(logging.getLevelName(level.upper()), "%s %s", self._prefix, message)

    # ── The event queue's side ──────────────────────────────────────────

    def put_nowait(self, sse) -> None:
        self._read(sse.event, sse.data)
        if self._inner is not None:
            self._inner.put_nowait(sse)
        else:
            from app import progress

            progress.pipeline_event(sse.event, sse.data)

    def __getattr__(self, name: str):
        # Whatever else the run's queue offers (``ask``, ``emit``) still works.
        inner = self.__dict__.get("_inner")
        if inner is None or name.startswith("__"):
            raise AttributeError(name)
        return getattr(inner, name)

    def _read(self, event: str, data: Any) -> None:
        if isinstance(data, str) and event in ("pipeline", "layer"):
            try:
                data = json.loads(data)
            except ValueError:
                return
        if event == "pipeline" and isinstance(data, dict):
            self._labels = {str(x.get("name")): str(x.get("label") or x.get("name"))
                            for x in data.get("layers") or [] if isinstance(x, dict)}
        elif event == "layer" and isinstance(data, dict):
            state, name = data.get("state"), str(data.get("name"))
            if state not in ("completed", "failed"):
                return
            took = f" ({float(data['ms']) / 1000:.1f} s)" if data.get("ms") is not None else ""
            said = data.get("error") or data.get("summary") or ("done" if state == "completed" else "failed")
            self.say("error" if state == "failed" else "info", f"{self._labels.get(name, name)}{took}: {said}")
        elif event == "status" and isinstance(data, str):
            self.add("info", data)


class _Warnings(logging.Handler):
    """The app's own warnings while a turn runs — a slow model, a source that could not be read."""

    def emit(self, record: logging.LogRecord) -> None:
        log = _CURRENT.get()
        if log is None or not record.name.startswith("app.") or record.name == __name__:
            return
        try:
            log.add(record.levelname.lower(), record.getMessage())
        except Exception:  # noqa: BLE001 — logging never breaks what it logs
            pass


_handler: Optional[_Warnings] = None


def start(log: TurnLog):
    """Collect the app's warnings into ``log`` until ``stop`` is given the token."""
    global _handler
    if _handler is None:
        _handler = _Warnings(level=logging.WARNING)
        logging.getLogger().addHandler(_handler)
    return _CURRENT.set(log)


def stop(token) -> None:
    _CURRENT.reset(token)
