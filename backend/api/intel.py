"""The intelligence surface: dossiers, appearance, faces, plates, speech.

Everything here is CPU-heavy, so every route offloads to a thread. Nothing runs
on the event loop — this system has frozen a Mac before by doing exactly that.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

import cv2
import numpy as np
from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse

from ..config import get_settings
from ..intel import (
    AttributeExtractor,
    DossierBuilder,
    FaceModelBuilder,
    IntelStore,
    VehicleTracker,
    capabilities,
    get_plate_reader,
)

log = logging.getLogger("aegis.api.intel")

_MAX_FRAMES_SCANNED = 24


def make_intel_router(state) -> APIRouter:
    router = APIRouter(prefix="/api/intel", tags=["intel"])
    s = get_settings()
    clips_root = s.abs_path("data/clips")

    def _store() -> IntelStore:
        return IntelStore.from_repository(state.repo)

    async def _thread(fn, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, lambda: fn(*args, **kwargs))

    # ------------------------------------------------------- capabilities

    @router.get("/capabilities")
    async def intel_capabilities() -> dict:
        return capabilities()

    # ------------------------------------------------------------ dossier

    @router.get("/dossier/{person_id}")
    async def dossier(person_id: str) -> dict:
        builder = DossierBuilder(state.repo, _store())
        result = await builder.build(person_id)
        if not result:
            raise HTTPException(status_code=404, detail="no such person")
        return result

    @router.get("/dossier/{person_id}/summary")
    async def dossier_summary(person_id: str) -> dict:
        builder = DossierBuilder(state.repo, _store())
        return await builder.summarize(person_id)

    # ---------------------------------------------------------- appearance

    @router.get("/appearance")
    async def appearance(person_id: str = "", clip_id: str = "") -> dict:
        if not person_id and not clip_id:
            raise HTTPException(status_code=400, detail="give person_id or clip_id")

        store = _store()
        if person_id:
            rows = await store.appearance_for(person_id, limit=200) \
                if hasattr(store, "appearance_for") else []
            if rows:
                return _summarise_appearance(person_id, rows)

        frames = _clip_frames(clips_root, clip_id) if clip_id else []
        if not frames:
            return {
                "person_id": person_id or None,
                "clip_id": clip_id or None,
                "available": False,
                "reason": ("no stored appearance records and no frames to analyse — "
                           "appearance is captured as people are seen"),
                "observations": 0,
            }

        extractor = AttributeExtractor()
        results = await _thread(_analyse_frames, extractor, frames[:8])
        return {
            "clip_id": clip_id,
            "available": True,
            "frames_analysed": len(results),
            "observations": results,
        }

    # --------------------------------------------------------------- faces

    @router.post("/faces/extract")
    async def extract_faces(
        clip_id: str = Body(""),
        camera_id: str = Body(""),
        max_faces: int = Body(6),
    ) -> dict:
        frames = _gather_frames(state, clips_root, clip_id, camera_id)
        if not frames:
            return {"ok": False, "faces": [], "frames_scanned": 0,
                    "error": "no frames available for that clip or camera"}

        from ..vision.face_lite import get_face_matcher

        matcher = get_face_matcher()
        if matcher is None:
            return {"ok": False, "faces": [], "frames_scanned": 0,
                    "error": "no face matcher installed",
                    "hint": "pip install insightface onnxruntime"}

        faces_dir = s.abs_path("data/faces/_extracted")
        faces_dir.mkdir(parents=True, exist_ok=True)
        result = await _thread(_extract_faces_sync, matcher, frames,
                               max(1, min(max_faces, 16)), faces_dir)

        # Attribute each crop to a known identity where we can.
        gallery = await state.repo.embedding_gallery()
        from ..persons.matcher import best_match_gallery

        for face in result["faces"]:
            emb = face.pop("_embedding", None)
            if emb is None or not gallery:
                continue
            pid, score = best_match_gallery(np.asarray(emb), gallery)
            if pid and score >= 0.42:
                rec = await state.repo.get(pid)
                face["person_id"] = pid
                face["person_name"] = rec.name if rec else pid
                face["match_score"] = round(float(score), 3)
        return result

    def _face_builder() -> FaceModelBuilder:
        return FaceModelBuilder(
            state.repo, _store(),
            faces_dir=s.abs_path("data/faces"),
            captures_dir=s.abs_path(s.captures_dir),
            model_dir=s.abs_path("data/models"),
        )

    @router.post("/face-model/{person_id}")
    async def build_face_model(person_id: str) -> dict:
        """Rebuild now, unconditionally. The expensive one."""
        return await _face_builder().build(person_id)

    @router.get("/face-model/{person_id}")
    async def get_face_model(person_id: str) -> dict:
        """The model as last built, plus current coverage.

        Deliberately read-only and cheap: it never rebuilds, so what comes
        back is exactly what is on disk. ``stale`` says whether newer views
        have landed since — the UI shows that rather than silently serving old
        geometry as current.
        """
        builder = _face_builder()
        coverage = await builder.coverage(person_id)
        model = await builder.stored_model(person_id)
        rows = await _store().face_views_for(person_id)
        from ..intel.face3d import views_signature

        if model is None:
            return {
                "person_id": person_id,
                "available": False,
                "built": False,
                "reason": (
                    "no head model has been built for this person yet"
                    if rows else
                    "no usable face views have been captured for this person yet"
                ),
                "hint": "POST to this URL to build one",
                "mesh_available": False,
                "coverage": coverage,
            }
        model["built"] = True
        model["stale"] = views_signature(rows) != model.get("content_hash")
        model["coverage"] = coverage
        model["mesh_url"] = (
            f"/api/intel/face-model/{person_id}/mesh.glb"
            if model.get("mesh_available") else None
        )
        return model

    @router.post("/face-model/{person_id}/refresh")
    async def refresh_face_model(person_id: str, force: bool = Query(False)) -> dict:
        """Rebuild only if a new capture would actually change the result.

        The same call the camera pipeline makes on its own; exposed so the
        behaviour is testable and so a client can nudge it without paying for
        a full rebuild.
        """
        return await _face_builder().maybe_refresh(person_id, force=force)

    @router.get("/face-model/{person_id}/mesh.glb")
    async def face_model_mesh(person_id: str):
        builder = _face_builder()
        model = await builder.stored_model(person_id)
        path = Path(model["mesh_path"]) if model and model.get("mesh_path") else None
        if path is None or not path.exists():
            raise HTTPException(
                status_code=404,
                detail=(
                    "no head mesh has been built for this person — POST to "
                    f"/api/intel/face-model/{person_id} first"
                ),
            )
        return FileResponse(
            path, media_type="model/gltf-binary", filename=f"{person_id}.glb",
            headers={"Cache-Control": "no-cache"},
        )

    @router.get("/face-model/{person_id}/coverage")
    async def face_coverage(person_id: str) -> dict:
        return await _face_builder().coverage(person_id)

    # -------------------------------------------------------------- plates

    @router.post("/plates")
    async def plates(clip_id: str = Body(""), camera_id: str = Body("")) -> dict:
        reader = get_plate_reader()
        cap = reader.capability()
        if not cap.get("available"):
            return {"ok": False, "available": False, **cap, "plates": []}

        frames = _gather_frames(state, clips_root, clip_id, camera_id, limit=12)
        if not frames:
            return {"ok": False, "available": True, "plates": [],
                    "error": "no frames available for that clip or camera"}

        found = await _thread(_read_plates_sync, reader, frames)
        return {
            "ok": True,
            "available": True,
            "backend": cap.get("backend"),
            "frames_scanned": len(frames),
            "plates": found,
            "note": ("Plate reads on moving vehicles are frequently wrong. "
                     "Always quote the confidence rather than the text alone."),
        }

    @router.get("/vehicles")
    async def list_vehicles(hours: float = Query(168.0, gt=0)) -> dict:
        tracker = VehicleTracker(_store())
        rows = await tracker.list_vehicles()
        cutoff = time.time() - hours * 3600
        rows = [v for v in rows if (v.get("last_seen") or 0) >= cutoff]
        return {"count": len(rows), "vehicles": rows}

    @router.get("/vehicles/{vehicle_id}")
    async def get_vehicle(vehicle_id: str) -> dict:
        tracker = VehicleTracker(_store())
        v = await tracker.get_vehicle(vehicle_id)
        if v is None:
            raise HTTPException(status_code=404, detail="no such vehicle")
        return v

    # --------------------------------------------------------------- audio

    @router.get("/transcripts")
    async def transcripts(minutes: float = Query(10.0, gt=0)) -> dict:
        store = _store()
        rows = await store.recent_transcripts(since=time.time() - minutes * 60,
                                              limit=200)
        listener = getattr(state, "audio", None)
        return {
            "listening": bool(listener and getattr(listener, "running", False)),
            "capability": capabilities().get("audio"),
            "count": len(rows),
            "transcripts": rows,
        }

    @router.get("/transcripts/search")
    async def search_transcripts(q: str, days: float = Query(7.0, gt=0)) -> dict:
        store = _store()
        rows = await store.search_transcripts(q, limit=100)
        cutoff = time.time() - days * 86400
        rows = [r for r in rows if (r.get("ts") or 0) >= cutoff]
        return {"query": q, "count": len(rows), "transcripts": rows}

    @router.get("/name-suggestions")
    async def name_suggestions() -> dict:
        store = _store()
        rows = await store.recent_name_evidence(limit=50)
        return {
            "count": len(rows),
            "suggestions": rows,
            "note": ("These are names overheard near a person, not confirmed "
                     "identities. Confirm with the user before renaming anyone."),
        }

    @router.post("/audio/{action}")
    async def audio_control(action: str) -> dict:
        if action not in ("start", "stop"):
            raise HTTPException(status_code=400, detail="action must be start or stop")
        listener = getattr(state, "audio", None)
        if listener is None:
            return {"ok": False, "error": "audio listener not initialised",
                    "hint": "enable audio in Settings, then restart AEGIS"}
        if action == "start":
            return await _thread(listener.start)
        await _thread(listener.stop)
        return {"ok": True, "running": False}

    # -------------------------------------------------------------- search

    @router.get("/search/people")
    async def search_people(
        color: str = "", zone: str = "", status: str = "",
        hours: float = Query(24.0, gt=0),
    ) -> dict:
        """Find people by description. Matches on recorded appearance, not guesswork."""
        store = _store()
        cutoff = time.time() - hours * 3600
        rows = await store.appearance_since(cutoff) \
            if hasattr(store, "appearance_since") else []

        matches: dict[str, dict] = {}
        needle = color.strip().lower()
        for row in rows:
            if needle and needle not in (
                str(row.get("upper_color") or "").lower(),
                str(row.get("lower_color") or "").lower(),
            ):
                continue
            pid = row.get("person_id")
            if not pid:
                continue
            entry = matches.setdefault(pid, {"person_id": pid, "sightings": 0,
                                             "colors": set(), "cameras": set(),
                                             "last_seen": 0.0})
            entry["sightings"] += 1
            entry["colors"].update(
                c for c in (row.get("upper_color"), row.get("lower_color")) if c
            )
            if row.get("camera_id"):
                entry["cameras"].add(row["camera_id"])
            entry["last_seen"] = max(entry["last_seen"], row.get("ts") or 0)

        out = []
        for pid, entry in matches.items():
            rec = await state.repo.get(pid)
            if status and rec and rec.status != status:
                continue
            if zone:
                # Zone filtering needs the event history rather than appearance.
                visits = await state.repo.zone_visits_for(pid, limit=50) \
                    if hasattr(state.repo, "zone_visits_for") else []
                if not any(zone.lower() in str(v.get("zone", "")).lower() for v in visits):
                    continue
            out.append({
                **entry,
                "colors": sorted(entry["colors"]),
                "cameras": sorted(entry["cameras"]),
                "name": rec.name if rec else None,
                "status": rec.status if rec else None,
            })

        out.sort(key=lambda e: -e["sightings"])
        return {
            "count": len(out),
            "matches": out[:50],
            "searched_hours": hours,
            "note": (None if rows else
                     "No appearance records in that window — appearance is only "
                     "recorded while cameras are running."),
        }

    return router


# ---------------------------------------------------------------- helpers
# All of these are pure/sync so they can be handed to a thread executor.


def _clip_frames(clips_root: Path, clip_id: str, limit: int = _MAX_FRAMES_SCANNED) -> list[np.ndarray]:
    if not clip_id or "/" in clip_id or ".." in clip_id:
        return []
    cdir = clips_root / clip_id
    if not cdir.is_dir():
        return []
    paths = sorted(cdir.glob("frame_*.jpg"))
    if not paths:
        return []
    if len(paths) > limit:
        step = (len(paths) - 1) / (limit - 1) if limit > 1 else 0
        paths = [paths[round(i * step)] for i in range(limit)]
    frames = []
    for p in paths:
        img = cv2.imread(str(p))
        if img is not None:
            frames.append(img)
    return frames


def _gather_frames(state, clips_root: Path, clip_id: str, camera_id: str,
                   limit: int = _MAX_FRAMES_SCANNED) -> list[np.ndarray]:
    if clip_id:
        return _clip_frames(clips_root, clip_id, limit)
    if camera_id:
        latest = state.snapshots.get(camera_id)
        if latest:
            buf = np.frombuffer(latest[1], dtype=np.uint8)
            img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
            if img is not None:
                return [img]
    return []


def _analyse_frames(extractor: AttributeExtractor, frames: list[np.ndarray]) -> list[dict]:
    out = []
    for i, frame in enumerate(frames):
        h, w = frame.shape[:2]
        # Without a detector box, analyse the central region — better than
        # nothing, and clearly labelled as a whole-frame estimate.
        bbox = (w * 0.25, h * 0.1, w * 0.75, h * 0.95)
        try:
            clothing = extractor.clothing(frame, bbox)
            out.append({
                "frame": i,
                "region": "centre of frame (no detection box supplied)",
                "clothing": clothing.to_dict() if hasattr(clothing, "to_dict") else clothing,
            })
        except (ValueError, cv2.error) as e:
            log.warning("appearance analysis failed on frame %d: %s", i, e)
    return out


def _extract_faces_sync(matcher, frames: list[np.ndarray], max_faces: int,
                        out_dir: Path) -> dict:
    """Detect faces across frames, keep the sharpest distinct ones."""
    from ..intel.face3d import estimate_pose, view_quality

    candidates: list[dict] = []
    for idx, frame in enumerate(frames):
        try:
            faces = matcher.detect(frame) if hasattr(matcher, "detect") else []
        except Exception as e:  # noqa: BLE001 - a bad frame must not abort the sweep
            log.warning("face detection failed on frame %d: %s", idx, e)
            continue
        for f in faces or []:
            bbox = getattr(f, "bbox", None)
            if bbox is None:
                continue
            x1, y1, x2, y2 = (int(max(0, v)) for v in bbox[:4])
            crop = frame[y1:y2, x1:x2]
            if crop.size == 0 or crop.shape[0] < 32 or crop.shape[1] < 32:
                continue
            quality = view_quality(frame, bbox, float(getattr(f, "det_score", 0.5)),
                                   getattr(f, "kps", None))
            kps = getattr(f, "kps", None)
            yaw = pitch = roll = 0.0
            if kps is not None:
                yaw, pitch, roll = estimate_pose(np.asarray(kps))
            candidates.append({
                "frame": idx,
                "bbox": [x1, y1, x2, y2],
                "quality": round(float(quality), 3),
                "yaw": round(float(yaw), 1),
                "pitch": round(float(pitch), 1),
                "_crop": crop,
                "_embedding": (getattr(f, "normed_embedding", None).tolist()
                               if getattr(f, "normed_embedding", None) is not None else None),
            })

    candidates.sort(key=lambda c: -c["quality"])
    kept: list[dict] = []
    for cand in candidates:
        # Skip near-duplicates: same region, adjacent frame.
        if any(_iou(cand["bbox"], k["bbox"]) > 0.6 and abs(cand["frame"] - k["frame"]) < 3
               for k in kept):
            continue
        crop = cand.pop("_crop")
        name = f"face_{int(time.time())}_{len(kept)}.jpg"
        path = out_dir / name
        # Upscale small crops so a face is actually legible when reviewed.
        if crop.shape[0] < 160:
            scale = 160 / crop.shape[0]
            crop = cv2.resize(crop, (int(crop.shape[1] * scale), 160),
                              interpolation=cv2.INTER_CUBIC)
        cv2.imwrite(str(path), crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
        cand["url"] = f"/api/captures/_extracted/{name}"
        cand["path"] = str(path)
        kept.append(cand)
        if len(kept) >= max_faces:
            break

    return {"ok": True, "frames_scanned": len(frames), "faces": kept}


def _read_plates_sync(reader, frames: list[np.ndarray]) -> list[dict]:
    seen: dict[str, dict] = {}
    for idx, frame in enumerate(frames):
        try:
            result = reader.read(frame)
        except Exception as e:  # noqa: BLE001
            log.warning("plate read failed on frame %d: %s", idx, e)
            continue
        for plate in result.get("plates", []):
            text = plate.get("text", "")
            if not text:
                continue
            prior = seen.get(text)
            if prior is None or plate.get("confidence", 0) > prior.get("confidence", 0):
                seen[text] = {**plate, "frame": idx, "reads": (prior or {}).get("reads", 0) + 1}
            else:
                prior["reads"] = prior.get("reads", 0) + 1
    out = sorted(seen.values(), key=lambda p: -p.get("confidence", 0))
    return out


def _summarise_appearance(person_id: str, rows: list[dict]) -> dict:
    from collections import Counter

    uppers = Counter(r["upper_color"] for r in rows if r.get("upper_color"))
    lowers = Counter(r["lower_color"] for r in rows if r.get("lower_color"))
    heights = [r["height_m"] for r in rows if r.get("height_m")]
    covered = [r for r in rows if r.get("face_covered")]
    return {
        "person_id": person_id,
        "available": True,
        "observations": len(rows),
        "clothing": {
            "upper": [{"color": c, "seen": n} for c, n in uppers.most_common(5)],
            "lower": [{"color": c, "seen": n} for c, n in lowers.most_common(5)],
            "most_common_outfit": {
                "upper": uppers.most_common(1)[0][0] if uppers else None,
                "lower": lowers.most_common(1)[0][0] if lowers else None,
            },
        },
        "height": {
            "estimate_m": round(sum(heights) / len(heights), 2) if heights else None,
            "samples": len(heights),
            "spread_m": round(max(heights) - min(heights), 2) if len(heights) > 1 else None,
            "insufficient_data": len(heights) < 3,
        },
        "face_covering": {
            "incidents": len(covered),
            "kinds": sorted({r.get("covering_kind") for r in covered if r.get("covering_kind")}),
        },
        "last_seen": max((r.get("ts") or 0) for r in rows) if rows else None,
    }


def _iou(a: list[int], b: list[int]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = iw * ih
    if inter == 0:
        return 0.0
    union = (ax2 - ax1) * (ay2 - ay1) + (bx2 - bx1) * (by2 - by1) - inter
    return inter / union if union > 0 else 0.0
