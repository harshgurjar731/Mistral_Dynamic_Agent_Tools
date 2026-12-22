"""
The files adapter (design §4.6.4): one folder on the backend's machine.

Connection ``config``: ``{"root": "<absolute folder>", "max_bytes": 5000000}``,
set by an administrator. Built-ins:

    list   {"pattern": "*.csv"}            read   — names, sizes, modified times
    read   {"path", "encoding": "text|base64"}   read
    write  {"path", "content", "encoding", "overwrite": false}   write (read-write connections)

Every path is resolved and must stay inside ``root``: ``..``, absolute paths,
drive letters and links pointing outside are refused. A dry run reports the
write it would make and makes none.
"""

from __future__ import annotations

import base64
import fnmatch
import os
import time
from pathlib import Path
from typing import Any, ClassVar, Optional

from app.gateway.adapters.base import Secret, TestResult
from app.gateway.envelope import AdapterResult, Cost, Effect

DEFAULT_MAX_BYTES = 5_000_000
MAX_LIST = 1000

_INPUT = {
    "list": {"type": "object", "properties": {"pattern": {"type": "string"}}},
    "read": {"type": "object", "required": ["path"], "properties": {
        "path": {"type": "string"}, "encoding": {"type": "string", "enum": ["text", "base64"]}}},
    "write": {"type": "object", "required": ["path", "content"], "properties": {
        "path": {"type": "string"}, "content": {"type": "string"},
        "encoding": {"type": "string", "enum": ["text", "base64"]}, "overwrite": {"type": "boolean"}}},
}
_EFFECT = {"list": "read", "read": "read", "write": "write"}


class PathError(ValueError):
    pass


def inside(root: str, relative: str) -> Path:
    """``relative`` under ``root``, or :class:`PathError`."""
    if not root:
        raise PathError("The connection names no root folder.")
    text = str(relative or "").replace("\\", "/")
    if not text or text.startswith("/") or (len(text) > 1 and text[1] == ":") or "\x00" in text:
        raise PathError(f"'{relative}' must be a path inside the connection's folder.")
    if any(part == ".." for part in text.split("/")):
        raise PathError(f"'{relative}' may not contain '..'.")
    base = Path(root).resolve()
    target = (base / text).resolve()
    if target != base and base not in target.parents:
        raise PathError(f"'{relative}' leads outside the connection's folder.")
    return target


