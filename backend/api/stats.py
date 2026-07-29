"""REST route for the stats dashboard aggregates."""
from __future__ import annotations

from fastapi import APIRouter

from ..persons.repository import PersonRepository



def make_stats_router(repo: PersonRepository) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/stats", tags=["stats"])

    @router.get("")
    async def stats():
        return await repo.stats_aggregates()

    @router.get("/timeline/{person_id}")
    async def timeline(person_id: str, limit: int = 100):
        return {"timeline": await repo.zone_timeline_for(person_id, limit)}

    return router
