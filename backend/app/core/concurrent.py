"""
Concurrent — lanes of layers that run at the same time on one shared context.

``ParallelGroup`` gives each branch a copy of the context and merges them back,
which replaces whole fields: unusable for workflow layers that each fill in a
part of the same spec. A ``Concurrent`` group instead runs each lane — a short
sequence of layers — on the *same* context, all on one event loop. That is safe
only when the lanes do not touch each other's data, so every layer in a group
declares what it ``reads``, ``writes`` and ``appends`` (to a shared, append-only
list such as the build issues), and the group refuses to be built when one
lane writes what another reads or writes (:func:`clashes`).

While a group runs:

* each layer is announced and settled on the timeline like any other, and each
  lane as a whole (``<group>:<lane>``);
* questions to the user are asked one at a time (``LiveRun.ask`` holds a lock)
  and carry the lane that asked (:func:`current_lane`);
* a lane that fails stops every lane from *starting* another layer; the layer
  each is in finishes, so nothing is left half-created and unrecorded;
* a rollback the user chooses in a lane is deferred (:func:`defer_rollback`)
  until every lane has stopped — removing what the plan created while another
  lane is still creating would leave its newest items behind;
* a rewind a lane's layer asks for is handed to the pipeline as the group's,
  which re-runs the whole group from its snapshot.

``PIPELINE_PARALLEL`` off runs the lanes one after another, in order: exactly
the sequential chain the group replaced.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextvars import ContextVar
from itertools import combinations
from typing import Optional

from app.core.context import PipelineContext
from app.core.layer import Layer, NextFn

logger = logging.getLogger(__name__)

_LANE: ContextVar[Optional[str]] = ContextVar("pipeline_lane", default=None)
_GROUP: ContextVar[Optional["_GroupRun"]] = ContextVar("pipeline_concurrent_group", default=None)


def in_group() -> bool:
    """True inside a running :class:`Concurrent` group."""
    return _GROUP.get() is not None


def current_lane() -> Optional[str]:
    """The label of the lane the caller runs in, or None outside a group."""
    return _LANE.get()


class _GroupRun:
    def __init__(self) -> None:
        self.stop = False
        self.error: Optional[BaseException] = None
        self.rollback: Optional[str] = None
        self.rewind: Optional[dict] = None
        self.halted = False


def defer_rollback(ctx: PipelineContext, reason: str) -> bool:
    """Inside a running group: note the rollback, stop the lanes, and say so.

    The caller (``plan_control.roll_back_plan``) then returns at once; the
    group rolls back for real once every lane has stopped.
    """
    group = _GROUP.get()
    if group is None:
        return False
    group.rollback = group.rollback or reason
    group.stop = True
    ctx.error = f"Rolling back at your request ({reason})…"
    return True


class Lane:
    """A named sequence of layers, run in order inside a :class:`Concurrent` group."""

    def __init__(self, name: str, label: str, layers: list[Layer]):
        self.name = name
        self.label = label
        self.layers = layers

    def reads(self) -> set[str]:
        return set().union(*(set(getattr(l, "reads", ()) or ()) for l in self.layers))

    def writes(self) -> set[str]:
        return set().union(*(set(getattr(l, "writes", ()) or ()) for l in self.layers))


def clashes(lanes: list[Lane]) -> list[str]:
    """Why these lanes cannot run together: each pair's overlapping data."""
    problems = []
    for lane in lanes:
        for layer in lane.layers:
            if not (getattr(layer, "reads", ()) or getattr(layer, "writes", ())):
                problems.append(f"layer '{layer.name}' (lane '{lane.name}') declares nothing it reads "
                                "or writes, so it cannot be shown to be independent")
    for a, b in combinations(lanes, 2):
        for res in sorted(a.writes() & (b.reads() | b.writes())):
            problems.append(f"lane '{a.name}' writes '{res}', which lane '{b.name}' also uses")
        for res in sorted(b.writes() & a.reads() - a.writes()):
            problems.append(f"lane '{b.name}' writes '{res}', which lane '{a.name}' reads")
    return problems


