"""Person detection via MediaPipe EfficientDet object detector.

A dedicated object detector finds people reliably even when they're small /
far from the camera — which the pose model alone cannot do. The pipeline
then runs pose on each detected person's crop, so a distant person fills
their crop and is skeletoned just as well as a close one.

The model (~4-7 MB EfficientDet-Lite) auto-downloads once into data/models/
and is fully offline afterwards. No torch.
"""
from __future__ import annotations

import logging
import urllib.request
from pathlib import Path

from typing import NamedTuple

import numpy as np

log = logging.getLogger("aegis.vision.detector")

# MediaPipe-hosted EfficientDet-Lite0 — small + fast, detects COCO "person".
_MODEL_URLS = [
    "https://storage.googleapis.com/mediapipe-models/object_detector/"
    "efficientdet_lite0/int8/1/efficientdet_lite0.tflite",
    "https://storage.googleapis.com/mediapipe-models/object_detector/"
    "efficientdet_lite0/float32/1/efficientdet_lite0.tflite",
]


#: COCO classes worth knowing about beyond "person", and what they mean to a
#: security system. EfficientDet-Lite0 is trained on COCO, which has no "gun"
#: class at all — `knife` and `scissors` are the only weapon-adjacent labels
#: available, so weapon detection here is genuinely partial and is reported as
#: such rather than implied to be complete.
VEHICLE_CLASSES = ("car", "truck", "bus", "motorcycle", "bicycle")
WEAPON_CLASSES = ("knife", "scissors", "baseball bat")
CARRIED_CLASSES = ("backpack", "handbag", "suitcase", "umbrella", "laptop", "cell phone")

SECONDARY_CLASSES = VEHICLE_CLASSES + WEAPON_CLASSES + CARRIED_CLASSES


class Detection(NamedTuple):
    x1: float
    y1: float
    x2: float
    y2: float
    score: float
    label: str


class PersonDetector:
    """Person boxes, plus the vehicles, carried items and weapon-adjacent
    objects COCO can actually see.

    `detect()` returns people only, so every existing caller is unchanged.
    `detect_all()` returns everything, which is what feeds vehicle tracking and
    the weapon incident path.
    """

    name = "efficientdet"

    def __init__(self, model_dir: Path, max_people: int = 8) -> None:
        try:
            import mediapipe as mp
            from mediapipe.tasks.python.core.base_options import BaseOptions
            from mediapipe.tasks.python import vision as mp_vision
        except ImportError as e:  # noqa: BLE001
            raise ImportError("mediapipe not installed") from e

        self._mp = mp
        model_path = self._ensure_model(Path(model_dir))
        if model_path is None:
            raise RuntimeError("could not obtain object-detector model")
        opts = mp_vision.ObjectDetectorOptions(
            base_options=BaseOptions(model_asset_path=str(model_path)),
            running_mode=mp_vision.RunningMode.IMAGE,
            score_threshold=0.30,          # low — we want far/faint people too
            category_allowlist=["person", *SECONDARY_CLASSES],
            # Room for a few non-person objects on top of the people budget.
            max_results=int(max_people) + 6,
        )
        self._det = mp_vision.ObjectDetector.create_from_options(opts)
        self._max_people = int(max_people)
        log.info("PersonDetector ready (EfficientDet-Lite0, CPU; %d classes)",
                 1 + len(SECONDARY_CLASSES))

    def _ensure_model(self, model_dir: Path) -> Path | None:
        model_dir.mkdir(parents=True, exist_ok=True)
        path = model_dir / "efficientdet_lite0.tflite"
        if path.exists() and path.stat().st_size > 500_000:
            return path
        for url in _MODEL_URLS:
            try:
                log.info("downloading object-detector model…")
                urllib.request.urlretrieve(url, str(path))  # noqa: S310
                if path.stat().st_size > 500_000:
                    return path
            except Exception as e:  # noqa: BLE001
                log.warning("model download failed (%s)", e)
        return None

    def detect(
        self, frame_bgr: np.ndarray
    ) -> list[tuple[float, float, float, float, float]]:
        """People only, as plain tuples — the long-standing contract."""
        people = [d for d in self.detect_all(frame_bgr) if d.label == "person"]
        return [(d.x1, d.y1, d.x2, d.y2, d.score) for d in people[:self._max_people]]

    def detect_all(self, frame_bgr: np.ndarray) -> list[Detection]:
        """Everything the detector can see, each with its COCO label."""
        import cv2

        h, w = frame_bgr.shape[:2]
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        mp_image = self._mp.Image(
            image_format=self._mp.ImageFormat.SRGB, data=rgb
        )
        res = self._det.detect(mp_image)
        out: list[Detection] = []
        for d in res.detections or []:
            bb = d.bounding_box
            x1 = max(0.0, float(bb.origin_x))
            y1 = max(0.0, float(bb.origin_y))
            x2 = min(float(w), x1 + float(bb.width))
            y2 = min(float(h), y1 + float(bb.height))
            cat = d.categories[0] if d.categories else None
            score = float(cat.score) if cat else 0.5
            label = (cat.category_name or "") if cat else ""
            if x2 - x1 > 8 and y2 - y1 > 16:
                out.append(Detection(x1, y1, x2, y2, score, label))
        return out
