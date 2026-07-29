"""Recycle bin for soft-deleted face captures."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter

from ..persons.repository import PersonRepository

log = logging.getLogger("aegis.api.recycle")


def make_recycle_router(repo: PersonRepository) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/recycle", tags=["recycle"])

    @router.get("")
    async def list_bin(limit: int = 200):
        return await repo.list_recycled(limit)

    @router.post("/{sid}/restore")
    async def restore(sid: int):
        await repo.restore_screenshot(sid)
        return {"ok": True, "restored": sid}

    @router.delete("/{sid}")
    async def purge_one(sid: int):
        """Permanently delete this one capture from disk + DB."""
        path = await repo.delete_screenshot(sid)
        if path:
            try:
                Path(path).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True}

    @router.post("/purge")
    async def purge_all(older_than_days: float = 0.0):
        """Permanently delete every soft-deleted capture older than N days
        (0 = empty the bin now)."""
        paths = await repo.purge_recycled(older_than_days)
        for p in paths:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True, "purged": len(paths)}

    return router
