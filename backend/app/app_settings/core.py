"""
Runtime configuration — setting definitions, persisted overrides, effective values.

One value per setting, resolved in this order:

1. an override saved from the Settings page (``runtime_settings.json``),
2. a saved default — "Save as my defaults" on that page (same file),
3. the environment / ``.env`` (what ``Settings()`` loaded at boot),
4. the built-in default in code.

"Reset to default" removes the override, so the value falls back to 2, 3, then
4. "Remove my defaults" drops 2. Keep the file on a volume: it is what makes
both survive a rebuild.

That is the platform's value. A setting with ``scope="workspace"`` can also be
given a value for one workspace (same file, under ``workspaces``), which wins
over all four for work done in that workspace. ``value`` is always the
platform's value; :meth:`SettingsStore.effective` and ``settings.X`` follow the
workspace the caller is working in (:attr:`SettingsStore.workspace_of`).

Settings that are fields of the pydantic ``Settings`` object are written back
onto it, so every existing ``settings.X`` read picks the new value up on its
next call. Settings that are not fields (model routes, frontend options) are
read through :meth:`SettingsStore.value`.

Every process that builds a store (the API, the workflows worker, each Tool
Service worker) watches the overrides file, so a change saved by one process
reaches the others within a couple of seconds. ``on_change`` hooks rebuild
whatever was built from a value (an HTTP client, a database driver).

A setting marked ``apply="restart"`` is saved at once but only takes effect
when the process starts again.

This module has no imports from the application on purpose: the tool service
carries an identical copy (``tool-service/app/runtime_config.py``). Keep the
two in step.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

logger = logging.getLogger(__name__)

#: How often each process checks the overrides file for changes made elsewhere.
WATCH_INTERVAL_SECONDS = 2.0


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    description: str
    icon: str = "settings"
    #: The page of Settings the section is on, e.g. models, building, tools.
    category: str = "platform"


@dataclass(frozen=True)
class SettingDef:
    key: str
    section: str
    label: str
    description: str
    #: string | int | float | bool | enum | model | model_list | secret | json
    type: str = "string"
    #: None: the default of the ``Settings`` field of the same name.
    default: Any = None
    #: Code locations that read the value — shown on the Settings page.
    used_in: tuple[str, ...] = ()
    #: What a user sees change — plain-language areas of the product.
    impact: tuple[str, ...] = ()
    #: live | restart
    apply: str = "live"
    editable: bool = True
    options: tuple[str, ...] = ()
    #: Display labels for ``options``, as (value, label) pairs.
    option_labels: tuple[tuple[str, str], ...] = ()
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    unit: Optional[str] = None
    #: For model settings: the catalog capability the model should have
    #: (chat, function_calling, moderation, ...). A recommendation, not a filter.
    capability: Optional[str] = None
    #: Rows that belong together (one model route = model, effort, timeout, fallback).
    group: Optional[str] = None
    #: A model setting that also accepts "none" (no fallback model).
    allow_none: bool = False
    #: Model-name prefixes this setting refuses (case-insensitive), e.g. the
    #: Codestral family on routes that write tool and activity code.
    exclude_models: tuple[str, ...] = ()
    #: Why ``exclude_models`` are refused — shown with the error and on the page.
    exclude_reason: str = ""
    #: Numeric settings: what happens at the minimum and at the maximum, in a
    #: short sentence each — shown under the control next to default/min/max.
    low_effect: str = ""
    high_effect: str = ""
    #: platform: one value for everyone. workspace: a workspace may have its own.
    scope: str = "platform"
    #: Why a platform-level setting cannot differ per workspace — shown on the page.
    scope_reason: str = ""
    #: Rarely needed: the page keeps it folded away until asked for.
    advanced: bool = False


#: "No value of its own" — None is a possible value.
MISSING: Any = object()

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def coerce(defn: SettingDef, raw: Any) -> Any:
    """``raw`` as the setting's type, or ValueError with a message worth showing."""
    t = defn.type
    if t == "bool":
        if isinstance(raw, bool):
            return raw
        text = str(raw).strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise ValueError(f"{defn.label}: expected true or false")
    if t in ("int", "float"):
        try:
            number = int(raw) if t == "int" else float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{defn.label}: expected a number") from None
        if t == "int" and isinstance(raw, float) and not raw.is_integer():
            raise ValueError(f"{defn.label}: expected a whole number")
        if defn.minimum is not None and number < defn.minimum:
            raise ValueError(f"{defn.label}: must be at least {defn.minimum:g}")
        if defn.maximum is not None and number > defn.maximum:
            raise ValueError(f"{defn.label}: must be at most {defn.maximum:g}")
        return number
    if t == "enum":
        text = str(raw).strip()
        if text not in defn.options:
            raise ValueError(f"{defn.label}: must be one of {', '.join(defn.options)}")
        return text
    if t == "model_list":
        items = raw.split(",") if isinstance(raw, str) else list(raw or [])
        seen: list[str] = []
        for item in items:
            name = str(item).strip()
            if name and name not in seen:
                seen.append(name)
        if not seen:
            raise ValueError(f"{defn.label}: choose at least one model")
        return seen
    if t == "json":
        # Kept as compact JSON text, so every caller sees one string shape.
        if isinstance(raw, (dict, list)):
            return json.dumps(raw, separators=(",", ":"))
        text = "" if raw is None else str(raw).strip()
        if not text:
            return ""
        try:
            return json.dumps(json.loads(text), separators=(",", ":"))
        except ValueError:
            raise ValueError(f"{defn.label}: not valid JSON") from None
    text = "" if raw is None else str(raw).strip()
    if t == "model":
        if not text:
            raise ValueError(f"{defn.label}: a model is required")
        if text.lower() == "none":
            if not defn.allow_none:
                raise ValueError(f"{defn.label}: a model is required")
            return "none"
        if excluded_model(text, defn.exclude_models):
            raise ValueError(f"{defn.label}: {text} cannot be used here. "
                             + (defn.exclude_reason or "Choose another model."))
    return text


