"""
Document inputs — the documents a user hands over when starting a run.

Each document input of a workflow has one Mistral library of its own, where
Mistral reads the uploaded file into text:

    run form ─upload─▶ input library ─text─▶ {{claim_form}} in the step's prompt
                            │
                            └─document_library tool─▶ consuming agents, only when a
                                                      document is too long for a prompt

A step's prompt carries up to ``MAX_PROMPT_CHARS`` of an input. While the
documents fit, the agent already has every word, and searching the library adds
nothing but cost: an agent with a library can only be run by Mistral's agent
runtime (no fallback model, no images), and the library also holds the documents
of every *other* run, which belong to other customers. So the library is attached
to the agents that read the input only once one of its documents does not fit,
and is taken off again when none is left (``ensure_library``, on every upload).
A library still attached from before is left out of the call at run time
(``unneeded_libraries``).

On a run the input's value is a reference to the uploaded document, never its
bytes: the payload travels through Temporal and into traces. When a step runs,
the reference is replaced by the document's text, fetched from the library —
which works on the local engine, the Workflows worker and a remote server
alike, since all of them reach Mistral.

Documents are kept until the workflow, the agent they were uploaded for, or the
library itself is deleted.
"""

from __future__ import annotations

import asyncio

from app.services import mistral_async
import json
import logging
import re
from collections import OrderedDict
from contextlib import contextmanager
from typing import Optional

from app.database import SessionLocal
from app.workflow_inputs import schema
from app.workflow_inputs.models import WorkflowInputDocument, WorkflowInputLibrary

logger = logging.getLogger(__name__)

#: Most document text placed into one step prompt per input. Beyond this the
#: agent searches the library, which holds the whole document.
MAX_PROMPT_CHARS = 60_000
PREVIEW_CHARS = 600
#: Beside the materialised variables: how each input's documents came through.
DOCUMENT_STATE_KEY = "__document_state__"

_TEXT_CACHE: "OrderedDict[str, str]" = OrderedDict()
_TEXT_CACHE_SIZE = 32
_locks: dict[tuple[str, str], asyncio.Lock] = {}


class DocumentInputError(Exception):
    """An upload or reference a person can act on (wrong type, too large, unreadable)."""

    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


@contextmanager
def _session():
    if SessionLocal is None:
        yield None
        return
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _client():
    from app.dependencies import get_mistral_client

    return get_mistral_client()


def _agent_ids(row: WorkflowInputLibrary) -> list[str]:
    try:
        ids = json.loads(row.agent_ids or "[]")
    except (TypeError, ValueError):
        ids = []
    return [str(i) for i in ids if i]


# ── Records ─────────────────────────────────────────────────────────────────


def library_for(workflow_name: str, field: str) -> Optional[dict]:
    with _session() as db:
        if db is None:
            return None
        row = (db.query(WorkflowInputLibrary)
               .filter_by(workflow_name=workflow_name, field=field).first())
        if row is None:
            return None
        return {"library_id": row.library_id, "agent_ids": _agent_ids(row)}


def libraries_of(workflow_name: str) -> list[dict]:
    with _session() as db:
        if db is None:
            return []
        rows = db.query(WorkflowInputLibrary).filter_by(workflow_name=workflow_name).all()
        return [{"field": r.field, "library_id": r.library_id, "agent_ids": _agent_ids(r)}
                for r in rows]


def _save_library(workflow_name: str, field: str, library_id: str, agent_ids: list[str]) -> None:
    with _session() as db:
        if db is None:
            return
        row = (db.query(WorkflowInputLibrary)
               .filter_by(workflow_name=workflow_name, field=field).first())
        if row is None:
            row = WorkflowInputLibrary(workflow_name=workflow_name, field=field)
            db.add(row)
        row.library_id = library_id
        row.agent_ids = json.dumps(agent_ids)
        db.commit()


def _document_row(document_id: str) -> Optional[dict]:
    with _session() as db:
        if db is None:
            return None
        row = db.query(WorkflowInputDocument).filter_by(document_id=document_id).first()
        if row is None:
            return None
        return {"workflow_name": row.workflow_name, "field": row.field,
                "library_id": row.library_id, "document_id": row.document_id,
                "filename": row.filename}


