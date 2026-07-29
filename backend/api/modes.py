"""Security mode REST surface."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Body, HTTPException, Request

from ..modes import ModeManager
from ..security.deps import require_principal

log = logging.getLogger("aegis.api.modes")


def make_modes_router(manager: ModeManager) -> APIRouter:
    router = APIRouter(prefix="/api/mode", tags=["mode"])

    @router.get("")
    async def get_mode() -> dict:
        return manager.snapshot()

    @router.post("")
    async def set_mode(
        request: Request,
        mode: str = Body(..., embed=True),
        note: str = Body("", embed=True),
    ) -> dict:
        principal = require_principal(request)
        source = "agent" if principal.kind == "token" else "user"
        try:
            manager.set(mode, source=source, note=note[:200])
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        return manager.snapshot()

    @router.get("/schedule")
    async def schedule() -> dict:
        suggestions, blocking = manager.learner.suggestions()
        return {
            "days_observed": round(manager.learner.days_observed, 1),
            "suggestions": [s.to_dict() for s in suggestions],
            "blocking": blocking,
        }

    return router
