"""REST routes for motion/alert clips.

A clip is stored as a JPEG flipbook (fast to seek, cheap to sample a few frames
from) with an optional MP4 rendered alongside it for playback and sharing.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse, Response

from ..config import get_settings
from ..persons.repository import PersonRepository

log = logging.getLogger("aegis.api.clips")


def make_clips_router(repo: PersonRepository) -> APIRouter:
    # Built inside the factory so a second call cannot double-register routes.
    router = APIRouter(prefix="/api/clips", tags=["clips"])
    s = get_settings()
    clips_root = s.abs_path("data/clips")

    def _with_urls(clips: list[dict]) -> list[dict]:
        for c in clips:
            c["frame_urls"] = [
                f"/clips/{c['id']}/frame_{i:04d}.jpg" for i in range(c["frames"])
            ]
            c["video_url"] = f"/api/clips/{c['id']}/video.mp4"
        return clips

    def _clip_dir(clip_id: str) -> Path:
        # Reject anything that could climb out of the clips root.
        if "/" in clip_id or "\\" in clip_id or ".." in clip_id:
            raise HTTPException(status_code=400, detail="invalid clip id")
        return clips_root / clip_id

    @router.get("")
    async def list_clips(limit: int = 40):
        return _with_urls(await repo.recent_clips(limit))

    @router.get("/for-person/{person_id}")
    async def clips_for_person(person_id: str, limit: int = 20):
        return _with_urls(await repo.clips_for_person(person_id, limit))

    @router.get("/{clip_id}/frames")
    async def clip_frames(
        clip_id: str,
        count: int = Query(8, ge=1, le=64,
                           description="how many frames to sample, evenly spaced"),
        start: float = Query(0.0, ge=0.0, le=1.0),
        end: float = Query(1.0, ge=0.0, le=1.0),
    ):
        """Evenly-spaced frames across a slice of the clip.

        Sampling across the whole clip beats reading the first N frames: the
        interesting moment is rarely at the very start.
        """
        cdir = _clip_dir(clip_id)
        if not cdir.is_dir():
            raise HTTPException(status_code=404, detail="no such clip")

        loop = asyncio.get_running_loop()
        names = await loop.run_in_executor(
            None, lambda: sorted(p.name for p in cdir.glob("frame_*.jpg"))
        )
        if not names:
            return {"clip_id": clip_id, "total_frames": 0, "frames": []}

        lo = max(0, min(len(names) - 1, int(len(names) * min(start, end))))
        hi = max(lo + 1, min(len(names), int(len(names) * max(start, end)) or len(names)))
        window = names[lo:hi]
        if count >= len(window):
            picked = list(range(len(window)))
        else:
            step = (len(window) - 1) / (count - 1) if count > 1 else 0
            picked = [round(i * step) for i in range(count)]

        return {
            "clip_id": clip_id,
            "total_frames": len(names),
            "window": [lo, hi],
            "frames": [
                {
                    "index": lo + i,
                    "name": window[i],
                    "url": f"/clips/{clip_id}/{window[i]}",
                }
                for i in picked
            ],
        }

    @router.get("/{clip_id}/frame/{index}.jpg")
    async def clip_frame(clip_id: str, index: int):
        cdir = _clip_dir(clip_id)
        path = cdir / f"frame_{index:04d}.jpg"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="no such frame")
        return FileResponse(path, media_type="image/jpeg")

    @router.get("/{clip_id}/video.mp4")
    async def clip_video(clip_id: str, fps: int = Query(0, ge=0, le=30)):
        """Render (and cache) an MP4 from the flipbook.

        ffmpeg is a hard requirement for this endpoint only; everything else
        works without it, so its absence is reported rather than fatal.
        """
        cdir = _clip_dir(clip_id)
        if not cdir.is_dir():
            raise HTTPException(status_code=404, detail="no such clip")

        out = cdir / "clip.mp4"
        if out.is_file() and out.stat().st_size > 0:
            return FileResponse(out, media_type="video/mp4",
                                filename=f"{clip_id}.mp4")

        if not shutil.which("ffmpeg"):
            raise HTTPException(
                status_code=503,
                detail="ffmpeg is not installed — install it to export clips as video",
            )

        row = await repo.clip_by_id(clip_id) if hasattr(repo, "clip_by_id") else None
        rate = fps or (int(row["fps"]) if row and row.get("fps") else 4)

        def _render() -> tuple[bool, str]:
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", str(max(1, rate)),
                "-i", str(cdir / "frame_%04d.jpg"),
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                # Even dimensions are required by yuv420p; odd-sized captures
                # otherwise fail with an unhelpful encoder error.
                "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                str(out),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            return proc.returncode == 0, (proc.stderr or "")[-500:]

        loop = asyncio.get_running_loop()
        try:
            ok, err = await loop.run_in_executor(None, _render)
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504, detail="video render timed out") from None
        if not ok:
            log.warning("ffmpeg failed for clip %s: %s", clip_id, err)
            raise HTTPException(status_code=500, detail=f"video render failed: {err}")

        return FileResponse(out, media_type="video/mp4", filename=f"{clip_id}.mp4")

    @router.delete("/{clip_id}")
    async def delete_clip(clip_id: str, permanent: bool = False):
        """Soft-delete by default (recoverable from the bin for the retention
        window); ``?permanent=true`` removes this one clip and its frames.

        v1 called ``purge_recycled_clips(0)`` here, whose cutoff of "now" purged
        *every* binned clip — deleting one clip emptied the whole recycle bin,
        and the ids from the first call were discarded so those frame folders
        were orphaned on disk forever.
        """
        if not permanent:
            await repo.soft_delete_clip(clip_id)
            return {"ok": True, "soft_deleted": True}

        await repo.soft_delete_clip(clip_id)
        removed = await repo.purge_clip(clip_id) if hasattr(repo, "purge_clip") else 0
        cdir = _clip_dir(clip_id)
        if cdir.exists():
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, lambda: shutil.rmtree(cdir, ignore_errors=True))
        return {"ok": True, "deleted_permanently": True, "rows_removed": removed}

    @router.head("/{clip_id}/video.mp4")
    async def clip_video_head(clip_id: str):
        out = _clip_dir(clip_id) / "clip.mp4"
        return Response(status_code=200 if out.is_file() else 404)

    return router
