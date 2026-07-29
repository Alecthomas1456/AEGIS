"""REST routes for person profiles + manual capture/upload/edit/delete."""
from __future__ import annotations

import logging
import time
from pathlib import Path

import cv2
import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from ..config import get_settings
from ..persons.repository import PersonRepository
from ..vision.face_lite import get_face_matcher
from ..vision.pipeline import CameraSnapshotStore

log = logging.getLogger("aegis.api.persons")



def _lap_sharpness(img: np.ndarray) -> float:
    """Variance-of-Laplacian focus metric (matches vision.pipeline)."""
    try:
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
        return float(cv2.Laplacian(g, cv2.CV_64F).var())
    except Exception:  # noqa: BLE001
        return 0.0


def make_persons_router(
    repo: PersonRepository, snapshots: CameraSnapshotStore | None = None
) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/persons", tags=["persons"])

    @router.get("")
    async def list_persons():
        recs = await repo.all_persons()
        out = []
        for r in recs:
            best = await repo.best_screenshot(r.id)
            thumb = None
            if best:
                # Capture filenames are unique (timestamped), so the URL already
                # changes when the best face changes — no volatile cache-bust
                # needed. A constantly-changing ?v= forced every thumbnail to
                # refetch every poll, hammering the backend.
                thumb = f"/api/captures/{r.id}/{Path(best).name}"
            out.append(
                {
                    "id": r.id,
                    "name": r.name,
                    "status": r.status,
                    "visit_count": r.visit_count,
                    "first_seen": r.first_seen,
                    "last_seen": r.last_seen,
                    "flagged": r.flagged,
                    "thumbnail": thumb,
                }
            )
        return out

    @router.get("/{person_id}")
    async def get_person(person_id: str):
        p = await repo.profile(person_id)
        if not p:
            raise HTTPException(404, "person not found")
        return p

    @router.post("/{person_id}/promote")
    async def promote(person_id: str):
        await repo.promote_watchlist(person_id)
        return {"ok": True}

    @router.post("/{person_id}/status")
    async def set_status(person_id: str, status: str = Form(...)):
        try:
            await repo.set_status(person_id, status)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True, "status": status}

    @router.post("/{person_id}/family")
    async def set_family(person_id: str, is_family: bool = Form(...)):
        """Tag a known person as 'family' (trusted, no alerts) or remove the
        tag. Stored on persons.is_family — separate from the status enum."""
        await repo.set_family(person_id, is_family)
        return {"ok": True, "is_family": is_family}

    @router.post("/{person_id}/rename")
    async def rename(person_id: str, name: str = Form(...)):
        await repo.rename(person_id, name.strip())
        return {"ok": True, "name": name.strip()}

    @router.delete("/{person_id}")
    async def delete_person(person_id: str):
        await repo.delete(person_id)
        return {"ok": True}

    @router.post("/{person_id}/merge")
    async def merge(person_id: str, into: str = Form(...)):
        """Fold this profile (person_id) into `into`. Use to combine a
        duplicate / unsure capture with the real person."""
        if person_id == into:
            raise HTTPException(400, "cannot merge a profile into itself")
        await repo.merge_persons(person_id, into)
        return {"ok": True, "merged_into": into}

    @router.get("/{person_id}/screenshots")
    async def list_screenshots(person_id: str):
        shots = await repo.screenshots_full(person_id)
        for s in shots:
            from pathlib import Path as _P

            path = _P(s["path"])
            s["url"] = f"/api/captures/{person_id}/{path.name}"
            # Only advertise the full scene when the file actually exists. A
            # blanket full_url made the UI request a *_full.jpg for every
            # capture; the misses (body crops, old/manual shots) caused a 404
            # storm that hammered the capture route. One cheap stat avoids it.
            full = path.with_name(f"{path.stem}_full.jpg")
            s["full_url"] = (
                f"/api/captures/{person_id}/{full.name}" if full.exists() else None
            )
        return shots

    @router.post("/screenshot/{screenshot_id}/move")
    async def move_screenshot(
        screenshot_id: int,
        to: str = Form(""),
        new_name: str = Form(""),
    ):
        """Reassign a misfiled capture. Either move it to an existing person
        (`to` = person id) or create a brand-new profile from this very photo
        (`new_name`) and move it there."""
        if new_name.strip():
            path = await repo.screenshot_path(screenshot_id)
            if not path:
                raise HTTPException(404, "capture not found")
            img = cv2.imread(path)
            if img is None:
                raise HTTPException(422, "could not read capture file")
            fm = get_face_matcher()
            if fm is None:
                raise HTTPException(503, "no face matcher installed")
            emb, _conf = fm.embed(img)
            if emb is None:
                raise HTTPException(422, "no face detected in that capture")
            pid = await repo.upsert_known(new_name.strip(), emb, status="known")
            await repo.add_embedding(pid, emb)
            await repo.move_screenshot(screenshot_id, pid)
            return {"ok": True, "moved_to": pid, "created": new_name.strip()}
        if not to:
            raise HTTPException(400, "need 'to' or 'new_name'")
        await repo.move_screenshot(screenshot_id, to)
        return {"ok": True, "moved_to": to}

    @router.delete("/screenshot/{screenshot_id}")
    async def delete_screenshot(screenshot_id: int):
        """Soft-delete: moves the capture into the recycle bin. It's hidden
        from the profile but recoverable until the bin retention purges it."""
        await repo.soft_delete_screenshot(screenshot_id)
        return {"ok": True, "soft_deleted": True}

    @router.post("/{person_id}/add-image")
    async def add_image(person_id: str, file: UploadFile = File(...)):
        """Append another face image to an existing profile's gallery so it
        recognizes this person from more angles."""
        rec = await repo.get(person_id)
        if not rec:
            raise HTTPException(404, "person not found")
        raw = await file.read()
        if not raw:
            raise HTTPException(400, "empty file")
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(400, "not a decodable image")
        fm = get_face_matcher()
        if fm is None:
            raise HTTPException(503, "no face matcher installed")
        emb, conf = fm.embed(img)
        if emb is None:
            raise HTTPException(422, "no face detected in image")
        await repo.add_embedding(person_id, emb)
        s = get_settings()
        cap_dir = Path(s.abs_path(s.captures_dir)) / person_id
        cap_dir.mkdir(parents=True, exist_ok=True)
        stamp = int(time.time())
        path = cap_dir / f"{stamp}.jpg"
        cv2.imwrite(str(path), img)
        cv2.imwrite(str(cap_dir / f"{stamp}_full.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        await repo.add_screenshot_full(
            person_id, str(path), float(conf), "manual", kind="manual",
            sharpness=_lap_sharpness(img),
        )
        gallery_n = await repo.embedding_count(person_id)
        return {"ok": True, "gallery_size": gallery_n + 1}

    @router.post("/capture")
    async def capture(
        camera_id: str = Form(...),
        name: str = Form(...),
        status: str = Form("known"),
    ):
        """Grab the latest webcam JPEG, embed its face, save as a profile."""
        if snapshots is None:
            raise HTTPException(503, "snapshot store unavailable")
        v = snapshots.get(camera_id)
        if v is None:
            raise HTTPException(404, "no frame yet from that camera")
        _, jpg = v
        arr = np.frombuffer(jpg, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(500, "could not decode frame")
        return await _embed_and_store(repo, img, name, status)

    @router.post("/upload")
    async def upload(
        name: str = Form(...),
        status: str = Form("known"),
        file: UploadFile = File(...),
    ):
        """Upload a JPEG/PNG and save as a profile."""
        raw = await file.read()
        if not raw:
            raise HTTPException(400, "empty file")
        arr = np.frombuffer(raw, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise HTTPException(400, "not a decodable image")
        return await _embed_and_store(repo, img, name, status)

    return router


async def _embed_and_store(
    repo: PersonRepository, img: np.ndarray, name: str, status: str
):
    if status not in ("known", "watchlist"):
        raise HTTPException(400, "status must be 'known' or 'watchlist'")
    fm = get_face_matcher()
    if fm is None:
        raise HTTPException(503, "no face matcher installed")
    emb, conf = fm.embed(img)
    if emb is None:
        raise HTTPException(422, "no face detected in image")
    pid = await repo.upsert_known(name.strip(), emb, status=status)
    await repo.add_embedding(pid, emb)
    s = get_settings()
    cap_dir = Path(s.abs_path(s.captures_dir)) / pid
    cap_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    path = cap_dir / f"{ts}.jpg"
    cv2.imwrite(str(path), img)
    # Also stash the full frame so the capture viewer has a scene, and tag the
    # row as a 'manual' face so it's the preferred avatar.
    cv2.imwrite(str(cap_dir / f"{ts}_full.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    await repo.add_screenshot_full(
        pid, str(path), float(conf), "manual", kind="manual",
        sharpness=_lap_sharpness(img),
    )
    return {
        "ok": True,
        "id": pid,
        "name": name.strip(),
        "status": status,
        "embedding_dim": int(emb.shape[0]),
        "score": float(conf),
    }
