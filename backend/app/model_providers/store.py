"""
The saved provider connections, and which one a model name belongs to.

A workspace gets the connections made for every workspace and the ones made for
it; the platform itself (nobody's workspace: an admin, a boot task) gets only
the first kind. Two providers also work without a connection, as they did before
these existed: ``openai:`` and ``anthropic:`` with the key in the workspace's own
vault (``app.agents_runtime.providers``).

Reads go through a snapshot of the table a few seconds old at most, so a change
reaches the other processes quickly and a model call costs no query.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator, Optional

from app.database import SessionLocal
from app.model_providers import kinds
from app.model_providers.adapter import Target
from app.model_providers.kinds import ProviderError
from app.model_providers.models import ModelProvider

logger = logging.getLogger(__name__)

SNAPSHOT_SECONDS = 5.0
#: Prefixes that mean something else in a model name (``ft:`` is a Mistral fine-tune).
_RESERVED = {"mistral", "ft", "custom", "none"}
_CALLER: Any = object()

_lock = threading.Lock()
_snapshot: dict[str, Any] = {"at": 0.0, "rows": []}
_keys: dict[tuple[str, int], str] = {}
#: (workspace, provider) → (when, key) for keys kept in a workspace's vault.
_vault_keys: dict[tuple[str, str], tuple[float, Optional[str]]] = {}


class ProviderUnavailable(RuntimeError):
    """The model's provider cannot be used here; the message says what to do."""


def _session():
    if SessionLocal is None:
        raise ProviderError("The database is unavailable.")
    return SessionLocal()


def _loads(raw: Optional[str]) -> list:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _row(p: ModelProvider) -> dict:
    return {"id": p.id, "slug": p.slug, "kind": p.kind, "name": p.name, "base_url": p.base_url,
            "key_ciphertext": p.key_ciphertext, "key_version": p.key_version, "key_hint": p.key_hint,
            "models": _loads(p.models_json), "all_workspaces": bool(p.all_workspaces),
            "workspace_ids": _loads(p.workspace_ids_json), "enabled": bool(p.enabled),
            "checked_at": p.checked_at.replace(tzinfo=timezone.utc).isoformat() if p.checked_at else None,
            "error": p.error}


def forget() -> None:
    """Read the table again on the next use."""
    with _lock:
        _snapshot["at"] = 0.0
        _keys.clear()
        _vault_keys.clear()


def rows() -> list[dict]:
    """Every connection (do not change them). Without a database: the ones last read."""
    with _lock:
        if SessionLocal is None or time.monotonic() - _snapshot["at"] < SNAPSHOT_SECONDS and _snapshot["at"]:
            return _snapshot["rows"]
    try:
        with _session() as db:
            found = [_row(p) for p in db.query(ModelProvider).order_by(ModelProvider.name).all()]
    except Exception as e:  # noqa: BLE001 — Mistral models must go on working
        logger.debug("Model providers not read: %s", e)
        with _lock:
            _snapshot["at"] = time.monotonic()
        return _snapshot["rows"]
    with _lock:
        _snapshot.update(at=time.monotonic(), rows=found)
    return found


def get(provider_id: str) -> Optional[dict]:
    return next((r for r in rows() if r["id"] == provider_id), None)


def slugs() -> set[str]:
    return {r["slug"] for r in rows()}


def _caller() -> Optional[str]:
    from app.auth.context import current_workspace_id

    return current_workspace_id()


def reaches(row: dict, workspace_id: Optional[str]) -> bool:
    return row["enabled"] and (row["all_workspaces"] or (
        workspace_id is not None and workspace_id in row["workspace_ids"]))


def connected(workspace_id: Optional[str] = _CALLER) -> list[dict]:
    """The connections a workspace (by default the caller's) can use."""
    ws = _caller() if workspace_id is _CALLER else workspace_id
    return [r for r in rows() if reaches(r, ws)]


def connection(slug: str, workspace_id: Optional[str] = _CALLER) -> Optional[dict]:
    return next((r for r in connected(workspace_id) if r["slug"] == slug), None)