def _record_document(**values) -> None:
    """Record an upload. A file already in the library can come back under the id it
    has there, so its row is brought up to date rather than added a second time."""
    with _session() as db:
        if db is None:
            return
        row = db.query(WorkflowInputDocument).filter_by(document_id=values["document_id"]).first()
        if row is None:
            db.add(WorkflowInputDocument(**values))
        else:
            for name, value in values.items():
                setattr(row, name, value)
        db.commit()


def _forget_documents(**filters) -> int:
    with _session() as db:
        if db is None:
            return 0
        removed = db.query(WorkflowInputDocument).filter_by(**filters).delete()
        db.commit()
        return removed


def _forget_library_rows(**filters) -> int:
    with _session() as db:
        if db is None:
            return 0
        removed = db.query(WorkflowInputLibrary).filter_by(**filters).delete()
        db.commit()
        return removed


def _outgrows_the_prompt(workflow_name: str, field: dict) -> bool:
    """Whether a run's documents for this input can be longer than a prompt carries."""
    with _session() as db:
        if db is None:
            return False
        rows = (db.query(WorkflowInputDocument.chars)
                .filter_by(workflow_name=workflow_name, field=field["name"]).all())
    longest = sorted((int(r[0] or 0) for r in rows), reverse=True)
    return sum(longest[: schema.max_files(field)]) > MAX_PROMPT_CHARS


def _input_libraries(ids: set[str]) -> set[str]:
    """Which of these libraries belong to a workflow's document input."""
    try:
        with _session() as db:
            if db is None:
                return set()
            return {r[0] for r in db.query(WorkflowInputLibrary.library_id)
                    .filter(WorkflowInputLibrary.library_id.in_(sorted(ids))).all()}
    except Exception as e:  # noqa: BLE001 — a worker without these tables knows only the run's own
        logger.debug("Input libraries could not be read: %s", e)
        return set()


# ── Agents ──────────────────────────────────────────────────────────────────


async def _real_agent_id(client, agent_id: str) -> Optional[str]:
    """The agent's id on Mistral, or None when it cannot be found.

    A step may name its agent rather than give its id. Unlike the step runner
    this never creates a stand-in agent: attaching a library is not a reason
    to make one.
    """
    from app.services.workflow_engine.step_runners import _is_agent_uuid

    if _is_agent_uuid(agent_id):
        try:
            agent = await mistral_async.call(client.beta.agents.get, agent_id=agent_id)
            return getattr(agent, "id", None) or agent_id
        except Exception:
            return None
    from app.services import agent_listing

    try:
        return agent_listing.find_by_name(agent_id, await agent_listing.all_raw_async())
    except Exception:
        return None


async def _set_attached(client, agent_id: str, library_id: str, attached: bool) -> bool:
    """Attach the library to the agent, or detach it. Returns whether it is now as asked."""
    from app.services import agent_service

    try:
        current = await asyncio.to_thread(agent_service.current_attachments, agent_id)
        ids = list(current.get("document_library_ids") or [])
        if (library_id in ids) == attached:
            return True
        ids = ids + [library_id] if attached else [i for i in ids if i != library_id]
        await agent_service.update_agent(client, agent_id, {"document_library_ids": ids})
        return True
    except Exception as e:
        logger.warning("Could not %s library %s %s agent %s: %s",
                       "attach" if attached else "detach", library_id,
                       "to" if attached else "from", agent_id, e)
        return False


# ── The input's library ─────────────────────────────────────────────────────


async def ensure_library(definition, field_name: str) -> dict:
    """Make sure the input has its library, attached to the agents that must search it.

    Idempotent: creates the library once, then on every call brings the
    attachments in line. The agents that read the input need the library only
    when a document is longer than their prompt carries; an edited workflow may
    also have moved the input to a different agent.
    """
    from app.services import library_service

    field = schema.field_by_name(definition, field_name)
    if field is None or not schema.is_file_field(field):
        raise DocumentInputError(f"'{field_name}' is not a document input of this workflow.", 404)

    key = (definition.name, field_name)
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        client = _client()
        existing = await asyncio.to_thread(library_for, definition.name, field_name)
        if existing:
            library_id = existing["library_id"]
            attached = existing["agent_ids"]
        else:
            label = str(field.get("label") or field_name.replace("_", " ").capitalize())
            library = await library_service.create_library(
                name=f"{label} — {definition.name} inputs"[:100],
                description=(
                    f"Documents uploaded for the '{field_name}' input when running the "
                    f"'{definition.name}' workflow."
                )[:500],
            )
            library_id = library.get("id")
            if not library_id:
                raise DocumentInputError("Mistral did not return an id for the new library.", 502)
            attached = []
            logger.info("Created input library %s for %s.%s", library_id, definition.name, field_name)

        wanted: list[str] = []
        must_search = await asyncio.to_thread(_outgrows_the_prompt, definition.name, field)
        for agent_ref in schema.consumer_agent_ids(definition, field_name) if must_search else []:
            real = await _real_agent_id(client, agent_ref)
            if real and real not in wanted:
                wanted.append(real)

        now: list[str] = []
        for agent_id in wanted:
            if await _set_attached(client, agent_id, library_id, True):
                now.append(agent_id)
        for agent_id in attached:
            if agent_id not in wanted and not await _set_attached(client, agent_id, library_id, False):
                now.append(agent_id)  # still attached; try again next time

        await asyncio.to_thread(_save_library, definition.name, field_name, library_id, now)
        return {"library_id": library_id, "agent_ids": now}


