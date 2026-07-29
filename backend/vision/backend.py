"""Vision backend Protocol + factory.

Real backend lazy-imports torch/mediapipe/etc., so the mock path never pulls
heavy deps. Selection is driven by AEGIS_MODE.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from ..config import get_settings
from ..schemas import BBox, Clothing, Keypoint, PersonObject

log = logging.getLogger("aegis.vision")


@dataclass
class RawDetection:
    """Output of segmentation + tracking, pre-identity."""

    track_id: int
    bbox: BBox
    mask_rle: str | None = None
    keypoints: list[Keypoint] | None = None
    depth_median: float = 5.0
    clothing: Clothing | None = None
    face_embedding: np.ndarray | None = None
    face_confidence: float = 0.0
    face_crop: np.ndarray | None = None


class VisionBackend(Protocol):
    name: str

    async def process(self, frame_bgr: np.ndarray, camera_id: str) -> list[RawDetection]:
        ...

    async def warmup(self) -> None:
        ...


def _try_lite() -> VisionBackend | None:
    try:
        from .lite_backend import LiteVisionBackend

        b = LiteVisionBackend()
        log.info("Vision backend: LiteVisionBackend (MediaPipe, no torch)")
        return b
    except Exception as e:  # noqa: BLE001
        log.warning("Lite backend unavailable (%s)", e)
        return None


def build_vision_backend() -> VisionBackend:
    """Pick a vision backend.

    VISION_BACKEND overrides everything; otherwise 'auto' means: in live mode
    use the lite stack (MediaPipe detection + InsightFace recognition), and in
    mock mode the synthetic backend.

    The old torch/SAM2/Depth-Anything "real" backend has been removed. It was
    dead code — torch was never installed, every model checkpoint it wanted was
    absent, and the factory silently fell through to lite on every boot.
    """
    s = get_settings()
    choice = s.vision_backend

    if choice == "mock":
        from .mock_backend import MockVisionBackend

        log.info("Vision backend: MockVisionBackend (forced)")
        return MockVisionBackend()

    # "real" is kept as an accepted value so existing .env files and shell
    # aliases do not break; it now resolves to the same lite stack.
    if choice in ("real", "lite") or (choice == "auto" and s.aegis_mode == "live"):
        b = _try_lite()
        if b is not None:
            return b
        log.error("the lite vision backend failed to load — falling back to "
                  "synthetic detections. Face recognition will NOT work.")

    from .mock_backend import MockVisionBackend

    log.info("Vision backend: MockVisionBackend")
    return MockVisionBackend()