def cards(workspace_id: Optional[str] = _CALLER) -> list[dict]:
    """The models of other providers a workspace can use, in the shape of a Mistral model card."""
    return [{"id": f"{r['slug']}:{m['id']}", "name": m.get("name"), "description": m.get("description"),
             "type": "base", "owned_by": r["name"], "created": None, "aliases": [], "deprecation": None,
             "deprecation_replacement_model": None, "default_model_temperature": None,
             "max_context_length": m.get("max_context_length"), "max_output": m.get("max_output"),
             "capabilities": dict(m.get("capabilities") or {}), "provider": r["slug"], "provider_name": r["name"]}
            for r in connected(workspace_id) for m in r["models"]]


# ── Keys ────────────────────────────────────────────────────────────────────


def _entry(provider_id: str) -> str:
    return f"model-provider:{provider_id}"


def key_of(row: dict) -> str:
    """A connection's key; "" when the service needs none."""
    if not row["key_ciphertext"]:
        return ""
    at = (row["id"], row["key_version"])
    with _lock:
        if at in _keys:
            return _keys[at]
    from app.vault import crypto

    try:
        key = crypto.decrypt(row["key_ciphertext"], entry_id=_entry(row["id"]))
    except Exception as e:
        raise ProviderUnavailable(f"The key of {row['name']} cannot be read with the current "
                                  "VAULT_MASTER_KEYS. Enter it again on Settings → AI models.") from e
    with _lock:
        _keys[at] = key
    return key


@contextmanager
def _vault_of(workspace_id: Optional[str]) -> Iterator[None]:
    """Vault reads are this workspace's; the platform's are the Default workspace's."""
    from app.auth import scoping
    from app.auth.context import use_workspace

    workspace_id = workspace_id or scoping.default_workspace_id()
    if workspace_id is None or workspace_id == _caller():
        yield
    else:
        with use_workspace(workspace_id):
            yield


def _in_vault(slug: str, workspace_id: Optional[str]) -> bool:
    from app.agents_runtime import providers

    if slug not in providers.PROVIDER_KEYS:
        return False
    with _vault_of(workspace_id):
        return bool(providers.vault_status(slug)["usable"])


def _vault_key(slug: str, workspace_id: Optional[str]) -> Optional[str]:
    """A key the workspace keeps in its own vault for OpenAI or Anthropic."""
    from app.agents_runtime import providers

    name = providers.PROVIDER_KEYS.get(slug)
    if not name:
        return None
    at = (workspace_id or "", slug)
    with _lock:
        hit = _vault_keys.get(at)
    if hit and time.monotonic() - hit[0] < 30:
        return hit[1]
    key = None
    try:
        if _in_vault(slug, workspace_id):
            from app.vault import store as vault

            with _vault_of(workspace_id):
                key = vault.resolve([name], consumer=providers.CONSUMER).values.get(name)
    except Exception as e:  # noqa: BLE001
        logger.debug("Vault key %s not read: %s", name, e)
    with _lock:
        _vault_keys[at] = (time.monotonic(), key)
    return key


# ── Which provider answers a model ──────────────────────────────────────────


def split(name: Optional[str]) -> tuple[Optional[str], str]:
    """``"openai:gpt-5"`` → ``("openai", "gpt-5")``; a Mistral model has no provider."""
    from app.agents_runtime import providers

    provider, model = providers.split_model(name)
    return (None if provider == "mistral" else provider), model


def resolve(name: str) -> Target:
    """Where the caller's workspace calls ``name``. Raises :class:`ProviderUnavailable`."""
    slug, model = split(name)
    row = connection(slug) if slug else None
    card = next((m for m in row["models"] if m["id"] == model), None) if row else None
    if row and card:
        return Target(slug=slug, kind=row["kind"], base_url=row["base_url"], key=key_of(row), model=model,
                      label=row["name"], max_output=card.get("max_output"))
    if slug in ("openai", "anthropic"):
        key = _vault_key(slug, _caller())
        if key:
            preset = kinds.BY_ID[slug]
            return Target(slug=slug, kind=slug, base_url=preset["base_url"], key=key, model=model,
                          label=preset["name"])
    raise ProviderUnavailable(why_not(name) or f"'{name}' cannot be used here.")