async def ensure_all(definition) -> list[dict]:
    """``ensure_library`` for every document input. Best effort, per input."""
    out = []
    for field in schema.file_fields(definition):
        try:
            out.append({"field": field["name"], **await ensure_library(definition, field["name"])})
        except Exception as e:
            logger.warning("Input library for %s.%s not ready: %s", definition.name, field["name"], e)
            out.append({"field": field["name"], "error": str(e)})
    return out


# ── Upload ──────────────────────────────────────────────────────────────────


def _reason(error: Exception) -> str:
    """What went wrong, with Mistral's own answer when it gave one."""
    response = getattr(error, "response", None)
    answer = " ".join(str(getattr(response, "text", "") or "").split())[:300]
    return f"{error} — {answer}" if answer else str(error)


async def _wait_for_text(client, library_id: str, document_id: str) -> str:
    """Wait for Mistral to finish reading the document, then return its text."""
    from app.config import settings
    from app.rag.ingest import _READY, _TERMINAL_FAILURES

    attempts = max(1, settings.RAG_TEXT_POLL_ATTEMPTS)
    delay = max(1, min(settings.RAG_TEXT_POLL_SECONDS, 3))
    state = "unknown"
    for _ in range(attempts):
        try:
            status = await mistral_async.call(
                client.beta.libraries.documents.status,
                library_id=library_id, document_id=document_id)
            state = str(getattr(status, "process_status", "") or "").lower()
        except Exception as e:
            logger.debug("Status poll failed for %s: %s", document_id, e)
            state = "unknown"
        if state in _READY:
            break
        if state in _TERMINAL_FAILURES:
            raise DocumentInputError(f"Mistral could not read this document ({state}).")
        await asyncio.sleep(delay)
    else:
        raise DocumentInputError(
            "Mistral is still reading this document. Try uploading it again in a minute.", 504)

    content = await mistral_async.call(
        client.beta.libraries.documents.text_content,
        library_id=library_id, document_id=document_id)
    return str(getattr(content, "text", "") or "")


