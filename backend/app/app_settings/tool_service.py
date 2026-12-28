"""
The Tool Service's settings, read and written through its own ``/settings``
endpoints — it owns and persists them (tool-service/app/runtime_config.py).
"""

from __future__ import annotations

from typing import Any, Iterable, Optional

import httpx

from app.config import settings

_TIMEOUT = httpx.Timeout(10.0, connect=3.0)


def _url(path: str) -> str:
    return f"{settings.TOOL_SERVICE_URL.rstrip('/')}{path}"


def _raise_for(resp: httpx.Response) -> None:
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except ValueError:
            detail = None
        raise ValueError(detail or f"Tool Service returned {resp.status_code}")


async def get_settings() -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
        resp = await http.get(_url("/settings"))
    _raise_for(resp)
    return resp.json()


async def update(values: dict[str, Any], everywhere: bool = False) -> dict:
    """Save the platform's values; ``everywhere`` also drops workspaces' own."""
    body: dict[str, Any] = {"values": values}
    if everywhere:
        body["everywhere"] = True
    async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
        resp = await http.put(_url("/settings"), json=body)
    _raise_for(resp)
    return resp.json()


# Workspaces' own values have their own endpoints: a Tool Service too old to know
# them answers 404, instead of saving the values for the whole platform.

async def update_workspaces(values: dict[str, Any], workspace_ids: Iterable[str]) -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
        resp = await http.put(_url("/settings/workspaces"),
                              json={"values": values, "workspace_ids": list(workspace_ids)})
    _raise_for(resp)
    return resp.json()


async def reset_workspaces(workspace_ids: Optional[Iterable[str]] = None,
                           keys: Optional[Iterable[str]] = None,
                           section: Optional[str] = None) -> dict:
    """Drop workspaces' own values (None: every workspace's)."""
    body = {"workspace_ids": None if workspace_ids is None else list(workspace_ids),
            "keys": None if keys is None else list(keys), "section": section}
    async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
        resp = await http.post(_url("/settings/workspaces/reset"), json=body)
    _raise_for(resp)
    return resp.json()


async def apply_version(values: dict[str, Any]) -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
        resp = await http.put(_url("/settings/version"), json={"values": values})
    _raise_for(resp)
    return resp.json()


async def save_defaults() -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
        resp = await http.post(_url("/settings/defaults"))
    _raise_for(resp)
    return resp.json()


async def clear_defaults() -> dict:
    async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
        resp = await http.delete(_url("/settings/defaults"))
    _raise_for(resp)
    return resp.json()


async def reset(keys: Optional[Iterable[str]] = None, section: Optional[str] = None) -> dict:
    body: dict[str, Any] = {}
    if keys is not None:
        body["keys"] = list(keys)
    if section is not None:
        body["section"] = section
    async with httpx.AsyncClient(timeout=_TIMEOUT) as http:
        resp = await http.post(_url("/settings/reset"), json=body)
    _raise_for(resp)
    return resp.json()