class Concurrent(Layer):
    """Lanes of layers that run at the same time; ``next`` once all have finished."""

    def __init__(self, name: str, lanes: list[Lane], *, label: str = "", detail: str = ""):
        found = clashes(lanes)
        if found:
            raise ValueError(f"Concurrent group '{name}' is not safe: " + "; ".join(found))
        self.name = name
        self.lanes = lanes
        self.label = label
        self.detail = detail
        #: Snapshotted by the pipeline when a layer inside can be rewound to.
        self.rewindable = any(getattr(l, "rewindable", False) for l in self.layers)

    @property
    def layers(self) -> list[Layer]:
        return [layer for lane in self.lanes for layer in lane.layers]

    def lane_id(self, lane: Lane) -> str:
        return f"{self.name}:{lane.name}"

    def describe(self) -> dict:
        entry = super().describe()
        entry["concurrent"] = [{"name": self.lane_id(lane), "label": lane.label, "detail": "",
                                "lane": True, "children": [l.describe() for l in lane.layers]}
                               for lane in self.lanes]
        return entry

    def should_run(self, ctx: PipelineContext) -> bool:
        return self.enabled

    async def process(self, ctx: PipelineContext, next: NextFn) -> PipelineContext:
        from app.config import settings
        from app.core.stages import REWIND_KEY

        group = _GroupRun()
        token = _GROUP.set(group)
        try:
            if getattr(settings, "PIPELINE_PARALLEL", True):
                await asyncio.gather(*(self._run_lane(ctx, lane, group) for lane in self.lanes))
            else:
                for lane in self.lanes:
                    await self._run_lane(ctx, lane, group)
        finally:
            _GROUP.reset(token)

        if group.rollback:
            from app.layers.workflow import plan_control

            ctx.error = None   # set to stop the lanes; the rollback sets its own message
            await plan_control.roll_back_plan(ctx, group.rollback)
        if group.error is not None:
            raise group.error
        if group.rewind is not None:
            # The pipeline handles a rewind asked for by the layer it ran: this group.
            ctx.metadata[REWIND_KEY] = {**group.rewind, "from": self.name}
            return ctx
        if group.halted:
            return ctx
        return await next(ctx)

    async def _run_lane(self, ctx: PipelineContext, lane: Lane, group: _GroupRun) -> None:
        from app.core.stages import REWIND_KEY
        from app.observability import tracing

        lane_token = _LANE.set(lane.label)
        lane_id = self.lane_id(lane)
        started_lane = time.monotonic()
        ctx.emit_layer(lane_id, "active")
        failed = False
        try:
            for layer in lane.layers:
                if group.stop or group.halted or group.rewind is not None or not layer.should_run(ctx):
                    ctx.emit_layer(layer.name, "skipped")
                    continue
                ctx.emit_layer(layer.name, "active")
                started = time.monotonic()
                handed_off = False

                async def _handoff(c: PipelineContext) -> PipelineContext:
                    nonlocal handed_off
                    handed_off = True
                    return c

                with tracing.span(f"layer {layer.name}", kind="layer",
                                  attrs={"app.layer.name": layer.name, "app.layer.group": self.name,
                                         "app.layer.lane": lane.name}) as span:
                    try:
                        await layer.process(ctx, _handoff)
                    except Exception as e:  # noqa: BLE001 — re-raised by the group once all lanes stop
                        logger.exception("Layer '%s' failed in lane '%s' of '%s'", layer.name, lane.name, self.name)
                        ctx.emit_layer(layer.name, "failed", ms=(time.monotonic() - started) * 1000,
                                       error=str(e))
                        tracing.mark_error(span, e)
                        group.error = group.error or e
                        group.stop = True
                        failed = True
                        break
                    ms = (time.monotonic() - started) * 1000
                    summary = ctx.layer_summary(layer.name)
                    ctx.emit_layer(layer.name, "completed", ms=ms, summary=summary)
                    tracing.set_attrs(span, {"app.layer.state": "completed",
                                             "app.layer.duration_ms": round(ms, 1),
                                             "app.layer.summary": summary or None})
                request = ctx.metadata.pop(REWIND_KEY, None)
                if request and request.get("from") == layer.name:
                    group.rewind = group.rewind or request
                    group.stop = True
                    break
                if not handed_off:
                    # It ended the run here, as a layer of the main chain may.
                    group.halted = True
                    group.stop = True
                    break
                if ctx.error:
                    group.stop = True
        finally:
            ctx.emit_layer(lane_id, "failed" if failed else "completed",
                           ms=(time.monotonic() - started_lane) * 1000)
            _LANE.reset(lane_token)
