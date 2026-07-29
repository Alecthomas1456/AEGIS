"""Deterministic fake vision backend.

Generates 1-3 PersonObjects per frame with smoothly varying state so the
frontend renders motion convincingly. Used in AEGIS_MODE=mock and as a
fallback if the real backend fails to load.
"""
from __future__ import annotations

import asyncio
import math
import random
import time

import numpy as np

from ..schemas import Clothing, Keypoint
from .backend import RawDetection


# Synthetic faces - assigning some "known" embeddings so the matcher resolves them.
KNOWN_FACES = [
    ("Aiden", 0.92, [1.0, 0.0, 0.0]),
    ("Mom", 0.94, [0.0, 1.0, 0.0]),
]


def _stable_embedding(name: str, dim: int = 128) -> np.ndarray:
    rng = np.random.default_rng(abs(hash(name)) % (2**32))
    v = rng.normal(0, 1, dim).astype(np.float32)
    v /= np.linalg.norm(v) + 1e-8
    return v


def _stranger_embedding(track_id: int, dim: int = 128) -> np.ndarray:
    rng = np.random.default_rng(track_id * 7919 + 13)
    v = rng.normal(0, 1, dim).astype(np.float32)
    v /= np.linalg.norm(v) + 1e-8
    return v


def _box_to_keypoints(x1: float, y1: float, x2: float, y2: float) -> list[Keypoint]:
    """Synthesize a 33-point MediaPipe-ish skeleton from a bbox."""
    cx = (x1 + x2) / 2
    head_y = y1 + (y2 - y1) * 0.1
    shoulder_y = y1 + (y2 - y1) * 0.25
    hip_y = y1 + (y2 - y1) * 0.6
    knee_y = y1 + (y2 - y1) * 0.85
    foot_y = y2
    w = (x2 - x1) / 2

    pts: list[tuple[float, float]] = []
    # 0-10: face landmarks (clustered around head)
    for _ in range(11):
        pts.append((cx, head_y))
    # 11-12 shoulders
    pts.append((cx - w * 0.7, shoulder_y))
    pts.append((cx + w * 0.7, shoulder_y))
    # 13-14 elbows
    pts.append((cx - w * 0.9, (shoulder_y + hip_y) / 2))
    pts.append((cx + w * 0.9, (shoulder_y + hip_y) / 2))
    # 15-16 wrists
    pts.append((cx - w * 1.1, hip_y))
    pts.append((cx + w * 1.1, hip_y))
    # 17-22 hand landmarks (cluster)
    for _ in range(6):
        pts.append((cx - w * 1.15, hip_y))
    # 23-24 hips
    pts.append((cx - w * 0.5, hip_y))
    pts.append((cx + w * 0.5, hip_y))
    # 25-26 knees
    pts.append((cx - w * 0.5, knee_y))
    pts.append((cx + w * 0.5, knee_y))
    # 27-28 ankles
    pts.append((cx - w * 0.5, foot_y))
    pts.append((cx + w * 0.5, foot_y))
    # 29-32 foot landmarks
    for _ in range(4):
        pts.append((cx, foot_y))

    assert len(pts) == 33
    return [Keypoint(x=p[0], y=p[1], conf=0.9) for p in pts]


class MockVisionBackend:
    name = "mock"

    def __init__(self):
        self._t0 = time.monotonic()
        self._next_track_id = 100
        # Map camera_id -> dict of stable tracks
        self._tracks: dict[str, dict[int, dict]] = {}

    async def warmup(self) -> None:
        await asyncio.sleep(0)

    async def process(self, frame_bgr: np.ndarray, camera_id: str) -> list[RawDetection]:
        await asyncio.sleep(0)
        h, w = frame_bgr.shape[:2]
        t = time.monotonic() - self._t0

        # Stable population per camera, occasional new "stranger" appears.
        cam_tracks = self._tracks.setdefault(camera_id, {})
        if not cam_tracks:
            # Seed with one known person.
            tid = self._next_track_id
            self._next_track_id += 1
            cam_tracks[tid] = {
                "phase": random.random() * math.tau,
                "name": "Aiden",
                "is_known": True,
                "is_watchlist": False,
                "speed": 0.5,
                "first_seen": t,
            }

        # Periodically introduce a new stranger then remove them.
        cycle = int(t / 25) % 3
        if cycle == 1 and len(cam_tracks) < 2:
            tid = self._next_track_id
            self._next_track_id += 1
            cam_tracks[tid] = {
                "phase": random.random() * math.tau,
                "name": f"UNKNOWN_{tid:02d}",
                "is_known": False,
                "is_watchlist": (tid % 7 == 0),
                "speed": 1.5,
                "first_seen": t,
            }
        elif cycle == 2 and len(cam_tracks) > 1:
            # remove the most recent stranger
            strangers = [k for k, v in cam_tracks.items() if not v["is_known"]]
            if strangers:
                cam_tracks.pop(max(strangers))

        detections: list[RawDetection] = []
        for tid, st in cam_tracks.items():
            # Figure-8 motion in image coords
            phase = st["phase"]
            cx = w / 2 + math.sin(t * 0.6 + phase) * w * 0.32
            cy = h / 2 + math.sin(t * 1.2 + phase) * h * 0.18
            # Tall bbox so the projected keypoints estimate a realistic
            # ~1.75 m standing height through the pinhole model.
            bw, bh = 80.0, 255.0
            x1 = max(0.0, cx - bw / 2)
            y1 = max(0.0, cy - bh / 2)
            x2 = min(float(w), cx + bw / 2)
            y2 = min(float(h), cy + bh / 2)
            bbox = (x1, y1, x2, y2)

            # Distance varies by camera + phase (kept tight so height_estimate
            # stays near ~1.75 m for the demo).
            depth = 3.0 + math.sin(t * 0.3 + phase) * 0.6

            if st["is_known"]:
                emb = _stable_embedding(st["name"])
                fconf = 0.93
            else:
                emb = _stranger_embedding(tid)
                fconf = 0.88

            det = RawDetection(
                track_id=tid,
                bbox=bbox,
                mask_rle=None,
                keypoints=_box_to_keypoints(x1, y1, x2, y2),
                depth_median=depth,
                clothing=Clothing(
                    top_color="red" if not st["is_known"] else "blue",
                    top_type="jacket",
                    bottom_color="black",
                ),
                face_embedding=emb,
                face_confidence=fconf,
                face_crop=frame_bgr[
                    int(y1) : int(y1 + 60), int(cx - 30) : int(cx + 30)
                ].copy()
                if y1 + 60 < h
                else None,
            )
            detections.append(det)
        return detections
