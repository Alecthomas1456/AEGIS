"""Incident REST surface — the UI's feed and the agent's wake-up endpoint."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Body, HTTPException, Query, Request

from ..incidents import INCIDENT_KINDS, IncidentBus
from ..security.deps import require_principal

log = logging.getLogger("aegis.api.incidents")


def make_incidents_router(bus: IncidentBus) -> APIRouter:
    router = APIRouter(prefix="/api/incidents", tags=["incidents"])

    @router.get("")
    async def list_incidents(
        status: str | None = Query(None, description="open | acknowledged | resolved | dismissed"),
        kind: str | None = None,
        min_severity: str | None = None,
        since: float | None = None,
        limit: int = 50,
    ) -> dict:
        items = await bus.list(
            status=status, kind=kind, min_severity=min_severity,  # type: ignore[arg-type]
            since=since, limit=limit,
        )
        return {
            "incidents": [i.to_dict() for i in items],
            "open_count": len(await bus.list(status="open", limit=200)),
            "waiters": bus.waiter_count,
        }

    @router.get("/kinds")
    async def kinds() -> dict:
        return {"kinds": list(INCIDENT_KINDS)}

    @router.get("/wait")
    async def wait(
        since: float | None = None,
        timeout: float = 55.0,
        min_severity: str | None = None,
    ) -> dict:
        """Long-poll. Returns `{incidents: []}` on timeout — that is normal.

        Timeout is capped below the common 60 s proxy idle limit so the
        connection is closed cleanly by us rather than by something in between.
        """
        items = await bus.wait(
            since=since, timeout=min(timeout, 55.0),
            min_severity=min_severity,  # type: ignore[arg-type]
        )
        return {"incidents": [i.to_dict() for i in items]}

    @router.get("/{incident_id}")
    async def get_incident(incident_id: str) -> dict:
        inc = await bus.get(incident_id)
        if inc is None:
            raise HTTPException(status_code=404, detail="no such incident")
        return inc.to_dict()

    @router.post("/{incident_id}/status")
    async def set_status(
        request: Request,
        incident_id: str,
        status: str = Body(..., embed=True),
    ) -> dict:
        principal = require_principal(request)
        try:
            inc = await bus.set_status(incident_id, status, by=principal.name)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        if inc is None:
            raise HTTPException(status_code=404, detail="no such incident")
        return inc.to_dict()

    @router.post("/{incident_id}/note")
    async def add_note(
        request: Request,
        incident_id: str,
        text: str = Body(..., embed=True),
    ) -> dict:
        principal = require_principal(request)
        inc = await bus.add_note(incident_id, principal.name, text[:2000])
        if inc is None:
            raise HTTPException(status_code=404, detail="no such incident")
        return inc.to_dict()

    @router.post("")
    async def raise_manual(
        request: Request,
        kind: str = Body("manual"),
        title: str = Body(...),
        detail: str = Body(""),
        severity: str | None = Body(None),
        camera_id: str | None = Body(None),
        person_ids: list[str] | None = Body(None),
    ) -> dict:
        """Raise an incident by hand — used by the UI panic button and by the
        agent when it spots something AEGIS itself did not flag."""
        principal = require_principal(request)
        inc = await bus.raise_incident(
            kind,
            title=title[:200],
            detail=detail[:4000],
            severity=severity,  # type: ignore[arg-type]
            camera_id=camera_id,
            person_ids=person_ids,
            meta={"raised_by": principal.name, "principal_kind": principal.kind},
        )
        if inc is None:
            return {"ok": True, "deduplicated": True}
        return {"ok": True, "incident": inc.to_dict()}

    return router
