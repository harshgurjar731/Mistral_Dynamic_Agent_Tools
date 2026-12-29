"""Local conversations: chats with agents that are not served on Mistral.

Mistral 2.0, the user's decisions: an unserved agent's chat is kept in this
backend's database, with our own ids (``lconv_<hex>``), full history, and the
older turns summarised. Every turn is one stateless Mistral call made with the
agent's stored definition — ``beta.conversations.start(model=…,
instructions=…, tools=…, inputs=<history + new turn>, store=False)`` — so
Mistral keeps nothing, and built-in tools (web search, document library…)
still work. An agent on the Agents SDK (an OpenAI or Anthropic model) runs a
turn on the SDK in this process instead.

**How context reaches the agent**

* Served on Mistral: Mistral keeps the conversation; each turn appends to it by
  its ``conversation_id`` (unchanged behaviour).
* Not served: the stored entries are replayed on every turn. Once a chat grows
  past ``LOCAL_CHAT_MAX_ENTRIES`` the older part is summarised into the
  instructions and only the recent entries are replayed.

**Switching mid-chat** (history is carried over both ways):

* local → served: the next turn starts a Mistral conversation with the served
  agent, seeded with the replayed history; later turns append to it. The app
  keeps using the local id.
* served → local: a Mistral conversation whose agent is no longer served has
  its history read from Mistral into a new local conversation, which carries
  the Mistral id as ``remote_conversation_id`` so the old id keeps working.

:class:`LocalAwareClient` wraps a Mistral client so ``beta.conversations``
does all of this; the chat pipeline (``layers/execution_layer.py``) uses it in
place of the plain client and is otherwise unchanged.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from types import SimpleNamespace
from typing import Any, Iterator, Optional

from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.sql import func

from app.database import Base, SessionLocal

logger = logging.getLogger(__name__)

PREFIX = "lconv_"
#: The entry types kept and replayed; built-in tool runs and handoffs are
#: already reflected in the assistant's answer.
_KEPT = ("message.input", "message.output", "function.call", "function.result")
_FIELDS = {
    "message.input": ("role", "content"),
    "message.output": ("role", "content"),
    "function.call": ("tool_call_id", "name", "arguments"),
    "function.result": ("tool_call_id", "result"),
}


class LocalConversation(Base):
    __tablename__ = "local_conversations"
    #: The workspace that owns the row (app.auth.scoping).
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(String, primary_key=True)                     # lconv_<hex>
    #: The agent as the app names it (local id, or Mistral id for older agents).
    agent_id = Column(String, nullable=False, index=True)
    name = Column(String, nullable=True)
    #: The Mistral conversation this chat continues on (agent served) or was
    #: imported from (agent unserved since).
    remote_conversation_id = Column(String, nullable=True, index=True)
    #: The Mistral agent ``remote_conversation_id`` belongs to.
    remote_agent_id = Column(String, nullable=True)
    #: Summary of the entries up to ``summarised_upto`` (exclusive seq).
    summary = Column(Text, nullable=True)
    summarised_upto = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())


class LocalConversationEntry(Base):
    __tablename__ = "local_conversation_entries"
    workspace_id = Column(String, nullable=True, index=True)

    id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(String, nullable=False, index=True)
    seq = Column(Integer, nullable=False)
    entry_json = Column(Text, nullable=False)
    created_at = Column(DateTime, server_default=func.now())


def is_local(conversation_id: Optional[str]) -> bool:
    return str(conversation_id or "").startswith(PREFIX)


def _settings():
    from app.config import settings

    return settings


_tables_ready = False


def _session():
    """A session; the two tables are created on first use in a process that
    did not run ``db_setup.prepare_database`` (they are new in Mistral 2.0)."""
    global _tables_ready
    if SessionLocal is None:
        raise RuntimeError("The database is not configured")
    db = SessionLocal()
    if not _tables_ready:
        Base.metadata.create_all(db.get_bind(), tables=[LocalConversation.__table__,
                                                       LocalConversationEntry.__table__])
        _tables_ready = True
    return db


# ── Entries ─────────────────────────────────────────────────────────────────


def _dump(value: Any) -> Any:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True, exclude_none=True)
    if not isinstance(value, (dict, list, str, int, float, bool)) and hasattr(value, "__dict__"):
        return {k: _dump(v) for k, v in vars(value).items() if not k.startswith("_")}
    return value


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for part in content or []:
        part = _dump(part)
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, dict) and isinstance(part.get("text"), str):
            parts.append(part["text"])
    return "".join(parts)


def clean_entry(entry: Any) -> Optional[dict]:
    """An output or input entry as it can be replayed: no ids, no timestamps.

    Mistral refuses replayed entries that carry ids ("Input entries send by
    the user can't specify ids").
    """
    data = _dump(entry)
    if not isinstance(data, dict):
        return None
    kind = data.get("type") or ("message.input" if data.get("role") == "user" else None)
    if kind not in _KEPT:
        return None
    out = {"type": kind, **{k: data[k] for k in _FIELDS[kind] if data.get(k) is not None}}
    if kind == "message.output":
        out["role"] = "assistant"
        out["content"] = _text(data.get("content"))
    if kind == "message.input":
        out["role"] = data.get("role") or "user"
        content = data.get("content")
        out["content"] = content if isinstance(content, str) else [_dump(c) for c in content or []]
    if kind == "function.result" and not isinstance(out.get("result"), str):
        out["result"] = json.dumps(out.get("result"), default=str)
    return out


def normalise_inputs(inputs: Any) -> list[dict]:
    """What a caller passes as ``inputs`` (a string, messages, results), as entries."""
    if isinstance(inputs, str):
        return [{"type": "message.input", "role": "user", "content": inputs}]
    out = []
    for item in inputs or []:
        entry = clean_entry(item)
        if entry is not None:
            out.append(entry)
    return out


# ── Store ───────────────────────────────────────────────────────────────────


def _as_dict(row: LocalConversation) -> dict:
    return {"id": row.id, "agent_id": row.agent_id, "name": row.name,
            "remote_conversation_id": row.remote_conversation_id,
            "remote_agent_id": row.remote_agent_id, "summary": row.summary,
            "summarised_upto": row.summarised_upto or 0,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "local": True}


def create(agent_id: str, *, name: Optional[str] = None,
           remote_conversation_id: Optional[str] = None) -> dict:
    with _session() as db:
        row = LocalConversation(id=f"{PREFIX}{uuid.uuid4().hex}", agent_id=agent_id, name=name,
                                remote_conversation_id=remote_conversation_id, summarised_upto=0)
        db.add(row)
        db.commit()
        db.refresh(row)
        return _as_dict(row)


def get(conversation_id: str) -> Optional[dict]:
    with _session() as db:
        row = db.get(LocalConversation, conversation_id)
        return _as_dict(row) if row else None


def find_by_remote(remote_id: str) -> Optional[dict]:
    with _session() as db:
        row = (db.query(LocalConversation)
               .filter(LocalConversation.remote_conversation_id == remote_id).first())
        return _as_dict(row) if row else None


def update(conversation_id: str, **fields) -> dict:
    with _session() as db:
        row = db.get(LocalConversation, conversation_id)
        if row is None:
            raise KeyError(conversation_id)
        for key, value in fields.items():
            setattr(row, key, value)
        db.commit()
        db.refresh(row)
        return _as_dict(row)


def entries(conversation_id: str, *, since: int = 0) -> list[dict]:
    with _session() as db:
        rows = (db.query(LocalConversationEntry)
                .filter(LocalConversationEntry.conversation_id == conversation_id,
                        LocalConversationEntry.seq >= since)
                .order_by(LocalConversationEntry.seq).all())
        return [json.loads(r.entry_json) for r in rows]


def _count(db, conversation_id: str) -> int:
    return db.query(LocalConversationEntry).filter(
        LocalConversationEntry.conversation_id == conversation_id).count()


def add_entries(conversation_id: str, items: list[dict]) -> None:
    if not items:
        return
    with _session() as db:
        seq = _count(db, conversation_id)
        for item in items:
            db.add(LocalConversationEntry(conversation_id=conversation_id, seq=seq,
                                          entry_json=json.dumps(item, default=str)))
            seq += 1
        row = db.get(LocalConversation, conversation_id)
        if row is not None:
            row.updated_at = func.now()
        db.commit()


def replace_entries(conversation_id: str, items: list[dict]) -> None:
    with _session() as db:
        db.query(LocalConversationEntry).filter(
            LocalConversationEntry.conversation_id == conversation_id).delete()
        db.commit()
    add_entries(conversation_id, items)


def list_conversations() -> list[dict]:
    with _session() as db:
        rows = db.query(LocalConversation).order_by(LocalConversation.updated_at.desc()).all()
        return [_as_dict(r) for r in rows]


def delete(conversation_id: str) -> bool:
    with _session() as db:
        n = db.query(LocalConversation).filter(LocalConversation.id == conversation_id).delete()
        db.query(LocalConversationEntry).filter(
            LocalConversationEntry.conversation_id == conversation_id).delete()
        db.commit()
        return bool(n)


def forget_agent(agent_id: str) -> int:
    """Drop every local chat of a deleted agent."""
    with _session() as db:
        ids = [r.id for r in db.query(LocalConversation.id).filter(LocalConversation.agent_id == agent_id)]
    for conversation_id in ids:
        delete(conversation_id)
    return len(ids)


# ── Compaction ──────────────────────────────────────────────────────────────


def _cut_point(items: list[dict], keep: int) -> int:
    """Index of the first entry kept verbatim: the start of a user turn, so a
    function call is never separated from its result."""
    target = max(0, len(items) - keep)
    for i in range(target, len(items)):
        if items[i].get("type") == "message.input":
            return i
    return len(items)


def _render(items: list[dict]) -> str:
    lines = []
    for e in items:
        kind = e.get("type")
        if kind == "message.input":
            lines.append(f"User: {_text(e.get('content'))}")
        elif kind == "message.output":
            lines.append(f"Assistant: {_text(e.get('content'))}")
        elif kind == "function.call":
            lines.append(f"(called {e.get('name')} with {e.get('arguments')})")
        elif kind == "function.result":
            lines.append(f"(tool result: {str(e.get('result'))[:500]})")
    return "\n".join(lines)


def _summarise(client: Any, model: str, previous: Optional[str], items: list[dict]) -> str:
    prompt = ("Summarise this conversation between a user and an assistant so the assistant can "
              "continue it: keep names, numbers, decisions, open questions and what the user "
              "asked for. Plain prose, at most 250 words.\n\n"
              + (f"Summary so far:\n{previous}\n\n" if previous else "")
              + f"Conversation:\n{_render(items)}")
    response = client.chat.complete(model=model, messages=[{"role": "user", "content": prompt}],
                                    temperature=0.1)
    return (response.choices[0].message.content or "").strip()


def history(client: Any, conversation: dict, model: str = "") -> tuple[Optional[str], list[dict]]:
    """``(summary, entries to replay)``, summarising older entries when the chat is long.

    ``client``: the Mistral client the summary is written with (``chat.complete``).
    """
    s = _settings()
    model = str(getattr(s, "LOCAL_CHAT_SUMMARY_MODEL", "") or "") or model or str(
        getattr(s, "DEFAULT_AGENT_MODEL", "") or "mistral-small-latest")
    limit = int(getattr(s, "LOCAL_CHAT_MAX_ENTRIES", 40) or 40)
    upto = int(conversation.get("summarised_upto") or 0)
    recent = entries(conversation["id"], since=upto)
    summary = conversation.get("summary")
    if len(recent) <= limit:
        return summary, recent
    cut = _cut_point(recent, max(2, limit // 2))
    if cut <= 0:
        return summary, recent
    try:
        summary = _summarise(client, model, summary, recent[:cut])
        update(conversation["id"], summary=summary, summarised_upto=upto + cut)
        logger.info("Conversation %s: %d older entries summarised", conversation["id"], cut)
        return summary, recent[cut:]
    except Exception as e:  # noqa: BLE001 — replay everything rather than lose context
        logger.warning("Conversation %s could not be summarised (%s); replaying it whole",
                       conversation["id"], e)
        return summary, recent


# ── Turns ───────────────────────────────────────────────────────────────────


class LocalTurnError(RuntimeError):
    """A local turn that cannot run (no stored definition, say)."""


def _profile(agent_id: str) -> dict:
    from app.agents_runtime import serving

    prof = serving.profile(agent_id)
    if prof is None:
        raise LocalTurnError(f"Agent '{agent_id}' is not served and has no stored definition to run")
    return prof


def _instructions(prof: dict, summary: Optional[str]) -> str:
    text = prof.get("instructions") or ""
    if summary:
        text += f"\n\n## Earlier in this conversation (summary)\n{summary}"
    return text


def _model_kwargs(prof: dict, summary: Optional[str], inputs: list[dict]) -> dict:
    from app.services.agent_service import build_guardrails

    kwargs: dict[str, Any] = {"model": prof.get("model") or "", "inputs": inputs, "store": False}
    instructions = _instructions(prof, summary)
    if instructions:
        kwargs["instructions"] = instructions
    if prof.get("tools"):
        kwargs["tools"] = prof["tools"]
    if prof.get("completion_args"):
        kwargs["completion_args"] = prof["completion_args"]
    if prof.get("guardrails"):
        built = build_guardrails(prof["guardrails"])
        if built:
            kwargs["guardrails"] = built
    return kwargs


def _uses_sdk(prof: dict) -> bool:
    from app.agents_runtime.base import MISTRAL, SDK
    from app.agents_runtime.providers import by_completion

    provider = prof.get("provider") or MISTRAL
    return (prof.get("runtime") == SDK or provider != MISTRAL) and not by_completion(provider)


def _completes(prof: dict) -> bool:
    """The Conversations API runs Mistral models only: another provider's model
    answers a turn as a chat completion."""
    from app.agents_runtime.providers import is_external

    return is_external(prof.get("model")) and not _uses_sdk(prof)


def _reply(conversation_id: str, outputs: list, model: str = "", agent_id: str = "") -> Any:
    return SimpleNamespace(conversation_id=conversation_id, outputs=list(outputs), model=model,
                           agent_id=agent_id, object="conversation.response")


def _run_sync(coro) -> Any:
    """Run a coroutine to completion from synchronous code, whether or not this
    thread already runs an event loop (a streamed chat iterates on the loop's thread)."""
    import asyncio
    from concurrent.futures import ThreadPoolExecutor

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _sdk_answer(prof: dict, agent_id: str, summary: Optional[str], past: list[dict],
                new: list[dict]) -> str:
    """One turn on the Agents SDK, with the transcript as context."""
    from app.agents_runtime import registry
    from app.agents_runtime.base import SDK, RuntimeAgent
    from app.services.tool_registry import execute_tool

    agent = RuntimeAgent.from_profile(agent_id, prof, name=prof.get("name") or agent_id,
                                      provider=prof.get("provider") or "mistral")
    agent.agent_id = None
    agent.instructions = _instructions(prof, summary)
    transcript = _render(past)
    question = _render(new).removeprefix("User: ")
    content = (f"Conversation so far:\n{transcript}\n\nUser: {question}" if transcript else question)
    outcome = _run_sync(registry.get(SDK).run(agent, content, step_id=f"chat:{agent_id}",
                                              execute_tool=execute_tool))
    return outcome.text


def as_messages(items: list[dict]) -> list[dict]:
    """Conversation entries as chat messages."""
    out: list[dict] = []
    for e in items:
        kind = e.get("type")
        if kind == "function.call":
            call = {"id": e.get("tool_call_id") or "", "type": "function",
                    "function": {"name": e.get("name") or "", "arguments": e.get("arguments") or "{}"}}
            if out and out[-1]["role"] == "assistant":  # with its text, or a call made beside it
                out[-1].setdefault("tool_calls", []).append(call)
            else:
                out.append({"role": "assistant", "content": "", "tool_calls": [call]})
        elif kind == "function.result":
            out.append({"role": "tool", "tool_call_id": e.get("tool_call_id") or "",
                        "content": e.get("result") or ""})
        elif kind == "message.output":
            out.append({"role": "assistant", "content": _text(e.get("content"))})
        elif kind == "message.input":
            out.append({"role": e.get("role") or "user", "content": e.get("content") or ""})
    return out


def _completion_kwargs(prof: dict, summary: Optional[str], items: list[dict],
                       timeout_ms: Optional[int] = None) -> dict:
    from app.services.workflow_engine import agent_call

    return agent_call.fallback_kwargs({**prof, "instructions": _instructions(prof, summary)},
                                      prof["model"], as_messages(items),
                                      timeout_ms or agent_call.call_timeout_ms())


def _as_outputs(message: Any) -> list[Any]:
    """A chat answer as the Conversations API would give it."""
    outputs = []
    text = _text(getattr(message, "content", None))
    calls = getattr(message, "tool_calls", None) or []
    if text or not calls:
        outputs.append(SimpleNamespace(type="message.output", role="assistant", content=text))
    outputs += [_call_entry(c) for c in calls]
    return outputs


def _call_entry(call: Any) -> Any:
    arguments = call.function.arguments
    return SimpleNamespace(type="function.call", id=call.id, tool_call_id=call.id, name=call.function.name,
                           arguments=arguments if isinstance(arguments, str) else json.dumps(arguments))


def local_turn(real: Any, owner: Any, conversation: dict, new_inputs: Any, *,
               timeout_ms: Optional[int] = None, model: Optional[str] = None) -> Any:
    """Run one turn of a local conversation; store and return its outputs.

    ``real``: Mistral's ``beta.conversations``; ``owner``: the client (summaries).
    ``timeout_ms``: this turn's time limit instead of the client's. ``model``: run
    the turn on this Mistral model instead of the agent's own.
    """
    from app.agents_runtime.providers import split_model

    agent_id = conversation["agent_id"]
    prof = _profile(agent_id)
    if model and not _uses_sdk(prof):
        prof = {**prof, "model": model}
        prof["provider"] = split_model(model)[0]
    new = normalise_inputs(new_inputs)
    summary, past = history(owner, conversation, prof.get("model") or "")
    if _uses_sdk(prof):
        text = _sdk_answer(prof, agent_id, summary, past, new)
        out = {"type": "message.output", "role": "assistant", "content": text}
        add_entries(conversation["id"], new + [out])
        return _reply(conversation["id"], [SimpleNamespace(**out)], prof.get("model") or "", agent_id)
    if _completes(prof):
        answer = owner.chat.complete(**_completion_kwargs(prof, summary, past + new, timeout_ms))
        outputs = _as_outputs(answer.choices[0].message)
    else:
        limit = {"timeout_ms": timeout_ms} if timeout_ms else {}
        response = real.start(**_model_kwargs(prof, summary, past + new), **limit)
        outputs = list(getattr(response, "outputs", None) or [])
    add_entries(conversation["id"], new + [e for e in (clean_entry(o) for o in outputs) if e])
    return _reply(conversation["id"], outputs, prof.get("model") or "", agent_id)


def _event(kind: str, **data) -> Any:
    return SimpleNamespace(event=kind, data=SimpleNamespace(type=kind, **data))


def local_turn_stream(real: Any, owner: Any, conversation: dict, new_inputs: Any) -> Iterator[Any]:
    """:func:`local_turn`, streamed: Mistral's events, under the local conversation id."""
    agent_id = conversation["agent_id"]
    prof = _profile(agent_id)
    new = normalise_inputs(new_inputs)
    summary, past = history(owner, conversation, prof.get("model") or "")
    yield _event("conversation.response.started", conversation_id=conversation["id"])
    if _uses_sdk(prof):
        text = _sdk_answer(prof, agent_id, summary, past, new)
        add_entries(conversation["id"], new + [{"type": "message.output", "role": "assistant",
                                                "content": text}])
        yield _event("message.output.delta", content=text, id="local", role="assistant")
        yield _event("conversation.response.done")
        return
    text_parts: list[str] = []
    calls: dict[str, dict] = {}
    if _completes(prof):
        for chunk in owner.chat.stream(**_completion_kwargs(prof, summary, past + new)):
            for choice in chunk.data.choices[:1]:
                text = _text(getattr(choice.delta, "content", None))
                if text:
                    text_parts.append(text)
                    yield _event("message.output.delta", content=text, id="local", role="assistant")
                for call in getattr(choice.delta, "tool_calls", None) or []:
                    entry = _call_entry(call)
                    calls[entry.id] = clean_entry(entry.__dict__)
                    yield _event("function.call.delta", id=entry.id, tool_call_id=entry.id,
                                 name=entry.name, arguments=entry.arguments)
        yield _event("conversation.response.done")
        add_entries(conversation["id"], new + _produced(text_parts, calls))
        return
    for event in real.start_stream(**_model_kwargs(prof, summary, past + new)):
        data = getattr(event, "data", event)
        kind = getattr(data, "type", None)
        if kind == "conversation.response.started":
            continue  # replaced by ours, above
        if kind == "message.output.delta":
            content = getattr(data, "content", None)
            text_parts.append(content if isinstance(content, str) else str(getattr(content, "text", "") or ""))
        elif kind == "function.call.delta":
            key = getattr(data, "id", "") or getattr(data, "tool_call_id", "")
            call = calls.setdefault(key, {"type": "function.call",
                                          "tool_call_id": getattr(data, "tool_call_id", ""),
                                          "name": getattr(data, "name", ""), "arguments": ""})
            call["arguments"] += getattr(data, "arguments", "") or ""
        yield event
    add_entries(conversation["id"], new + _produced(text_parts, calls))


def _produced(text_parts: list[str], calls: dict[str, dict]) -> list[dict]:
    return ([{"type": "message.output", "role": "assistant", "content": "".join(text_parts)}]
            if text_parts else []) + list(calls.values())


# ── Switching between served and local ─────────────────────────────────────


def import_remote(real: Any, remote_id: str, agent_id: str) -> dict:
    """A local copy of a Mistral conversation (its agent is no longer served)."""
    existing = find_by_remote(remote_id)
    conversation = existing or create(agent_id, remote_conversation_id=remote_id)
    try:
        response = real.get_history(conversation_id=remote_id)
        items = [e for e in (clean_entry(x) for x in getattr(response, "entries", None) or []) if e]
        replace_entries(conversation["id"], items)
        update(conversation["id"], summarised_upto=0, summary=None, remote_agent_id=None)
        logger.info("Conversation %s: %d entries copied from Mistral conversation %s",
                    conversation["id"], len(items), remote_id)
    except Exception as e:  # noqa: BLE001 — carry on without the earlier turns
        logger.warning("History of Mistral conversation %s could not be read (%s); the local "
                       "conversation starts without it", remote_id, e)
    return get(conversation["id"]) or conversation


def _canonical_agent(agent_id: Optional[str]) -> Optional[str]:
    from app.agents_runtime import definitions

    row = definitions.get(agent_id) if agent_id else None
    return row["agent_id"] if row else agent_id


class LocalAwareConversations:
    """``client.beta.conversations`` that sends each call where its agent runs."""

    #: Methods routed here. ``mistral_async.call`` awaits a method's ``*_async``
    #: twin when the object has one, so those twins are routed too (below) and
    #: any other twin of these is hidden, making the call run the sync method.
    _ROUTED = ("start", "start_stream", "append", "append_stream", "get")

    def __init__(self, real: Any, owner: Any) -> None:
        self._real = real
        self._owner = owner

    def __getattr__(self, name: str) -> Any:
        if name.endswith("_async") and name[:-6] in self._ROUTED:
            raise AttributeError(name)
        return getattr(self._real, name)

    async def start_async(self, *, inputs: Any, agent_id: Optional[str] = None, **kw) -> Any:
        import asyncio

        from app.agents_runtime import serving

        if agent_id is not None:
            target = await asyncio.to_thread(serving.target, agent_id)
            if target is None:
                return await asyncio.to_thread(self.start, inputs=inputs, agent_id=agent_id, **kw)
            agent_id = target
        from app.services import mistral_async

        if agent_id:
            kw["agent_id"] = agent_id
        return await mistral_async.call(self._real.start, inputs=inputs, **kw)

    async def append_async(self, *, conversation_id: str, inputs: Any, **kw) -> Any:
        import asyncio

        where, value = await asyncio.to_thread(self._route, conversation_id)
        if where == "remote":
            from app.services import mistral_async

            return await mistral_async.call(self._real.append, conversation_id=value, inputs=inputs, **kw)
        if where == "seed":
            return await asyncio.to_thread(self._seed, *value, inputs, False)
        return await asyncio.to_thread(local_turn, self._real, self._owner, value, inputs,
                                       timeout_ms=kw.get("timeout_ms"))

    async def get_async(self, *, conversation_id: str, **kw) -> Any:
        import asyncio

        if is_local(conversation_id):
            return await asyncio.to_thread(self.get, conversation_id=conversation_id)
        from app.services import mistral_async

        return await mistral_async.call(self._real.get, conversation_id=conversation_id, **kw)

    # Mirrors the real methods' keyword interface.
    def get_history(self, *, conversation_id: str, **kw) -> Any:
        return self._real.get_history(conversation_id=conversation_id, **kw)

    def _remote_agent(self, conversation_id: str) -> Optional[str]:
        try:
            return getattr(self._real.get(conversation_id=conversation_id), "agent_id", None)
        except Exception as e:  # noqa: BLE001
            logger.debug("Conversation %s could not be read: %s", conversation_id, e)
            return None

    def _route(self, conversation_id: str) -> tuple[str, Any]:
        """``("remote", mistral_conversation_id)`` or ``("local", conversation dict)``."""
        from app.agents_runtime import serving

        if is_local(conversation_id):
            conversation = get(conversation_id)
            if conversation is None:
                raise LocalTurnError(f"Conversation '{conversation_id}' does not exist")
        else:
            conversation = find_by_remote(conversation_id)
            if conversation is None:
                agent = self._remote_agent(conversation_id)
                if agent is None or serving.target(agent) == agent:
                    return "remote", conversation_id   # served on Mistral: unchanged
                # Its agent was unserved since: carry the history over.
                conversation = import_remote(self._real, conversation_id, _canonical_agent(agent) or agent)
        target = serving.target(conversation["agent_id"])
        if target is None:
            if conversation.get("remote_agent_id"):
                # It ran on Mistral while the agent was served: bring those turns back.
                conversation = import_remote(self._real, conversation["remote_conversation_id"],
                                             conversation["agent_id"])
            return "local", conversation
        # Served now. Continue on Mistral: the conversation already there, or a
        # new one seeded with the local history.
        if conversation.get("remote_agent_id") == target and conversation.get("remote_conversation_id"):
            return "remote", conversation["remote_conversation_id"]
        return "seed", (conversation, target)

    def _seed(self, conversation: dict, target: str, inputs: Any, stream: bool) -> Any:
        summary, past = history(self._owner, conversation)
        seeded = ([{"type": "message.input", "role": "user",
                    "content": f"(Summary of our earlier conversation: {summary})"}] if summary else [])
        call = self._real.start_stream if stream else self._real.start
        result = call(agent_id=target, inputs=seeded + past + normalise_inputs(inputs))
        if not stream:
            update(conversation["id"], remote_conversation_id=result.conversation_id, remote_agent_id=target)
            return _reply(conversation["id"], result.outputs, getattr(result, "model", ""), target)
        return self._remember_stream(conversation, target, result)

    def _remember_stream(self, conversation: dict, target: str, events: Iterator[Any]) -> Iterator[Any]:
        for event in events:
            data = getattr(event, "data", event)
            remote = getattr(data, "conversation_id", None)
            if getattr(data, "type", None) == "conversation.response.started" and remote:
                update(conversation["id"], remote_conversation_id=remote, remote_agent_id=target)
                yield _event("conversation.response.started", conversation_id=conversation["id"])
                continue
            yield event

    def start(self, *, inputs: Any, agent_id: Optional[str] = None, **kw) -> Any:
        from app.agents_runtime import serving

        if agent_id is None:
            return self._real.start(inputs=inputs, **kw)
        target = serving.target(agent_id)
        if target is not None:
            return self._real.start(agent_id=target, inputs=inputs, **kw)
        conversation = create(_canonical_agent(agent_id) or agent_id)
        try:
            return local_turn(self._real, self._owner, conversation, inputs,
                              timeout_ms=kw.get("timeout_ms"), model=kw.get("model"))
        except Exception:
            # Its first turn failed: nobody holds this id, so do not keep it.
            delete(conversation["id"])
            raise

    def start_stream(self, *, inputs: Any, agent_id: Optional[str] = None, **kw) -> Any:
        from app.agents_runtime import serving

        if agent_id is None:
            return self._real.start_stream(inputs=inputs, **kw)
        target = serving.target(agent_id)
        if target is not None:
            return self._real.start_stream(agent_id=target, inputs=inputs, **kw)
        conversation = create(_canonical_agent(agent_id) or agent_id)
        return local_turn_stream(self._real, self._owner, conversation, inputs)

    def append(self, *, conversation_id: str, inputs: Any, **kw) -> Any:
        where, value = self._route(conversation_id)
        if where == "remote":
            return self._real.append(conversation_id=value, inputs=inputs, **kw)
        if where == "seed":
            return self._seed(*value, inputs, stream=False)
        return local_turn(self._real, self._owner, value, inputs, timeout_ms=kw.get("timeout_ms"))

    def append_stream(self, *, conversation_id: str, inputs: Any, **kw) -> Any:
        where, value = self._route(conversation_id)
        if where == "remote":
            return self._real.append_stream(conversation_id=value, inputs=inputs, **kw)
        if where == "seed":
            return self._seed(*value, inputs, stream=True)
        return local_turn_stream(self._real, self._owner, value, inputs)

    def get(self, *, conversation_id: str, **kw) -> Any:
        if is_local(conversation_id):
            conversation = get(conversation_id)
            if conversation is None:
                raise LocalTurnError(f"Conversation '{conversation_id}' does not exist")
            return SimpleNamespace(id=conversation_id, agent_id=conversation["agent_id"],
                                   conversation_id=conversation_id, object="conversation")
        return self._real.get(conversation_id=conversation_id, **kw)


class _Beta:
    def __init__(self, real_beta: Any, conversations: LocalAwareConversations) -> None:
        self._real = real_beta
        self.conversations = conversations

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class LocalAwareClient:
    """A Mistral client whose ``beta.conversations`` runs unserved agents locally."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.beta = _Beta(client.beta, LocalAwareConversations(client.beta.conversations, client))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def wrap(client: Any) -> Any:
    """``client`` with local conversations; wrapping twice is harmless."""
    return client if isinstance(client, LocalAwareClient) or client is None else LocalAwareClient(client)


def describe(conversation_id: str) -> Optional[dict]:
    """A local conversation with its entries, for the conversations page."""
    conversation = get(conversation_id)
    if conversation is None:
        return None
    return {**conversation, "entries": entries(conversation_id),
            "now": time.time()}