class FilesAdapter:
    kind: ClassVar[str] = "files"
    supports: ClassVar[frozenset] = frozenset()
    config_schema: ClassVar[dict] = {"type": "object", "required": ["root"],
                                     "properties": {"root": {"type": "string"}, "max_bytes": {"type": "integer"}}}

    def builtin_operations(self, conn) -> list:
        from app.gateway.operations import OperationInfo

        return [OperationInfo(ref=f"{conn.name}.{name}", connection=conn.name, name=name, source="builtin",
                              effect=_EFFECT[name], idempotency="natural" if name != "write" else "ledger",
                              input_schema=schema, definition={"builtin": name})
                for name, schema in _INPUT.items()]

    def _max(self, conn) -> int:
        return int((conn.config or {}).get("max_bytes") or DEFAULT_MAX_BYTES)

    def execute(self, conn, secret: Secret, op, args: dict, ctx, key: Optional[str]) -> AdapterResult:
        root = str((conn.config or {}).get("root") or "")
        started = time.monotonic()
        if op.name not in _INPUT:
            return AdapterResult.error("not_found", f"The files adapter has no operation '{op.name}'.")
        try:
            data, effects = {"list": self._list, "read": self._read, "write": self._write}[op.name](conn, root, args)
        except PathError as e:
            return AdapterResult.error("not_permitted", str(e))
        except FileNotFoundError:
            return AdapterResult.error("not_found", f"No file '{args.get('path')}'.")
        except FileExistsError:
            return AdapterResult.error("conflict", f"'{args.get('path')}' exists; pass overwrite to replace it.")
        except OverflowError as e:
            return AdapterResult.error("limit_exceeded", str(e))
        except UnicodeDecodeError:
            return AdapterResult.error("validation_error", f"'{args.get('path')}' is not text; read it as base64.")
        except OSError as e:
            return AdapterResult.error("upstream_error", f"The file system refused: {e.strerror or type(e).__name__}.")
        return AdapterResult(ok=True, data=data, effects=effects,
                             cost=Cost(calls=1, ms=int((time.monotonic() - started) * 1000)))

    def _list(self, conn, root: str, args: dict):
        base = inside(root, ".")
        pattern = str(args.get("pattern") or "*")
        out = []
        for dirpath, _, files in os.walk(base):
            for name in files:
                full = Path(dirpath) / name
                rel = full.relative_to(base).as_posix()
                if not fnmatch.fnmatch(rel, pattern) or full.is_symlink():
                    continue
                st = full.stat()
                out.append({"path": rel, "bytes": st.st_size, "modified": int(st.st_mtime)})
                if len(out) >= MAX_LIST:
                    return {"files": out, "complete": False}, []
        return {"files": sorted(out, key=lambda f: f["path"]), "complete": True}, []

    def _read(self, conn, root: str, args: dict):
        path = inside(root, args.get("path"))
        size = path.stat().st_size
        if size > self._max(conn):
            raise OverflowError(f"'{args.get('path')}' is {size} bytes; at most {self._max(conn)} are read.")
        raw = path.read_bytes()
        if args.get("encoding") == "base64":
            return {"path": args["path"], "content": base64.b64encode(raw).decode(), "encoding": "base64"}, []
        return {"path": args["path"], "content": raw.decode("utf-8"), "encoding": "text"}, []

    def _write(self, conn, root: str, args: dict):
        path = inside(root, args.get("path"))
        raw = base64.b64decode(args["content"]) if args.get("encoding") == "base64" else \
            str(args["content"]).encode("utf-8")
        if len(raw) > self._max(conn):
            raise OverflowError(f"The content is {len(raw)} bytes; at most {self._max(conn)} are written.")
        if path.exists() and not args.get("overwrite"):
            raise FileExistsError(str(path))
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".partial")
        tmp.write_bytes(raw)
        os.replace(tmp, path)
        return {"path": args["path"], "bytes": len(raw)}, [Effect(entity="file", action="put",
                                                                  keys={"path": args["path"]}, count=1)]

    def execute_many(self, conn, secret, items: list, ctx, transaction: bool) -> list:
        return [self.execute(conn, secret, op, args, ctx, None) for op, args in items]

    def simulate(self, conn, secret, op, args: dict, ctx) -> AdapterResult:
        try:
            inside(str((conn.config or {}).get("root") or ""), args.get("path"))
        except PathError as e:
            return AdapterResult.error("not_permitted", str(e))
        return AdapterResult(ok=True, data={"simulated": True, "path": args.get("path"),
                                            "bytes": len(str(args.get("content") or ""))},
                             effects=[Effect(entity="file", action="put", keys={"path": args.get("path")}, count=1)])

    def probe(self, conn, secret, op, args, ctx) -> Optional[bool]:
        if op.name != "write":
            return None
        try:
            path = inside(str((conn.config or {}).get("root") or ""), args.get("path"))
        except PathError:
            return None
        return path.exists()

    def check_output(self, op, data: Any) -> list[str]:
        return []

    def canonical_request(self, op, args: dict) -> dict:
        return {"op": op.name, **{k: v for k, v in args.items() if k != "content"},
                **({"content_digest": __import__("hashlib").sha256(str(args["content"]).encode()).hexdigest()}
                   if "content" in args else {})}

    def secret_values(self, secret: Secret) -> dict[str, str]:
        return {}

    def test(self, conn, secret: Secret) -> TestResult:
        root = str((conn.config or {}).get("root") or "")
        if not root or not os.path.isabs(root) or not os.path.isdir(root):
            return TestResult(False, "config.root must be an existing absolute folder.")
        return TestResult(True, f"{root} is readable." if os.access(root, os.R_OK) else f"{root} is not readable.")

    def discover(self, conn, secret: Secret, scope: Optional[dict] = None) -> dict:
        return {"operations": []}