async def upload(definition, field_name: str, filename: str, content: bytes,
                 content_type: Optional[str]) -> dict:
    """Check the file against the input, store it in the input's library, and read it.

    Returns the reference the run form sends, with what was read so the person
    can see the document arrived intact before starting the run.
    """
    from app.services import library_service

    field = schema.field_by_name(definition, field_name)
    if field is None or not schema.is_file_field(field):
        raise DocumentInputError(f"'{field_name}' is not a document input of this workflow.", 404)
    filename = (filename or "document").strip() or "document"
    if not content:
        raise DocumentInputError(f"'{filename}' is empty.")
    if not schema.accepts_file(field, filename, content_type):
        raise DocumentInputError(
            f"'{filename}' is not a file this input accepts. Accepted: {schema.describe_accept(field)}.")
    limit = schema.max_size_mb(field)
    if len(content) > limit * 1024 * 1024:
        raise DocumentInputError(
            f"'{filename}' is {len(content) / 1048576:.1f} MB; this input accepts up to {limit} MB.")

    # The file as uploaded, so an agent step whose model sees images or hears
    # audio can be handed it as it is (app.services.attachments).
    from app.services import attachments

    try:
        stored = attachments.save(filename, content, content_type, max_mb=limit)
    except attachments.AttachmentError:
        stored = None
    upload_id = stored["upload_id"] if stored else None
    if stored and stored["kind"] == attachments.AUDIO:
        return await _upload_recording(definition, field_name, filename, content, content_type, stored)

    try:
        library = await ensure_library(definition, field_name)
    except DocumentInputError:
        raise
    except Exception as e:
        logger.exception("Input library for %s.%s not ready", definition.name, field_name)
        raise DocumentInputError(
            f"Could not prepare the library that holds this input's documents: {_reason(e)}", 502)
    library_id = library["library_id"]
    try:
        doc = await library_service.upload_document(
            library_id=library_id, filename=filename, file_content=content,
            content_type=content_type or "application/octet-stream")
    except Exception as e:
        raise DocumentInputError(f"Could not store '{filename}' in the input library: {_reason(e)}", 502)
    document_id = doc.get("id")
    if not document_id:
        raise DocumentInputError("The library did not return an id for the document.", 502)

    client = _client()
    try:
        text = await _wait_for_text(client, library_id, document_id)
    except Exception as e:
        # A document the run cannot read is not left behind in the library.
        try:
            await library_service.delete_document(library_id, document_id)
        except Exception:
            pass
        if isinstance(e, DocumentInputError):
            raise
        raise DocumentInputError(f"Could not read '{filename}': {e}", 502)
    if not text.strip():
        try:
            await library_service.delete_document(library_id, document_id)
        except Exception:
            pass
        raise DocumentInputError(
            f"No text could be read from '{filename}'. If it is a scan, try a clearer copy.")

    _cache_text(document_id, text)
    await asyncio.to_thread(
        _record_document, workflow_name=definition.name, field=field_name,
        library_id=library_id, document_id=document_id, filename=filename,
        mime=content_type, size=len(content), chars=len(text))
    logger.info("Uploaded run input %s.%s: %s (%d chars)",
                definition.name, field_name, filename, len(text))
    if await asyncio.to_thread(_outgrows_the_prompt, definition.name, field):
        try:
            library = await ensure_library(definition, field_name)
        except Exception as e:  # noqa: BLE001 — the prompt still carries the start of the document
            logger.warning("Library of %s.%s not attached: %s", definition.name, field_name, e)
    return {
        "ref": schema.make_ref(library_id, document_id, filename, content_type, len(content), upload_id),
        "name": filename,
        "mime": content_type or "",
        "size": len(content),
        "chars": len(text),
        "preview": text[:PREVIEW_CHARS],
        "library_id": library_id,
        "agent_ids": library["agent_ids"],
    }


async def _upload_recording(definition, field_name: str, filename: str, content: bytes,
                            content_type: Optional[str], stored: dict) -> dict:
    """A recording: transcribed (Voxtral) for its text; kept as it is for models that hear.

    Mistral libraries do not read audio, so a recording has no library
    document — its reference points at the upload, and its text is the transcript.
    """
    from app.services import attachments

    try:
        transcript = await attachments.audio_as_text(_client(), stored["upload_id"], filename)
    except Exception as e:  # noqa: BLE001
        raise DocumentInputError(f"Could not read '{filename}': {e}", 502)
    document_id = f"upload:{stored['upload_id']}"
    _cache_text(document_id, transcript)
    await asyncio.to_thread(
        _record_document, workflow_name=definition.name, field=field_name,
        library_id="", document_id=document_id, filename=filename,
        mime=content_type, size=len(content), chars=len(transcript))
    logger.info("Uploaded recording %s.%s: %s (%d chars of transcript)",
                definition.name, field_name, filename, len(transcript))
    return {
        "ref": schema.make_ref("", document_id, filename, stored["mime"], len(content), stored["upload_id"]),
        "name": filename, "mime": stored["mime"], "size": len(content), "chars": len(transcript),
        "preview": transcript[:PREVIEW_CHARS], "library_id": "", "agent_ids": [],
    }


async def remove_upload(workflow_name: str, field_name: str, document_id: str) -> dict:
    """Take back a document uploaded on the run form (before or instead of running)."""
    from app.services import library_service

    row = await asyncio.to_thread(_document_row, document_id)
    if row is None or row["workflow_name"] != workflow_name or row["field"] != field_name:
        raise DocumentInputError("That document was not uploaded for this input.", 404)
    if row["library_id"]:
        try:
            await library_service.delete_document(row["library_id"], document_id)
        except Exception as e:
            logger.warning("Could not delete input document %s: %s", document_id, e)
    await asyncio.to_thread(_forget_documents, document_id=document_id)
    _TEXT_CACHE.pop(document_id, None)
    return {"deleted": True, "document_id": document_id}


