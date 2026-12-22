"""
System Catalog routes (design §6, §16).

    GET    /systems                                   discovered systems
    GET    /systems/{connection}                      one system and its entities
    GET    /systems/{connection}/entities/{entity}    one entity, with masked sample rows
    POST   /systems/{connection}/discover             discover now
    PATCH  /systems/{connection}/entities/{entity}/fields/{field}
                                                      correct pii, unit, timezone, description
                                                      (``_entity`` for the business key)
    GET    /systems/links                             business system → connection links
    POST   /systems/links/suggest                     candidates for a name (nothing saved)
    POST   /systems/links                             confirm a link
    DELETE /systems/links/{id}                        remove a link
"""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

router = APIRouter(prefix="/systems", tags=["Systems"])


async def _call(fn, *args, **kwargs):
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


class LinkBody(BaseModel):
    business_system: str = Field(min_length=1, max_length=200)
    connection: str = Field(min_length=1, max_length=120)
    entities: list[str] = Field(default_factory=list)


class SuggestBody(BaseModel):
    business_system: str = Field(min_length=1, max_length=200)
    entities: list[str] = Field(default_factory=list)


class FieldCorrection(BaseModel):
    pii: Optional[str] = None
    unit: Optional[str] = None
    timezone: Optional[str] = None
    description: Optional[str] = None
    business_key: Optional[list[str]] = None


@router.get("")
async def list_systems():
    from app.systems import catalog

    return {"systems": await _call(catalog.systems)}


@router.get("/links")
async def list_links():
    from app.systems import linking

    return {"links": await _call(linking.links)}


@router.post("/links/suggest")
async def suggest_link(body: SuggestBody):
    from app.systems import linking

    decision = await _call(linking.decide, body.business_system, body.entities)
    return decision.to_dict()


@router.post("/links")
async def confirm_link(body: LinkBody):
    from app.gateway import connections
    from app.systems import linking

    if await _call(connections.get, body.connection) is None:
        raise HTTPException(status_code=404, detail=f"No connection '{body.connection}'.")
    return await _call(linking.save, body.business_system, body.connection, confirmed_by="user",
                       entities=body.entities)


@router.delete("/links/{link_id}")
async def delete_link(link_id: str):
    from app.systems import linking

    if not await _call(linking.delete, link_id):
        raise HTTPException(status_code=404, detail="No such link.")
    return {"deleted": link_id}


@router.get("/{connection}")
async def get_system(connection: str):
    from app.systems import catalog

    found = await _call(catalog.system, connection)
    if found is None:
        raise HTTPException(status_code=404, detail=f"{connection} has not been discovered.")
    return {**found, "entities": await _call(catalog.entities, connection)}


@router.get("/{connection}/entities/{entity}")
async def get_entity(connection: str, entity: str):
    from app.systems import catalog

    found = await _call(catalog.entity, connection, entity)
    if found is None:
        raise HTTPException(status_code=404, detail=f"No entity {entity} on {connection}.")
    return {**found, "sample": await _call(catalog.samples, connection, entity)}


@router.post("/{connection}/discover")
async def discover(connection: str):
    from app.gateway import connections
    from app.systems import discovery

    if await _call(connections.get, connection) is None:
        raise HTTPException(status_code=404, detail=f"No connection '{connection}'.")
    return await _call(discovery.discover, connection)


@router.patch("/{connection}/entities/{entity}/fields/{field}")
async def correct_field(connection: str, entity: str, field: str, body: FieldCorrection):
    from app.systems import catalog

    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    return await _call(catalog.correct_field, connection, entity, field, changes)