def why_not(name: str, workspace_id: Optional[str] = _CALLER) -> str:
    """Why a workspace cannot use another provider's model; "" when it can."""
    ws = _caller() if workspace_id is _CALLER else workspace_id
    slug, model = split(name)
    if slug is None:
        return ""
    row = connection(slug, ws)
    if row and any(m["id"] == model for m in row["models"]):
        return ""
    if _in_vault(slug, ws):
        return ""
    if row:
        return f"'{model}' has not been added to {row['name']} (Settings → AI models)."
    known = next((r for r in rows() if r["slug"] == slug), None)
    where = "this workspace" if ws else "the platform"
    if known and not known["enabled"]:
        return f"{known['name']} is switched off (Settings → AI models)."
    if known:
        return f"{known['name']} is not available to {where} (Settings → AI models)."
    return f"No provider '{slug}' is connected for {where} (Settings → AI models)."


def targets() -> dict[str, dict]:
    """Every provider the caller's workspace can use, as the Tool Service is told of it."""
    out: dict[str, dict] = {}
    for r in connected():
        try:
            out[r["slug"]] = {"kind": r["kind"], "base_url": r["base_url"], "key": key_of(r), "label": r["name"]}
        except ProviderUnavailable as e:
            logger.warning("%s", e)
    for slug in ("openai", "anthropic"):
        key = _vault_key(slug, _caller()) if slug not in out else None
        if key:
            preset = kinds.BY_ID[slug]
            out[slug] = {"kind": slug, "base_url": preset["base_url"], "key": key, "label": preset["name"]}
    return out


# ── Changing connections ────────────────────────────────────────────────────


def _slug(name: str, kind: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:30].strip("-") or kind.replace("_", "-")
    if base in _RESERVED or (base in ("openai", "anthropic") and base != kind):
        base = f"{base}-models"
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def _clean_models(models: Iterable[dict]) -> list[dict]:
    out: dict[str, dict] = {}
    for m in models:
        card = kinds.model_card(m)
        out[card["id"]] = card
    if not out:
        raise ProviderError("Choose at least one model.")
    if len(out) > 500:
        raise ProviderError("Choose at most 500 models.")
    return list(out.values())


def _set_key(p: ModelProvider, key: str) -> None:
    from app.auth.mistral_keys import hint
    from app.vault import crypto

    key = key.strip().strip("\"'")
    if any(c.isspace() for c in key) or not key.isascii():
        raise ProviderError("That does not look like an API key.")
    try:
        p.key_ciphertext = crypto.encrypt(key, entry_id=_entry(p.id), version=p.key_version or 1)
    except crypto.VaultCryptoError as e:
        raise ProviderError(f"The key cannot be stored: {e}") from e
    p.key_hint = hint(key)


def _clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not 1 <= len(name) <= 60:
        raise ProviderError("Enter a name of at most 60 characters.")
    return name


def _set_workspaces(p: ModelProvider, everywhere: bool, ids: Iterable[str]) -> None:
    ids = list(dict.fromkeys(ids))
    if not everywhere and not ids:
        raise ProviderError("Choose at least one workspace, or all of them.")
    p.all_workspaces, p.workspace_ids_json = everywhere, json.dumps([] if everywhere else ids)


def create(*, kind: str, name: str, base_url: Optional[str], key: str, models: list[dict],
           all_workspaces: bool, workspace_ids: list[str], actor: str = "") -> dict:
    if kind not in kinds.BY_ID:
        raise ProviderError("Choose a provider.")
    if kinds.BY_ID[kind]["key"] == "required" and not key.strip():
        raise ProviderError("Enter the API key.")
    if kinds.BY_ID[kind]["key"] == "none":
        key = ""
    name = _clean_name(name)
    with _session() as db:
        p = ModelProvider(id=uuid.uuid4().hex, kind=kind, name=name, key_version=1, enabled=True,
                          slug=_slug(name, kind, {s for (s,) in db.query(ModelProvider.slug)}),
                          base_url=kinds.normalise_base_url(kind, base_url),
                          models_json=json.dumps(_clean_models(models)), checked_at=_now(), created_by=actor)
        _set_workspaces(p, all_workspaces, workspace_ids)
        if key.strip():
            _set_key(p, key)
        db.add(p)
        db.commit()
        out = _row(p)
    forget()
    return out


