"""REST routes for user-built homes ("Spaces").

Create / list / activate / delete / rename Spaces, import a finished Gaussian
splat (.ply/.splat) or mesh (.glb), save the floors/zones a user drew, and
reset a Space. Reconstruction-from-video endpoints are added by
``attach_reconstruct_routes`` once a recon backend is available.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from ..schemas import SpacesMsg, WorldConfigMsg
from ..spaces import SpacesManager
from ..websocket.hub import WebSocketHub
from ..world import WorldConfig

log = logging.getLogger("aegis.api.spaces")

_MAX_SPLAT_BYTES = 600 * 1024 * 1024   # 600 MB — splats get big
_SPLAT_SUFFIXES = (".ply", ".splat", ".ksplat")
_MODEL_SUFFIXES = (".glb", ".gltf", ".bin", ".png", ".jpg", ".jpeg", ".obj", ".mtl")


class CreateSpaceReq(BaseModel):
    name: str = "My Home"
    activate: bool = True


class RenameReq(BaseModel):
    name: str


async def _broadcast_state(spaces: SpacesManager, hub: WebSocketHub) -> None:
    await hub.broadcast(
        "stream",
        SpacesMsg(
            spaces=spaces.list_spaces_public(),
            active_id=spaces.active_id(),
            needs_setup=spaces.needs_setup(),
        ),
    )


async def _broadcast_world(spaces: SpacesManager, hub: WebSocketHub) -> None:
    if spaces.world_store is not None:
        await hub.broadcast(
            "stream", WorldConfigMsg(config=spaces.world_store.get().model_dump())
        )


def make_spaces_router(spaces: SpacesManager, hub: WebSocketHub, recon=None) -> APIRouter:
    router = APIRouter(prefix="/api/spaces", tags=["spaces"])

    @router.get("/recon/status")
    async def recon_status():
        if recon is None:
            return {"available": False, "msg": "reconstruction not configured"}
        ok, msg = recon.available()
        return {"available": ok, "msg": msg, "engine": getattr(recon.backend, "name", "?")}

    @router.get("")
    async def list_spaces():
        return {
            "spaces": spaces.list_spaces_public(),
            "active_id": spaces.active_id(),
            "needs_setup": spaces.needs_setup(),
        }

    @router.post("")
    async def create_space(req: CreateSpaceReq):
        meta = spaces.create(req.name, source="empty")
        if req.activate:
            spaces.activate(meta.id)
        await _broadcast_state(spaces, hub)
        if req.activate:
            await _broadcast_world(spaces, hub)
        return {"ok": True, "space": meta.model_dump(), "active_id": spaces.active_id()}

    @router.get("/{sid}")
    async def get_space(sid: str):
        meta = spaces._load_meta(sid)
        if meta is None:
            raise HTTPException(404, "space not found")
        return {"space": meta.model_dump(), "world": spaces._load_world(sid).model_dump()}

    @router.post("/{sid}/activate")
    async def activate_space(sid: str):
        try:
            spaces.activate(sid)
        except KeyError:
            raise HTTPException(404, "space not found")
        await _broadcast_state(spaces, hub)
        await _broadcast_world(spaces, hub)
        return {"ok": True, "active_id": spaces.active_id()}

    @router.post("/{sid}/rename")
    async def rename_space(sid: str, req: RenameReq):
        try:
            meta = spaces.rename(sid, req.name)
        except KeyError:
            raise HTTPException(404, "space not found")
        await _broadcast_state(spaces, hub)
        return {"ok": True, "space": meta.model_dump()}

    @router.delete("/{sid}")
    async def delete_space(sid: str):
        # Stop any running reconstruction for this home first so its subprocess
        # doesn't keep writing into a dir we're about to remove.
        if recon is not None:
            recon.cancel(sid)
        new_active = spaces.delete(sid)
        await _broadcast_state(spaces, hub)
        await _broadcast_world(spaces, hub)
        return {"ok": True, "active_id": new_active, "needs_setup": spaces.needs_setup()}

    @router.post("/{sid}/reset")
    async def reset_space(sid: str):
        try:
            meta = spaces.reset(sid)
        except KeyError:
            raise HTTPException(404, "space not found")
        await _broadcast_state(spaces, hub)
        await _broadcast_world(spaces, hub)
        return {"ok": True, "space": meta.model_dump()}

    @router.put("/{sid}/world")
    async def save_world(sid: str, cfg: WorldConfig):
        try:
            meta = spaces.save_world(sid, cfg)
        except KeyError:
            raise HTTPException(404, "space not found")
        await _broadcast_state(spaces, hub)
        if spaces.active_id() == sid:
            await _broadcast_world(spaces, hub)
        return {"ok": True, "space": meta.model_dump()}

    @router.post("/{sid}/splat")
    async def import_splat(sid: str, file: UploadFile = File(...)):
        if spaces._load_meta(sid) is None:
            raise HTTPException(404, "space not found")
        name = (file.filename or "").lower()
        if not name.endswith(_SPLAT_SUFFIXES):
            raise HTTPException(400, f"expected one of {_SPLAT_SUFFIXES}")
        data = await file.read()
        if not data:
            raise HTTPException(400, "empty file")
        if len(data) > _MAX_SPLAT_BYTES:
            raise HTTPException(413, "splat too large")
        meta = spaces.import_splat(sid, data)  # runs auto floor/zone segmentation
        if spaces.active_id() == sid:
            await _broadcast_world(spaces, hub)
        await _broadcast_state(spaces, hub)
        return {"ok": True, "space": meta.model_dump()}

    @router.post("/{sid}/model")
    async def import_model(sid: str, file: UploadFile = File(...)):
        if spaces._load_meta(sid) is None:
            raise HTTPException(404, "space not found")
        fname = file.filename or ""
        if "/" in fname or "\\" in fname or ".." in fname:
            raise HTTPException(400, "bad filename")
        if not fname.lower().endswith(_MODEL_SUFFIXES):
            raise HTTPException(400, f"expected one of {_MODEL_SUFFIXES}")
        data = await file.read()
        if not data:
            raise HTTPException(400, "empty file")
        md = spaces.model_dir(sid)
        md.mkdir(parents=True, exist_ok=True)
        (md / fname).write_bytes(data)
        meta = spaces._refresh_meta(sid)
        if spaces.active_id() == sid:
            spaces._relink_model(sid)
        await _broadcast_state(spaces, hub)
        return {"ok": True, "space": meta.model_dump()}

    @router.post("/{sid}/reconstruct")
    async def reconstruct(
        sid: str,
        files: list[UploadFile] = File(...),
        preset: str = Form("fast"),
    ):
        if spaces._load_meta(sid) is None:
            raise HTTPException(404, "space not found")
        if recon is None:
            raise HTTPException(503, "reconstruction not configured")
        ok, msg = recon.available()
        if not ok:
            raise HTTPException(503, msg)
        # Stage the uploaded videos/photos under the Space; the worker deletes
        # them when the job finishes (kept on interruption for resume).
        staging = spaces.space_dir(sid) / "_uploads"
        staging.mkdir(parents=True, exist_ok=True)
        paths = []
        for f in files:
            fname = (f.filename or "clip").replace("/", "_").replace("\\", "_")
            dest = staging / fname
            dest.write_bytes(await f.read())
            paths.append(dest)
        job = await recon.submit(sid, paths, preset=preset if preset in ("fast", "balanced", "high") else "fast")
        await _broadcast_state(spaces, hub)
        return {"ok": True, "job_id": job.job_id, "stage": job.stage}

    @router.post("/{sid}/reconstruct/cancel")
    async def reconstruct_cancel(sid: str):
        if recon is None:
            return {"ok": False}
        cancelled = recon.cancel(sid)
        return {"ok": cancelled}

    @router.get("/{sid}/reconstruct/status")
    async def reconstruct_status(sid: str):
        # Prefer the live in-memory job; fall back to the persisted state so a
        # reattaching client (after reload) still sees progress.
        live = [j.public() for j in recon.jobs_for(sid)] if recon else []
        if live:
            return {"jobs": live}
        persisted = spaces.job_state(sid)
        return {"jobs": [persisted] if persisted else []}

    @router.post("/{sid}/outside")
    async def import_outside(sid: str, file: UploadFile = File(...)):
        if spaces._load_meta(sid) is None:
            raise HTTPException(404, "space not found")
        fname = (file.filename or "").lower()
        ext = next((e for e in (".jpg", ".jpeg", ".png", ".webp") if fname.endswith(e)), None)
        if ext is None:
            raise HTTPException(400, "expected a .jpg/.png/.webp image")
        data = await file.read()
        if not data:
            raise HTTPException(400, "empty file")
        meta = spaces.import_outside(sid, data, ext)
        await _broadcast_state(spaces, hub)
        return {"ok": True, "space": meta.model_dump()}

    return router

