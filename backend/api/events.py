"""REST route for the global event log."""
from __future__ import annotations

from fastapi import APIRouter

from ..persons.repository import PersonRepository



def make_events_router(repo: PersonRepository) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/events", tags=["events"])

    @router.get("")
    async def recent(limit: int = 100):
        return await repo.recent_events(limit)

    return router