def excluded_model(name: str, prefixes) -> bool:
    """True when ``name`` belongs to one of the refused model families."""
    low = (name or "").strip().lower()
    return bool(low) and any(low.startswith(p.lower()) for p in prefixes or ())


def _replace(source: Path, target: Path) -> None:
    """``os.replace``, tried again for a moment: Windows refuses it while another
    process — a worker re-reading the settings, a virus scanner — has the file open."""
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4):
        try:
            return os.replace(source, target)
        except PermissionError:
            time.sleep(wait)
    os.replace(source, target)


class SettingsStore:
    """Definitions + overrides for one service."""

    def __init__(self, sections: Iterable[Section], defs: Iterable[SettingDef],
                 path: str | os.PathLike, target: str, watch: bool = True):
        self.sections = list(sections)
        self.defs = {d.key: d for d in defs}
        self.path = Path(path)
        self.target = target
        self.watch = watch
        self._settings: Any = None
        self._overrides: dict[str, Any] = {}
        self._saved_defaults: dict[str, Any] = {}
        #: workspace id → its own values. Replaced, never changed in place:
        #: ``workspace_value`` reads it without the lock.
        self._workspaces: dict[str, dict[str, Any]] = {}
        #: The workspace the caller is working in, or None. Set by the application.
        self.workspace_of: Callable[[], Optional[str]] = lambda: None
        self._baseline: dict[str, Any] = {}
        self._builtin: dict[str, Any] = {}
        self._running: dict[str, Any] = {}
        self._hooks: list[tuple[frozenset[str], Callable[[], None]]] = []
        self._updated_at: Optional[float] = None
        self._mtime: Optional[float] = None
        self._watcher: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self._overrides, self._saved_defaults, self._workspaces = self._read()

    # ── persistence ────────────────────────────────────────────────────
    def _file_mtime(self) -> Optional[float]:
        try:
            return self.path.stat().st_mtime
        except OSError:
            return None

    def _read(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]:
        """(overrides, saved defaults, values per workspace) from the file."""
        self._mtime = self._file_mtime()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}, {}, {}
        if not isinstance(data, dict):
            return {}, {}, {}
        self._updated_at = data.get("updated_at")
        saved = data.get("workspaces")
        workspaces = {}
        for ws, values in (saved.items() if isinstance(saved, dict) else ()):
            own = {k: v for k, v in self._valid(values).items() if self.defs[k].scope == "workspace"}
            if own:
                workspaces[ws] = own
        return self._valid(data.get("overrides")), self._valid(data.get("defaults")), workspaces

    def _valid(self, values: Any) -> dict[str, Any]:
        """The saved values that still fit a setting."""
        out: dict[str, Any] = {}
        for key, raw in (values.items() if isinstance(values, dict) else ()):
            defn = self.defs.get(key)
            if defn is None:
                continue  # a setting that no longer exists
            try:
                out[key] = coerce(defn, raw)
            except ValueError:
                continue  # an invalid saved value must not stop the service
        return out

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._updated_at = time.time()
        payload = {"version": 1, "updated_at": self._updated_at,
                   "overrides": self._overrides, "defaults": self._saved_defaults,
                   "workspaces": self._workspaces}
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        _replace(tmp, self.path)
        self._mtime = self._file_mtime()

    # ── the settings object ────────────────────────────────────────────
    def _is_field(self, key: str) -> bool:
        fields = getattr(type(self._settings), "model_fields", None) or {}
        return key in fields

    def _from_attr(self, defn: SettingDef, value: Any) -> Any:
        if defn.type == "model_list" and isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    def _to_attr(self, defn: SettingDef, value: Any) -> Any:
        if defn.type == "model_list" and isinstance(value, list):
            return ",".join(value)
        return value

    def install(self, settings_obj: Any) -> None:
        """Snapshot the boot values, then apply every saved override.

        Called once at import time, so restart-only overrides apply here too:
        this *is* the start.
        """
        with self._lock:
            self._settings = settings_obj
            fields = getattr(type(settings_obj), "model_fields", None) or {}
            for key, defn in self.defs.items():
                if key in fields:
                    builtin = defn.default if defn.default is not None else fields[key].default
                    baseline = self._from_attr(defn, getattr(settings_obj, key))
                else:
                    builtin = defn.default
                    env = os.environ.get(key)
                    baseline = builtin
                    if env is not None and env.strip():
                        try:
                            baseline = coerce(defn, env)
                        except ValueError:
                            pass
                self._builtin[key] = self._from_attr(defn, builtin)
                self._baseline[key] = baseline
                if self.is_saved(key) and key in fields:
                    setattr(settings_obj, key, self._to_attr(defn, self.value(key)))
                self._running[key] = self.value(key)
        if self.watch and self._watcher is None:
            self._watcher = threading.Thread(target=self._watch, name="settings-watch", daemon=True)
            self._watcher.start()

    def on_change(self, keys: Iterable[str], fn: Callable[[], None]) -> None:
        """Call ``fn`` whenever one of ``keys`` changes in this process."""
        self._hooks.append((frozenset(keys), fn))

    # ── reads ──────────────────────────────────────────────────────────
    def workspace_value(self, key: str) -> Any:
        """The caller's workspace's own value of ``key``, or MISSING.

        On the path of every ``settings.X`` read, so it does nothing at all
        until some workspace has a value of its own."""
        workspaces = self._workspaces
        if not workspaces:
            return MISSING
        return workspaces.get(self.workspace_of() or "", {}).get(key, MISSING)

    def workspace_attr(self, key: str) -> Any:
        """:meth:`workspace_value` in the shape the ``Settings`` field holds."""
        value = self.workspace_value(key)
        return value if value is MISSING else self._to_attr(self.defs[key], value)

    def effective(self, key: str) -> Any:
        """The value where the caller is working: its workspace's own, else the platform's."""
        own = self.workspace_value(key)
        return self.value(key) if own is MISSING else own

    def workspace_values(self, key: str) -> dict[str, Any]:
        """Workspace id → its own value, for the workspaces that have one."""
        return {ws: own[key] for ws, own in self._workspaces.items() if key in own}

    def value(self, key: str) -> Any:
        with self._lock:
            if key in self._overrides:
                return self._overrides[key]
            return self.default(key)

    def default(self, key: str) -> Any:
        """What "Reset to default" gives: the saved default, else .env, else built-in."""
        with self._lock:
            if key in self._saved_defaults:
                return self._saved_defaults[key]
            return self._baseline.get(key, self.defs[key].default if key in self.defs else None)

    def is_overridden(self, key: str) -> bool:
        return key in self._overrides

    def is_saved(self, key: str) -> bool:
        """Set on the Settings page, as an override or as a saved default."""
        return key in self._overrides or key in self._saved_defaults

    def describe(self, key: str) -> dict:
        defn = self.defs[key]
        value = self.value(key)
        baseline = self._baseline.get(key)
        default = self.default(key)
        builtin = self._builtin.get(key)
        if key in self._overrides:
            source = "override"
        elif key in self._saved_defaults:
            source = "saved_default"
        elif baseline != builtin:
            source = "env"
        else:
            source = "default"
        secret = defn.type == "secret"
        return {
            "key": key,
            "target": self.target,
            "section": defn.section,
            "label": defn.label,
            "description": defn.description,
            "type": defn.type,
            "value": ("••••••••" if value else "") if secret else value,
            "is_set": bool(value),
            "default": ("••••••••" if default else "") if secret else default,
            # Without anything saved on the Settings page: .env, else built-in.
            "base_default": None if secret else baseline,
            "has_saved_default": key in self._saved_defaults,
            "builtin_default": None if secret else builtin,
            "source": source,
            "apply": defn.apply,
            "restart_pending": defn.apply == "restart" and value != self._running.get(key),
            "editable": defn.editable and not secret,
            "used_in": list(defn.used_in),
            "impact": list(defn.impact),
            "options": list(defn.options),
            "option_labels": dict(defn.option_labels),
            "min": defn.minimum,
            "max": defn.maximum,
            "min_effect": defn.low_effect,
            "max_effect": defn.high_effect,
            "unit": defn.unit,
            "capability": defn.capability,
            "group": defn.group,
            "allow_none": defn.allow_none,
            "exclude_models": list(defn.exclude_models),
            "exclude_reason": defn.exclude_reason,
            "scope": defn.scope,
            "scope_reason": defn.scope_reason,
            "advanced": defn.advanced,
            "workspace_values": self.workspace_values(key),
        }

    def export(self) -> dict:
        by_section: dict[str, list[dict]] = {s.id: [] for s in self.sections}
        for key, defn in self.defs.items():
            by_section.setdefault(defn.section, []).append(self.describe(key))
        return {
            "target": self.target,
            "updated_at": self._updated_at,
            "sections": [
                {"id": s.id, "title": s.title, "description": s.description,
                 "icon": s.icon, "category": s.category, "target": self.target,
                 "settings": by_section.get(s.id, [])}
                for s in self.sections
            ],
        }

    # ── writes ─────────────────────────────────────────────────────────
    def _apply_live(self, keys: Iterable[str]) -> None:
        keys = list(keys)
        for key in keys:
            defn = self.defs[key]
            if defn.apply == "live" and self._settings is not None and self._is_field(key):
                setattr(self._settings, key, self._to_attr(defn, self.value(key)))
        changed = set(keys)
        for watched, fn in self._hooks:
            if watched & changed:
                try:
                    fn()
                except Exception as e:  # a hook must never fail a save
                    logger.warning("Settings hook for %s failed: %s", sorted(watched), e)

    def _changed_workspaces(self, change: Callable[[str, dict[str, Any]], None],
                            only: Optional[Iterable[str]] = None) -> set[str]:
        """Run ``change(workspace, its values)`` on copies, keep the result, and
        return the keys that differ. Call with the lock held."""
        before = self._workspaces
        after = {ws: dict(own) for ws, own in before.items()}
        for ws in (list(after) if only is None else only):
            change(ws, after.setdefault(ws, {}))
        self._workspaces = {ws: own for ws, own in after.items() if own}
        changed: set[str] = set()
        for ws in {*before, *after}:
            old, new = before.get(ws, {}), after.get(ws, {})
            changed |= {k for k in {*old, *new} if old.get(k, MISSING) != new.get(k, MISSING)}
        return changed

    def update(self, values: dict[str, Any], workspaces: Optional[Iterable[str]] = None,
               everywhere: bool = False) -> list[str]:
        """Validate every value first, then save them together.

        ``workspaces``: save them as those workspaces' own values, leaving the
        platform's alone. ``everywhere``: save them as the platform's values and
        drop what workspaces had set for the same settings, so all follow.
        """
        unknown = [k for k in values if k not in self.defs]
        if unknown:
            raise ValueError(f"Unknown setting(s): {', '.join(sorted(unknown))}")
        cleaned: dict[str, Any] = {}
        for key, raw in values.items():
            defn = self.defs[key]
            if not defn.editable or defn.type == "secret":
                raise ValueError(f"{defn.label} can only be changed in the environment (.env)")
            if workspaces is not None and defn.scope != "workspace":
                raise ValueError(f"{defn.label} is a platform-level setting: it has one value "
                                 "for every workspace")
            cleaned[key] = coerce(defn, raw)
        if workspaces is not None:
            return self._update_workspaces(cleaned, workspaces)
        with self._lock:
            dropped: set[str] = set()
            if everywhere:
                dropped = self._changed_workspaces(
                    lambda _ws, own: [own.pop(key, None) for key in cleaned])
            changed = []
            for key, value in cleaned.items():
                if value == self.default(key):
                    # Same as the default: no override needed.
                    if self._overrides.pop(key, None) is not None:
                        changed.append(key)
                elif self._overrides.get(key) != value:
                    self._overrides[key] = value
                    changed.append(key)
            if changed or dropped:
                self._save()
                self._apply_live(changed)
            return changed + sorted(dropped - set(changed))

    def _update_workspaces(self, cleaned: dict[str, Any], workspaces: Iterable[str]) -> list[str]:
        def change(_ws: str, own: dict[str, Any]) -> None:
            for key, value in cleaned.items():
                if value == self.value(key):
                    own.pop(key, None)  # same as the platform's: follow it
                else:
                    own[key] = value

        with self._lock:
            changed = self._changed_workspaces(change, only=list(workspaces))
            if changed:
                self._save()
            return sorted(changed)

    def reset_workspaces(self, workspaces: Optional[Iterable[str]] = None,
                         keys: Optional[Iterable[str]] = None,
                         section: Optional[str] = None) -> list[str]:
        """Drop workspaces' own values (None: every workspace's), so they follow
        the platform's again — all, one section's, or the named keys."""
        wanted = None if keys is None else set(keys)

        def change(_ws: str, own: dict[str, Any]) -> None:
            for key in list(own):
                if (wanted is None or key in wanted) and section in (None, self.defs[key].section):
                    del own[key]

        with self._lock:
            changed = self._changed_workspaces(
                change, only=None if workspaces is None else list(workspaces))
            if changed:
                self._save()
            return sorted(changed)

    def capture(self, keys: Iterable[str]) -> dict[str, tuple[Any, dict[str, Any]]]:
        """What is saved now for ``keys``, for :meth:`restore` to put back."""
        with self._lock:
            return {k: (self._overrides.get(k, MISSING), self.workspace_values(k))
                    for k in keys if k in self.defs}

    def restore(self, captured: dict[str, tuple[Any, dict[str, Any]]]) -> None:
        """Undo a change: put back what :meth:`capture` saw."""
        with self._lock:
            for key, (override, _own) in captured.items():
                if override is MISSING:
                    self._overrides.pop(key, None)
                else:
                    self._overrides[key] = override

            def change(ws: str, own: dict[str, Any]) -> None:
                for key, (_override, before) in captured.items():
                    if ws in before:
                        own[key] = before[ws]
                    else:
                        own.pop(key, None)

            self._changed_workspaces(
                change, only={*self._workspaces, *(ws for _o, own in captured.values() for ws in own)})
            self._save()
            self._apply_live(captured)

    def reset(self, keys: Optional[Iterable[str]] = None, section: Optional[str] = None) -> list[str]:
        """Drop overrides — all, one section's, or the named keys. Workspaces'
        own values stay (:meth:`reset_workspaces`)."""
        with self._lock:
            if keys is not None:
                targets = [k for k in keys if k in self._overrides]
            elif section is not None:
                targets = [k for k in self._overrides if self.defs[k].section == section]
            else:
                targets = list(self._overrides)
            for key in targets:
                self._overrides.pop(key, None)
            if targets:
                self._save()
                self._apply_live(targets)
            return targets

    def apply_version(self, values: dict[str, Any]) -> tuple[list[str], list[str]]:
        """Make ``values`` the whole configuration: every setting not named goes
        back to .env / built-in. Saved defaults are kept, not used, and so are
        workspaces' own values.

        Returns (changed, skipped); skipped are values this release no longer
        accepts — an old version must stay usable."""
        with self._lock:
            target: dict[str, Any] = {}
            skipped: list[str] = []
            for key, raw in values.items():
                defn = self.defs.get(key)
                if defn is None or not defn.editable or defn.type == "secret":
                    skipped.append(key)
                    continue
                if raw == self._baseline.get(key):
                    target[key] = raw  # some defaults ("" = unset) are not valid choices
                    continue
                try:
                    target[key] = coerce(defn, raw)
                except ValueError:
                    skipped.append(key)
            before = {k: self.value(k) for k in {*self._overrides, *self._saved_defaults, *target}}
            wanted = {k: target.get(k, self._baseline.get(k)) for k in before}
            self._overrides = {k: v for k, v in wanted.items() if v != self.default(k)}
            self._save()
            changed = [k for k, v in before.items() if v != self.value(k)]
            if changed:
                self._apply_live(changed)
            return changed, skipped

    def save_defaults(self) -> list[str]:
        """Make every current override the default. No value changes: what is in
        effect now is what "Reset to default" returns to from here on."""
        with self._lock:
            keys = list(self._overrides)
            for key, value in self._overrides.items():
                if value == self._baseline.get(key):
                    self._saved_defaults.pop(key, None)  # back to .env / built-in
                else:
                    self._saved_defaults[key] = value
            self._overrides = {}
            if keys:
                self._save()
            return keys

    def clear_defaults(self) -> list[str]:
        """Forget the saved defaults; .env and the built-in defaults apply again.
        Overrides stay."""
        with self._lock:
            keys = list(self._saved_defaults)
            before = {k: self.value(k) for k in keys}
            self._saved_defaults = {}
            for key in [k for k, v in self._overrides.items() if v == self._baseline.get(k)]:
                self._overrides.pop(key)
            if keys:
                self._save()
                self._apply_live([k for k in keys if self.value(k) != before[k]])
            return keys

    # ── changes made by other processes ────────────────────────────────
    def sync(self) -> list[str]:
        """Re-read the file if another process changed it; apply what differs."""
        with self._lock:
            if self._file_mtime() == self._mtime:
                return []
            saved = {*self._overrides, *self._saved_defaults}
            before = {k: self.value(k) for k in saved}
            self._overrides, self._saved_defaults, self._workspaces = self._read()
            changed = [k for k in {*saved, *self._overrides, *self._saved_defaults}
                       if before.get(k, self._baseline.get(k)) != self.value(k)]
            if changed:
                self._apply_live(changed)
            return changed

    def _watch(self) -> None:
        while True:
            time.sleep(WATCH_INTERVAL_SECONDS)
            try:
                changed = self.sync()
                if changed:
                    logger.info("Settings changed elsewhere, applied: %s", ", ".join(sorted(changed)))
            except Exception as e:
                logger.debug("Settings watch: %s", e)
