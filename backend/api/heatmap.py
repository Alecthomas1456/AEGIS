"""REST route for the aggregated occupancy heatmap."""
from __future__ import annotations

from fastapi import APIRouter

from ..persons.repository import PersonRepository



def make_heatmap_router(repo: PersonRepository) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/heatmap", tags=["heatmap"])

    @router.get("")
    async def heatmap(floor: int = 0):
        cells = await repo.heatmap_for_floor(floor)
        return {"floor": floor, "cells": cells}

    @router.get("/floors")
    async def floors():
        return {"floors": await repo.heatmap_floors()}

    return router
