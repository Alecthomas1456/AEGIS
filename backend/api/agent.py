"""What the connected MCP agent is doing, and whether it is there at all."""
from __future__ import annotations

from fastapi import APIRouter

from ..agent_activity import AgentActivityLog


def make_agent_router(activity: AgentActivityLog, bus) -> APIRouter:
    router = APIRouter(prefix="/api/agent", tags=["agent"])

    @router.get("")
    async def summary() -> dict:
        s = activity.summary()
        # `waiting` is the honest signal that an agent is actually parked on
        # wait_for_incident and will be woken — as opposed to merely having
        # called something recently.
        s["waiting_for_incidents"] = bus.waiter_count
        return s

    @router.get("/activity")
    async def recent(limit: int = 50) -> dict:
        return {"activity": activity.recent(limit)}

    return router
