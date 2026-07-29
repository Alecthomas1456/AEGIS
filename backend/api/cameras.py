"""Runtime camera management: list, add, remove, enable/disable feeds."""
from __future__ import annotations

import logging
from typing import Callable

from fastapi import APIRouter, Form, HTTPException
from pydantic import BaseModel

from ..schemas import WorldConfigMsg
from ..world import CameraSpec, WorldStore, camera_id_for_source

log = logging.getLogger("aegis.api.cameras")



class AddCameraRequest(BaseModel):
    source: str  # cv://0, rtsp://..., ext://0
    zone: str = ""
    floor: int = 0
    fov_h: float = 78.0


def make_cameras_router(
    state,
    store: WorldStore,
    hub,
    start_cam: Callable[[str], bool],
    stop_cam: Callable[[str], bool],
) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/cameras", tags=["cameras"])

    @router.get("")
    async def list_cameras():
        cfg = store.get()
        out = []
        for c in cfg.cameras:
            online = (
                c.source in state.cam_tasks
                and not state.cam_tasks[c.source].done()
            )
            has_frame = state.snapshots.get(c.cam_id) is not None
            out.append(
                {
                    "cam_id": c.cam_id,
                    "source": c.source,
                    "name": c.name or c.cam_id,
                    "placement": c.placement or "inside",
                    "zone": c.zone,
                    "floor": c.floor,
                    "fov_h": c.fov_h,
                    "kind": _kind(c.source),
                    "online": online,
                    "streaming": has_frame,
                }
            )
        return out

    @router.post("/{cam_id}/edit")
    async def edit_camera(
        cam_id: str,
        name: str = Form(""),
        placement: str = Form(""),
    ):
        """Rename a camera and/or move it inside/outside. Either field can
        be omitted — only the supplied ones change."""
        cfg = store.get()
        new_cams = []
        found = False
        for c in cfg.cameras:
            if c.cam_id == cam_id:
                found = True
                updates: dict = {}
                if name != "":
                    updates["name"] = name.strip()
                if placement in ("inside", "outside"):
                    updates["placement"] = placement
                if updates:
                    c = c.model_copy(update=updates)
            new_cams.append(c)
        if not found:
            raise HTTPException(404, "camera not found")
        new = cfg.model_copy(update={"cameras": new_cams})
        store.set(new)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        return {
            "ok": True,
            "name": next((c.name for c in new_cams if c.cam_id == cam_id), ""),
            "placement": next((c.placement for c in new_cams if c.cam_id == cam_id), ""),
        }

    @router.post("/add")
    async def add_camera(req: AddCameraRequest):
        cfg = store.get()
        if any(c.source == req.source for c in cfg.cameras):
            raise HTTPException(409, "a camera with that source already exists")
        cam_id = camera_id_for_source(req.source)
        spec = CameraSpec(
            cam_id=cam_id,
            source=req.source,
            world_position=[0.0, 2.2, 0.0] if req.floor != -1 else [0.0, 2.5, 0.0],
            world_rotation_euler_deg=[0, 0, 0],
            fov_h=req.fov_h,
            resolution=[640, 480],
            floor=req.floor,
            zone=req.zone,
        )
        cfg.cameras.append(spec)
        new = store.set(cfg)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))

        started = False
        # ext:// is a placeholder exterior marker with no real stream yet.
        if not req.source.startswith("ext://"):
            started = start_cam(req.source)
        return {"ok": True, "cam_id": cam_id, "streaming": started}

    @router.delete("/{cam_id}")
    async def remove_camera(cam_id: str):
        cfg = store.get()
        spec = next((c for c in cfg.cameras if c.cam_id == cam_id), None)
        if spec is None:
            raise HTTPException(404, "camera not found")
        stop_cam(spec.source)
        cfg.cameras = [c for c in cfg.cameras if c.cam_id != cam_id]
        new = store.set(cfg)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        return {"ok": True}

    @router.post("/{cam_id}/toggle")
    async def toggle_camera(cam_id: str):
        cfg = store.get()
        spec = next((c for c in cfg.cameras if c.cam_id == cam_id), None)
        if spec is None:
            raise HTTPException(404, "camera not found")
        running = (
            spec.source in state.cam_tasks
            and not state.cam_tasks[spec.source].done()
        )
        if running:
            stop_cam(spec.source)
            return {"ok": True, "online": False}
        ok = start_cam(spec.source)
        return {"ok": ok, "online": ok}

    return router


def _kind(source: str) -> str:
    if source.startswith("cv://"):
        return "webcam"
    if source.startswith("rtsp://"):
        return "rtsp"
    if source.startswith("ext://"):
        return "exterior"
    if source.startswith("mock://"):
        return "mock"
    if source.startswith("file://"):
        return "file"
    return "other"
