"""Multi-person 33-keypoint pose via MediaPipe Tasks PoseLandmarker.

Drop-in upgrade from the single-person ``mp.solutions.pose``. Downloads the
~6 MB ``pose_landmarker_lite.task`` model once into ``data/models/`` and is
fully offline thereafter. Fully CPU, no torch, free, MIT-style license.
"""
from __future__ import annotations

import logging
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger("aegis.pose.multi")

MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/pose_landmarker/"
    "pose_landmarker_lite/float16/1/pose_landmarker_lite.task"
)


class MultiPoseRunner:
    """Detects multiple poses per frame. Falls back to single-pose via the
    legacy solutions API if the tasks model can't be loaded."""

    name = "multi-pose"

    def __init__(self, model_dir: Path, num_poses: int = 4) -> None:
        self._mp = None
        self._tasks_landmarker = None
        self._legacy_pose = None
        self._init_tasks(Path(model_dir), num_poses)
        if self._tasks_landmarker is None:
            self._init_legacy()

    # ---- init paths ------------------------------------------------------

    def _ensure_model(self, model_dir: Path) -> Path | None:
        model_dir.mkdir(parents=True, exist_ok=True)
        path = model_dir / "pose_landmarker_lite.task"
        if path.exists() and path.stat().st_size > 1_000_000:
            return path
        try:
            log.info("downloading pose_landmarker_lite.task (~6 MB)…")
            urllib.request.urlretrieve(MODEL_URL, str(path))  # noqa: S310
            return path
        except Exception as e:  # noqa: BLE001
            log.warning("pose model download failed (%s)", e)
            return None

    def _init_tasks(self, model_dir: Path, num_poses: int) -> None:
        try:
            import mediapipe as mp
            from mediapipe.tasks.python.core.base_options import BaseOptions
            from mediapipe.tasks.python import vision as mp_vision
        except ImportError:
            return
        self._mp = mp
        model_path = self._ensure_model(model_dir)
        if model_path is None:
            return
        try:
            opts = mp_vision.PoseLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=str(model_path)),
                running_mode=mp_vision.RunningMode.IMAGE,
                num_poses=int(num_poses),
                min_pose_detection_confidence=0.5,
                min_pose_presence_confidence=0.5,
                min_tracking_confidence=0.5,
            )
            self._tasks_landmarker = mp_vision.PoseLandmarker.create_from_options(opts)
            log.info(
                "MultiPoseRunner ready (PoseLandmarker, num_poses=%d)", num_poses
            )
        except Exception as e:  # noqa: BLE001
            log.warning("PoseLandmarker init failed (%s) — using single-pose", e)
            self._tasks_landmarker = None

    def _init_legacy(self) -> None:
        try:
            import mediapipe as mp
        except ImportError as e:  # noqa: BLE001
            raise ImportError("mediapipe not installed") from e
        self._mp = mp
        self._legacy_pose = mp.solutions.pose.Pose(
            static_image_mode=False,
            model_complexity=1,
            enable_segmentation=False,
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        log.info("MultiPoseRunner ready (legacy single-pose fallback)")

    # ---- process ---------------------------------------------------------

    def detect(self, frame_bgr: np.ndarray):
        """Return a list of pose landmark lists (one per person).

        Each pose landmark list has 33 entries with (x, y, vis) in PIXEL
        coordinates (not normalized).
        """
        import cv2

        h, w = frame_bgr.shape[:2]
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)

        if self._tasks_landmarker is not None:
            assert self._mp is not None
            mp_image = self._mp.Image(
                image_format=self._mp.ImageFormat.SRGB, data=rgb
            )
            res = self._tasks_landmarker.detect(mp_image)
            people = []
            for lms in res.pose_landmarks or []:
                pts = [
                    (float(p.x) * w, float(p.y) * h, float(p.visibility))
                    for p in lms
                ]
                people.append(pts)
            return people

        # Legacy single-pose fallback
        assert self._legacy_pose is not None
        res = self._legacy_pose.process(rgb)
        lm = getattr(res, "pose_landmarks", None)
        if lm is None:
            return []
        return [
            [(float(p.x) * w, float(p.y) * h, float(p.visibility)) for p in lm.landmark]
        ]