def install(slug: str, *, kind: str, name: str, base_url: str, models: list[dict], key: str = "") -> None:
    """Create or replace a connection under a fixed prefix, for every workspace: a
    packaged workflow brings the ones its agents use (deploy_templates/bootstrap_deploy.py)."""
    with _session() as db:
        p = db.query(ModelProvider).filter(ModelProvider.slug == slug).first()
        if p is None:
            p = ModelProvider(id=uuid.uuid4().hex, slug=slug, key_version=0)
            db.add(p)
        p.kind, p.name, p.base_url = kind, _clean_name(name), kinds.normalise_base_url(kind, base_url)
        p.models_json, p.enabled = json.dumps(_clean_models(models)), True
        p.key_version, p.key_ciphertext, p.key_hint = (p.key_version or 0) + 1, None, None
        _set_workspaces(p, True, [])
        if key.strip():
            _set_key(p, key)
        db.commit()
    forget()


def update(provider_id: str, *, name: Optional[str] = None, base_url: Optional[str] = None,
           key: Optional[str] = None, models: Optional[list[dict]] = None, all_workspaces: Optional[bool] = None,
           workspace_ids: Optional[list[str]] = None, enabled: Optional[bool] = None) -> dict:
    with _session() as db:
        p = db.get(ModelProvider, provider_id)
        if p is None:
            raise KeyError(provider_id)
        if kinds.BY_ID.get(p.kind, {}).get("key") == "none":
            key = None
        if name is not None:
            p.name = _clean_name(name)
        if base_url is not None:
            new = kinds.normalise_base_url(p.kind, base_url)
            if new != p.base_url and p.key_ciphertext and not (key or "").strip():
                # A stored key is never sent to an address it was not entered for.
                raise ProviderError("Enter the API key again to use another base URL.")
            p.base_url = new
        if (key or "").strip():
            p.key_version = (p.key_version or 1) + 1
            _set_key(p, key)
            p.error = None
        if models is not None:
            p.models_json = json.dumps(_clean_models(models))
        if all_workspaces is not None or workspace_ids is not None:
            _set_workspaces(p, bool(p.all_workspaces if all_workspaces is None else all_workspaces),
                            _loads(p.workspace_ids_json) if workspace_ids is None else workspace_ids)
        if enabled is not None:
            p.enabled = enabled
        db.commit()
        out = _row(p)
    forget()
    return out


def checked(provider_id: str, *, models: Optional[list[dict]] = None, error: Optional[str] = None) -> None:
    """Record the outcome of reading a provider's model list again."""
    with _session() as db:
        p = db.get(ModelProvider, provider_id)
        if p is None:
            return
        p.checked_at, p.error = _now(), error
        if models is not None:
            p.models_json = json.dumps(models)
        db.commit()
    forget()


def delete(provider_id: str) -> Optional[dict]:
    with _session() as db:
        p = db.get(ModelProvider, provider_id)
        if p is None:
            return None
        out = _row(p)
        db.delete(p)
        db.commit()
    forget()
    return out


def forget_workspace(workspace_id: str) -> None:
    """A deleted workspace is taken off every connection."""
    for r in rows():
        if workspace_id in r["workspace_ids"]:
            with _session() as db:
                p = db.get(ModelProvider, r["id"])
                if p is not None:
                    p.workspace_ids_json = json.dumps([w for w in r["workspace_ids"] if w != workspace_id])
                    db.commit()
    forget()


def rotate_keys(db) -> tuple[int, list[str]]:
    """Re-encrypt every key with the newest master key, in the caller's transaction."""
    from app.vault import crypto

    done, failed = 0, []
    for p in db.query(ModelProvider).filter(ModelProvider.key_ciphertext.isnot(None)).all():
        try:
            p.key_ciphertext = crypto.rotate(p.key_ciphertext)
            done += 1
        except crypto.VaultCryptoError:
            failed.append(p.name)
    return done, failed


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