def check_refs(workflow_name: str, field_name: str, refs: list[dict]) -> list[str]:
    """Problems with the documents a run references for one input."""
    problems = []
    for ref in refs:
        row = _document_row(str(ref.get("document_id") or ""))
        name = ref.get("name") or ref.get("document_id")
        if row is None:
            problems.append(f"'{name}' is not an uploaded document (it may have been deleted)")
        elif row["workflow_name"] != workflow_name or row["field"] != field_name:
            problems.append(f"'{name}' was uploaded for a different input")
    return problems


# ── At run time ─────────────────────────────────────────────────────────────


def _cache_text(document_id: str, text: str) -> None:
    _TEXT_CACHE[document_id] = text
    _TEXT_CACHE.move_to_end(document_id)
    while len(_TEXT_CACHE) > _TEXT_CACHE_SIZE:
        _TEXT_CACHE.popitem(last=False)


async def _text_of(ref: dict) -> str:
    document_id = str(ref.get("document_id") or "")
    if document_id in _TEXT_CACHE:
        _TEXT_CACHE.move_to_end(document_id)
        return _TEXT_CACHE[document_id]
    if not ref.get("library_id") and ref.get("upload_id"):
        # A recording: its transcript.
        from app.services import attachments

        text = await attachments.audio_as_text(_client(), ref["upload_id"], ref.get("name") or "recording")
        _cache_text(document_id, text)
        return text
    content = await mistral_async.call(
        _client().beta.libraries.documents.text_content,
        library_id=ref.get("library_id"), document_id=document_id)
    text = str(getattr(content, "text", "") or "")
    _cache_text(document_id, text)
    return text


async def _render(refs: list[dict]) -> tuple[str, dict]:
    """The documents as prompt text, and how they came through.

    The second part: ``files`` (one record per document), ``library_ids``,
    ``complete`` (every word is in the text) and ``unread`` (why a document's
    text could not be fetched).
    """
    parts, files, unread = [], [], []
    for ref in refs:
        name = ref.get("name") or "document"
        why = "no text was returned"
        try:
            text = await _text_of(ref)
        except Exception as e:
            logger.warning("Could not read input document %s: %s", ref.get("document_id"), e)
            text, why = "", str(e)
        files.append({"file_name": name, "mime": ref.get("mime") or "", "text": text})
        if not text.strip():
            unread.append(f"'{name}' ({why})")
            text = ("[The text of this document could not be read here. Search the document "
                    "library for it by name.]")
        parts.append(f"[Document: {name}]\n{text}")
    rendered = "\n\n".join(parts)
    fits = len(rendered) <= MAX_PROMPT_CHARS
    if not fits:
        rendered = (rendered[:MAX_PROMPT_CHARS]
                    + "\n\n[… document truncated here. The full document is in your document "
                      "library — search it for anything beyond this point.]")
    return rendered, {"files": files, "complete": fits and not unread, "unread": unread,
                      "library_ids": sorted({str(r["library_id"]) for r in refs if r.get("library_id")})}


def unneeded_libraries(library_ids: set[str], variables: dict) -> set[str]:
    """Which of an agent's libraries add nothing to this run's prompt.

    Those of document inputs, except one whose document was cut short or could
    not be read: what is missing can still be searched for there.
    """
    state = (variables or {}).get(DOCUMENT_STATE_KEY) or {}
    of_run = {i for s in state.values() for i in s["library_ids"]}
    needed = {i for s in state.values() if not s["complete"] for i in s["library_ids"]}
    others = set(library_ids) - of_run
    return ((set(library_ids) & of_run) | (_input_libraries(others) if others else set())) - needed


def unread_documents(step, variables: dict) -> list[str]:
    """Why documents this step reads have no text in this run; empty when all have."""
    state = (variables or {}).get(DOCUMENT_STATE_KEY) or {}
    if not any(s["unread"] for s in state.values()):
        return []
    read = schema.refs_of(step)
    return [why for name, s in state.items() if name in read for why in s["unread"]]


