"""Serve latest JPEG per camera + saved face captures + world splat PLY."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse

from ..config import get_settings
from ..vision.pipeline import CameraSnapshotStore



def make_snapshots_router(
    store: CameraSnapshotStore, captures_dir: str, spaces=None
) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api", tags=["snapshots"])

    captures_root = Path(captures_dir).resolve()

    @router.get("/splat")
    async def splat_file():
        # Serve the ACTIVE Space's splat (resolved per request so switching
        # Spaces swaps the rendered house with no restart). 404 -> the frontend
        # falls back to the grid view.
        path = spaces.active_splat_path() if spaces is not None else None
        if path is None or not path.exists():
            raise HTTPException(404, "splat not found")
        return FileResponse(
            path,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/outside")
    async def outside_image():
        # Serve the ACTIVE Space's aerial/top-view image for the Outside tab.
        path = spaces.active_outside_path() if spaces is not None else None
        if path is None or not path.exists():
            raise HTTPException(404, "no outside image")
        return FileResponse(path, headers={"Cache-Control": "no-store"})

    @router.get("/snapshots/{camera_id}.jpg")
    async def latest_snapshot(camera_id: str):
        v = store.get(camera_id)
        if not v:
            raise HTTPException(404, "no frame yet")
        _, jpg = v
        return Response(
            content=jpg,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/captures/{person_id}/{filename}")
    async def get_capture(person_id: str, filename: str):
        # Path traversal guard (filename must be a bare name).
        if "/" in filename or "\\" in filename or ".." in filename:
            raise HTTPException(400, "bad path")
        p = (captures_root / person_id / filename).resolve()
        if not str(p).startswith(str(captures_root)):
            raise HTTPException(400, "bad path")
        if not p.exists():
            cand = _find_capture(captures_root, filename)
            if cand is not None:
                p = cand
        if not p.exists():
            raise HTTPException(404, "capture not found")
        return FileResponse(p, media_type="image/jpeg")

    return router


def _find_capture(root: Path, filename: str) -> Path | None:
    """BOUNDED fallback lookup for a capture that isn't in the requested
    person's folder (merged profiles keep images in the original person's dir;
    pre-attribution staging files live in _staging/<track>/).

    Critically this does NOT recurse the whole captures tree — the old
    ``rglob`` walked every file on the async event loop, so a burst of
    legitimate 404s (e.g. missing ``*_full.jpg`` scenes) stalled the camera
    pipeline and froze the app. We only probe one directory level under the
    captures root and under _staging, which is O(number of profiles).
    """
    # One level: <person_id>/<filename> across all profile folders.
    try:
        for d in root.iterdir():
            if not d.is_dir() or d.name == "_staging":
                continue
            cand = d / filename
            if cand.is_file():
                return cand.resolve()
    except OSError:
        pass
    # Staging: _staging/<track dir>/<filename>.
    staging = root / "_staging"
    if staging.is_dir():
        try:
            for d in staging.iterdir():
                if not d.is_dir():
                    continue
                cand = d / filename
                if cand.is_file():
                    return cand.resolve()
        except OSError:
            pass
    return None
