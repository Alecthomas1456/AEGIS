"""REST routes for the world config + 4-corner homography calibration."""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..projection import (
    build_camera_matrix,
    infer_anchor_from_homography,
    solve_homography,
)
from ..schemas import WorldConfigMsg
from ..websocket.hub import WebSocketHub
from ..world import WorldConfig, WorldStore

log = logging.getLogger("aegis.api.world")



class CalibrateRequest(BaseModel):
    # 4 image-pixel corners the user dragged, in order.
    src_corners: list[list[float]]
    # Matching real-world floor points (meters, X/Z), same order.
    dst_corners: list[list[float]]
    resolution: list[int] = [640, 480]
    fov_h: float = 78.0
    zone: str = ""


def make_world_router(store: WorldStore, hub: WebSocketHub) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/world", tags=["world"])

    @router.get("/config")
    async def get_config():
        return store.get().model_dump()

    @router.post("/config")
    async def set_config(cfg: WorldConfig):
        new = store.set(cfg)
        await hub.broadcast(
            "stream", WorldConfigMsg(config=new.model_dump())
        )
        return {"ok": True, "cameras": len(new.cameras)}

    @router.post("/calibrate/{cam_id}")
    async def calibrate(cam_id: str, req: CalibrateRequest):
        if len(req.src_corners) < 4 or len(req.dst_corners) < 4:
            raise HTTPException(400, "need 4 corner correspondences")
        try:
            H = solve_homography(req.src_corners, req.dst_corners)
            w, h = req.resolution
            K = build_camera_matrix(req.fov_h, w, h)
            anchor = infer_anchor_from_homography(H, K, req.dst_corners)
        except Exception as e:  # noqa: BLE001
            log.exception("calibration failed for %s", cam_id)
            raise HTTPException(422, f"calibration failed: {e}")
        if req.zone:
            anchor["zone"] = req.zone
        new = store.update_camera(cam_id, anchor)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        return {"ok": True, "anchor": anchor}

    return router
