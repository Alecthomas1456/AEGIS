"""Lightweight real vision backend — multi-person pose + optional face ID.

This is the "free + local + no torch" detection path. Stack:

    MediaPipe Tasks PoseLandmarker  (multi-person, 33 keypoints)
    Simple IoU tracker              (stable track IDs across frames)
    InsightFace + ONNX Runtime      (512-D ArcFace embeddings, optional)

Everything CPU, everything local after first model download (~22 MB total).
Falls back gracefully: if PoseLandmarker can't download its model it uses
single-person mp.solutions.pose; if InsightFace isn't installed it just
skips embeddings (everyone stays UNKNOWN). No checkpoints to manage.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path

import numpy as np

from ..schemas import Clothing, Keypoint
from .backend import RawDetection
from .face_lite import build_face_matcher
from .multi_pose import MultiPoseRunner

log = logging.getLogger("aegis.vision.lite")

_PERSON_H_M = 1.7
_FACE_EMBED_EVERY_N = 8   # embed every Nth frame per track (CPU budget)
_TRACK_MAX_AGE_S = 6.0    # keep a track alive through brief occlusion
_IOU_MATCH_T = 0.10       # tolerate fast motion / pose changes
_CENTER_MATCH_PX = 220    # fallback: match by bbox-center proximity


def _iou(a, b) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    aa = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    bb = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = aa + bb - inter
    return inter / union if union > 0 else 0.0


class _IouTracker:
    """Greedy IoU matching tracker. One assignment per frame, age out stale."""

    def __init__(self):
        self._next = 1
        self._tracks: dict[int, tuple[tuple, float]] = {}  # id -> (bbox, ts)

    def assign(self, bboxes: list[tuple], ts: float) -> list[int]:
        ids: list[int] = [-1] * len(bboxes)
        used: set[int] = set()
        # Sort tracks newest-first so the most recently seen wins ties.
        existing = sorted(
            self._tracks.items(), key=lambda kv: kv[1][1], reverse=True
        )
        for tid, (tbox, _) in existing:
            # Primary: best IoU above threshold.
            best_i, best_iou = -1, _IOU_MATCH_T
            for i, b in enumerate(bboxes):
                if i in used:
                    continue
                iou = _iou(tbox, b)
                if iou > best_iou:
                    best_iou = iou
                    best_i = i
            # Fallback: nearest bbox center (handles fast motion where IoU
            # drops to ~0 between frames but it's clearly the same person).
            if best_i < 0:
                tcx = (tbox[0] + tbox[2]) / 2
                tcy = (tbox[1] + tbox[3]) / 2
                best_d = _CENTER_MATCH_PX
                for i, b in enumerate(bboxes):
                    if i in used:
                        continue
                    bcx = (b[0] + b[2]) / 2
                    bcy = (b[1] + b[3]) / 2
                    d = ((bcx - tcx) ** 2 + (bcy - tcy) ** 2) ** 0.5
                    if d < best_d:
                        best_d = d
                        best_i = i
            if best_i >= 0:
                ids[best_i] = tid
                used.add(best_i)
                self._tracks[tid] = (bboxes[best_i], ts)
        # New tracks for unmatched detections
        for i, b in enumerate(bboxes):
            if ids[i] == -1:
                tid = self._next
                self._next += 1
                ids[i] = tid
                self._tracks[tid] = (b, ts)
        # Age out
        for tid in list(self._tracks.keys()):
            if ts - self._tracks[tid][1] > _TRACK_MAX_AGE_S:
                self._tracks.pop(tid, None)
        return ids


class LiteVisionBackend:
    name = "lite"

    def __init__(self) -> None:
        # Pose model files live under data/models/ so they're cached offline.
        from ..config import get_settings

        s = get_settings()
        self._model_dir = s.abs_path("data/models")

        # Detect-then-pose: a dedicated object detector finds EVERY person
        # (near or far), then a lightweight per-crop pose runs on each box.
        # This is the PRIMARY path. The heavier MultiPoseRunner (a 6-pose
        # PoseLandmarker graph) is only built as a fallback when the detector
        # is unavailable — loading it unconditionally wasted a big chunk of
        # memory it never used in detect+pose mode.
        self._pose = None
        self._detector = None
        self._crop_pose = None
        #: Non-person objects seen in the most recent frame (vehicles, bags,
        #: knife/scissors). Read by the camera pipeline for vehicle tracking
        #: and weapon incidents. Stays empty when the detector is unavailable —
        #: never populated with guesses.
        self.last_objects: list[dict] = []
        try:
            from .person_detector import PersonDetector

            self._detector = PersonDetector(self._model_dir, max_people=8)
            self._crop_pose = self._build_crop_pose()
        except Exception as e:  # noqa: BLE001
            log.warning("person detector unavailable (%s) — multi-pose fallback", e)
            self._detector = None
            self._crop_pose = None
        if self._detector is None or self._crop_pose is None:
            self._pose = MultiPoseRunner(self._model_dir, num_poses=6)

        # det_size 480 (vs 320) detects smaller / partially-occluded faces
        # better — helps hoodies, side angles, and people further from the cam.
        self._face = build_face_matcher()
        if self._face is None:
            log.info("Face matcher unavailable — running pose-only")
        self._tracker = _IouTracker()
        self._frame_counter: dict[int, int] = {}
        # MediaPipe's legacy solutions.pose leaks a little native memory on
        # every .process() call. On a 24/7 feed that climbed into tens of GB
        # and thrashed swap (the laptop-overheating / freeze bug). Recycle the
        # graph every N per-crop calls — a brief, invisible re-init that frees
        # the accumulated memory.
        self._pose_calls = 0
        self._pose_recycle_every = 1500
        log.info(
            "LiteVisionBackend ready (mode=%s, face=%s)",
            "detect+pose" if self._detector else "multi-pose",
            getattr(self._face, "name", "off"),
        )

    def _build_crop_pose(self):
        """A static-image MediaPipe pose used per person crop (independent
        frames). Factored out so it can be recycled to bound memory growth."""
        import mediapipe as mp

        return mp.solutions.pose.Pose(
            static_image_mode=True,
            model_complexity=1,
            enable_segmentation=False,
            min_detection_confidence=0.3,
        )

    def _recycle_crop_pose(self) -> None:
        old = self._crop_pose
        try:
            self._crop_pose = self._build_crop_pose()
        except Exception as e:  # noqa: BLE001
            log.warning("crop-pose recycle failed: %s", e)
            return
        if old is not None:
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass

    async def warmup(self) -> None:
        import asyncio
        await asyncio.sleep(0)

    async def process(
        self, frame_bgr: np.ndarray, camera_id: str
    ) -> list[RawDetection]:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._process_sync, frame_bgr)

    def _process_sync(self, frame_bgr: np.ndarray) -> list[RawDetection]:
        h, w = frame_bgr.shape[:2]
        bboxes: list[tuple[float, float, float, float]] = []
        kpts_lists: list[list[Keypoint]] = []

        if self._detector is not None and self._crop_pose is not None:
            # --- Detect-then-pose: object detector + pose per crop ---
            # One inference pass yields people AND the other COCO classes that
            # matter to a security system (vehicles, bags, knife/scissors).
            # Non-person objects are stashed for the pipeline to act on; they
            # are never tracked as people.
            all_dets = self._detector.detect_all(frame_bgr)
            self.last_objects = [
                {"label": d.label, "bbox": [d.x1, d.y1, d.x2, d.y2],
                 "score": round(d.score, 3)}
                for d in all_dets if d.label and d.label != "person"
            ]
            for (dx1, dy1, dx2, dy2, _score) in (
                (d.x1, d.y1, d.x2, d.y2, d.score)
                for d in all_dets if d.label == "person"
            ):
                kps = self._pose_in_crop(frame_bgr, dx1, dy1, dx2, dy2, w, h)
                if kps is None:
                    # Detector saw a person but pose failed (tiny / occluded);
                    # still report a box so they're tracked + counted.
                    bboxes.append((dx1, dy1, dx2, dy2))
                    kpts_lists.append(_box_keypoints(dx1, dy1, dx2, dy2))
                    continue
                xs = [k.x for k in kps if k.conf > 0.3]
                ys = [k.y for k in kps if k.conf > 0.3]
                if not xs:
                    continue
                bboxes.append(
                    (max(0.0, min(xs)), max(0.0, min(ys)),
                     min(float(w), max(xs)), min(float(h), max(ys)))
                )
                kpts_lists.append(kps)
        else:
            # --- Fallback: whole-frame multi-pose ---
            for pts in self._pose.detect(frame_bgr):
                kps: list[Keypoint] = []
                xs: list[float] = []
                ys: list[float] = []
                for (px, py, vis) in pts:
                    kps.append(Keypoint(x=float(px), y=float(py), conf=float(vis)))
                    if vis > 0.3:
                        xs.append(px)
                        ys.append(py)
                if len(kps) < 33 or not xs:
                    continue
                bboxes.append(
                    (max(0.0, min(xs)), max(0.0, min(ys)),
                     min(float(w), max(xs)), min(float(h), max(ys)))
                )
                kpts_lists.append(kps)

        if not bboxes:
            return []

        track_ids = self._tracker.assign(bboxes, time.time())

        # Detect every face ONCE on the full frame — far more reliable than
        # running detection on a tight per-track crop. Each face is then
        # assigned to a track by spatial overlap with the person bbox.
        all_faces: list[tuple[tuple[float, float, float, float], np.ndarray, float]] = []
        if self._face is not None:
            try:
                all_faces = self._face.detect_all(frame_bgr)
            except Exception as e:  # noqa: BLE001
                log.debug("face detect_all failed: %s", e)
        used_faces: set[int] = set()

        fy = (h / 2.0) / np.tan(np.radians(78.0) / 2.0)
        detections: list[RawDetection] = []
        for (bbox, kps, tid) in zip(bboxes, kpts_lists, track_ids):
            x1, y1, x2, y2 = bbox
            body_px = max(1.0, y2 - y1)
            depth = float(np.clip(_PERSON_H_M * fy / body_px, 0.4, 14.0))
            clothing = self._sample_clothing(frame_bgr, bbox)

            emb, conf, crop = self._assign_face(
                frame_bgr, bbox, all_faces, used_faces
            )

            detections.append(
                RawDetection(
                    track_id=int(tid),
                    bbox=bbox,
                    mask_rle=None,
                    keypoints=kps,
                    depth_median=depth,
                    clothing=clothing,
                    face_embedding=emb,
                    face_confidence=conf,
                    face_crop=crop,
                )
            )
        return detections

    # ---- helpers ---------------------------------------------------------

    def _assign_face(
        self,
        frame: np.ndarray,
        person_bbox: tuple[float, float, float, float],
        all_faces: list,
        used: set,
    ):
        """Pick the face most likely to belong to this person. Tolerant of:
          - close-up framing where the person bbox cuts off the head (face
            center is ABOVE the bbox top, but still within the column).
          - slight horizontal margin (camera angles).
        Each face is consumed once so two people can't claim the same one."""
        if not all_faces:
            return None, 0.0, None
        px1, py1, px2, py2 = person_bbox
        bw = max(1.0, px2 - px1)
        bh = max(1.0, py2 - py1)
        # Horizontal margin = 25 % of body width on each side (lean torsos,
        # camera angles). Vertical: allow faces WELL above the bbox top — in
        # close-up / selfie framing MediaPipe often boxes only the torso while
        # the face detector finds the head far above it. The horizontal column
        # gate keeps us from stealing a neighbour's face. Lower bound = mid-
        # body (faces never live below the waist).
        x_lo = px1 - 0.25 * bw
        x_hi = px2 + 0.25 * bw
        y_lo = py1 - 1.20 * bh
        y_hi = py1 + 0.55 * bh
        best_i = -1
        best_size = 0.0
        for i, (fb, _emb, _q) in enumerate(all_faces):
            if i in used:
                continue
            fx1, fy1, fx2, fy2 = fb
            cx = (fx1 + fx2) / 2
            cy = (fy1 + fy2) / 2
            if not (x_lo <= cx <= x_hi and y_lo <= cy <= y_hi):
                continue
            sz = (fx2 - fx1) * (fy2 - fy1)
            if sz > best_size:
                best_size = sz
                best_i = i
        if best_i < 0:
            return None, 0.0, None
        used.add(best_i)
        (fx1, fy1, fx2, fy2), emb, q = all_faces[best_i]
        mw = (fx2 - fx1) * 0.30
        mh = (fy2 - fy1) * 0.30
        h, w = frame.shape[:2]
        cx1 = max(0, int(fx1 - mw))
        cy1 = max(0, int(fy1 - mh))
        cx2 = min(w, int(fx2 + mw))
        cy2 = min(h, int(fy2 + mh))
        crop = frame[cy1:cy2, cx1:cx2].copy() if cx2 > cx1 and cy2 > cy1 else None
        return emb, float(q), crop

    def _pose_in_crop(
        self,
        frame: np.ndarray,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        w: int,
        h: int,
    ) -> list[Keypoint] | None:
        """Run pose on a person's cropped box. Because the crop is 'zoomed in'
        on that one person, even a far/small person fills it and is detected
        reliably. Keypoints are mapped back to full-frame coordinates."""
        import cv2

        # Expand the box ~18% so limbs aren't clipped.
        bw = x2 - x1
        bh = y2 - y1
        ex = bw * 0.18
        ey = bh * 0.18
        cx1 = int(max(0, x1 - ex))
        cy1 = int(max(0, y1 - ey))
        cx2 = int(min(w, x2 + ex))
        cy2 = int(min(h, y2 + ey))
        if cx2 - cx1 < 12 or cy2 - cy1 < 24:
            return None
        crop = frame[cy1:cy2, cx1:cx2]
        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        # Periodically recycle the legacy pose graph to release leaked memory.
        self._pose_calls += 1
        if self._pose_calls >= self._pose_recycle_every:
            self._pose_calls = 0
            self._recycle_crop_pose()
        res = self._crop_pose.process(rgb)  # type: ignore[union-attr]
        lm = getattr(res, "pose_landmarks", None)
        if lm is None or len(lm.landmark) < 33:
            return None
        ch, cw = crop.shape[:2]
        return [
            Keypoint(
                x=float(cx1 + p.x * cw),
                y=float(cy1 + p.y * ch),
                conf=float(getattr(p, "visibility", 1.0)),
            )
            for p in lm.landmark
        ]

    def _maybe_embed_face(
        self,
        frame: np.ndarray,
        kps: list[Keypoint],
        track_id: int,
        w: int,
        h: int,
    ):
        if self._face is None:
            return None, 0.0, None
        n = self._frame_counter.get(track_id, 0) + 1
        self._frame_counter[track_id] = n
        # Throttle: only attempt embedding every Nth frame per track.
        if n % _FACE_EMBED_EVERY_N != 1:
            return None, 0.0, None
        crop = self._face_crop(frame, kps, w, h)
        if crop is None:
            return None, 0.0, None
        emb, conf = self._face.embed(crop)
        return emb, conf, crop

    def _face_crop(
        self, frame: np.ndarray, kps: list[Keypoint], w: int, h: int
    ) -> np.ndarray | None:
        # MediaPipe Pose: 0=nose, 7/8=ears, 11/12=shoulders.
        if len(kps) < 13:
            return None
        nose = kps[0]
        l_sh, r_sh = kps[11], kps[12]
        if nose.conf < 0.3 or l_sh.conf < 0.3 or r_sh.conf < 0.3:
            return None
        cx, cy = nose.x, nose.y
        face_h = abs(((l_sh.y + r_sh.y) / 2) - cy)
        face_w = abs(kps[7].x - kps[8].x) if kps[7].conf > 0.3 and kps[8].conf > 0.3 else face_h * 0.8
        side = max(face_w, face_h, 60) * 1.5
        x1 = max(0, int(cx - side / 2))
        y1 = max(0, int(cy - side / 2))
        x2 = min(w, int(cx + side / 2))
        y2 = min(h, int(cy + side / 2))
        if x2 - x1 < 32 or y2 - y1 < 32:
            return None
        return frame[y1:y2, x1:x2].copy()

    def _sample_clothing(self, frame: np.ndarray, bbox) -> Clothing:
        x1, y1, x2, y2 = (int(v) for v in bbox)
        cy = int(y1 + (y2 - y1) * 0.4)
        cx1 = int(x1 + (x2 - x1) * 0.3)
        cx2 = int(x1 + (x2 - x1) * 0.7)
        roi = frame[max(0, cy - 8) : cy + 8, max(0, cx1) : max(cx1 + 1, cx2)]
        if roi.size == 0:
            return Clothing()
        b, g, r = (float(v) for v in roi.reshape(-1, 3).mean(axis=0))
        return Clothing(top_color=_name_color(r, g, b), top_type="top", bottom_color="unknown")