def native_attachments(step, variables: dict) -> list[dict]:
    """The images and recordings among the run inputs this agent step reads.

    Handed to the agent as they are when its model takes them (the step's
    prompt carries their text either way). A step reads an input when its
    prompt or its input records reference it.
    """
    from app.services import attachments

    config = getattr(step, "config", None) or {}
    text = " ".join([str(config.get("query_template") or config.get("query") or ""),
                     json.dumps(config.get("input_records") or {})])
    out = []
    for key, value in (variables or {}).items():
        if not schema.holds_documents(value) or "{{" not in text:
            continue
        if not re.search(r"\{\{\s*" + re.escape(key) + r"\s*(?:[.|}])", text):
            continue
        for ref in schema.document_refs(value):
            upload_id = ref.get("upload_id")
            kind = attachments.kind_of(str(ref.get("name") or ""), ref.get("mime"))
            if upload_id and kind in schema.NATIVE_GROUPS and attachments.exists(upload_id):
                out.append({"upload_id": upload_id, "filename": ref.get("name"), "kind": kind,
                            "mime": ref.get("mime")})
    return out


def _named_documents(step) -> set[str]:
    """The inputs a step reads through ``{{run_documents.<input>…}}``."""
    text = json.dumps(getattr(step, "config", None) or {}, default=str)
    return set(re.findall(schema.DOCUMENTS_VARIABLE + r"\.([A-Za-z_][A-Za-z0-9_]*)", text))


async def materialise(variables: dict, step=None) -> dict:
    """The variables with each document reference replaced by the document's text.

    ``run_documents`` then holds each input's file name and files, for a step
    that records which document it handled. ``step``: the step about to run — a
    document it names that was pasted as text gets a file name too.

    Returns the same dict when nothing references a document, so a workflow
    without document inputs pays nothing.
    """
    if not isinstance(variables, dict):
        return variables
    keys = [k for k, v in variables.items() if schema.holds_documents(v)]
    pasted = [k for k in (_named_documents(step) if step is not None else ())
              if isinstance(variables.get(k), str)]
    if not keys and not pasted:
        return variables
    out = dict(variables)
    state, described = {}, {}
    for key in keys:
        out[key], state[key] = await _render(schema.document_refs(variables[key]))
        described[key] = _describe(state[key]["files"])
    for key in pasted:
        described[key] = _describe([{"file_name": f"{key}.txt", "mime": "text/plain",
                                     "text": variables[key]}])
    out[DOCUMENT_STATE_KEY] = state
    out[schema.DOCUMENTS_VARIABLE] = described
    return out


def _describe(files: list[dict]) -> dict:
    return {"file_name": files[0]["file_name"] if files else None, "files": files}


# ── Retention: kept until the workflow, the agent or the library goes ───────


async def forget_workflow(workflow_name: str) -> dict:
    """Delete the workflow's input libraries — and with them every uploaded document."""
    from app.services import library_service

    client = None
    removed = []
    for lib in await asyncio.to_thread(libraries_of, workflow_name):
        if client is None:
            client = _client()
        for agent_id in lib["agent_ids"]:
            await _set_attached(client, agent_id, lib["library_id"], False)
        try:
            await library_service.delete_library(lib["library_id"])
            removed.append(lib["library_id"])
        except Exception as e:
            logger.warning("Could not delete input library %s: %s", lib["library_id"], e)
    await asyncio.to_thread(_forget_documents, workflow_name=workflow_name)
    await asyncio.to_thread(_forget_library_rows, workflow_name=workflow_name)
    return {"libraries_deleted": removed}


async def forget_agent(agent_id: str) -> dict:
    """An agent is gone: delete the input libraries that existed only for it."""
    from app.services import library_service

    with _session() as db:
        rows = [] if db is None else [
            {"workflow_name": r.workflow_name, "field": r.field,
             "library_id": r.library_id, "agent_ids": _agent_ids(r)}
            for r in db.query(WorkflowInputLibrary).all()
        ]
    removed = []
    for row in rows:
        if agent_id not in row["agent_ids"]:
            continue
        others = [a for a in row["agent_ids"] if a != agent_id]
        if others:
            await asyncio.to_thread(_save_library, row["workflow_name"], row["field"],
                                    row["library_id"], others)
            continue
        try:
            await library_service.delete_library(row["library_id"])
            removed.append(row["library_id"])
        except Exception as e:
            logger.warning("Could not delete input library %s: %s", row["library_id"], e)
            # The rows go regardless: the next upload creates a fresh library.
            forget_library(row["library_id"])
    return {"libraries_deleted": removed}


def forget_library(library_id: str) -> None:
    """A library was deleted: its input records go with it. Never raises."""
    try:
        _forget_documents(library_id=library_id)
        _forget_library_rows(library_id=library_id)
    except Exception as e:
        logger.debug("Could not forget input library %s: %s", library_id, e)