def _box_keypoints(
    x1: float, y1: float, x2: float, y2: float
) -> list[Keypoint]:
    """Synthesize a plausible 33-point skeleton inside a bbox — used when the
    detector found a person but pose couldn't resolve joints (very far / very
    occluded). Keeps them tracked + counted with a coarse stick figure."""
    cx = (x1 + x2) / 2
    w = (x2 - x1) / 2
    head = y1 + (y2 - y1) * 0.10
    sh = y1 + (y2 - y1) * 0.26
    hip = y1 + (y2 - y1) * 0.58
    knee = y1 + (y2 - y1) * 0.80
    foot = y2
    pts: list[tuple[float, float]] = [(cx, head)] * 11
    pts += [(cx - w * 0.6, sh), (cx + w * 0.6, sh)]          # 11-12 shoulders
    pts += [(cx - w * 0.8, (sh + hip) / 2), (cx + w * 0.8, (sh + hip) / 2)]
    pts += [(cx - w, hip), (cx + w, hip)]                    # 15-16 wrists
    pts += [(cx - w, hip)] * 6                               # 17-22 hands
    pts += [(cx - w * 0.4, hip), (cx + w * 0.4, hip)]        # 23-24 hips
    pts += [(cx - w * 0.4, knee), (cx + w * 0.4, knee)]      # 25-26 knees
    pts += [(cx - w * 0.4, foot), (cx + w * 0.4, foot)]      # 27-28 ankles
    pts += [(cx, foot)] * 4                                  # 29-32 feet
    return [Keypoint(x=p[0], y=p[1], conf=0.4) for p in pts[:33]]


def _name_color(r: float, g: float, b: float) -> str:
    if max(r, g, b) < 60:
        return "black"
    if min(r, g, b) > 180:
        return "white"
    if r > g and r > b:
        return "red"
    if g > r and g > b:
        return "green"
    if b > r and b > g:
        return "blue"
    return "gray"
