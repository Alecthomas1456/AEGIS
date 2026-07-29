"""Lightweight face embedding via InsightFace + ONNX Runtime (CPU).

No torch, no TensorFlow, no checkpoints to ship — InsightFace downloads the
~16 MB buffalo_sc model to ~/.insightface/models/ on first prepare(). Pure
arm64 wheels on Apple Silicon Python 3.11. L2-normalized 512-D ArcFace
embeddings, same shape we already store in SQLite (BLOB).

Drop-in replacement for the heavier DeepFace FaceMatcher: same .embed(bgr)
contract returning (embedding | None, confidence).
"""
from __future__ import annotations

import logging
import os

import numpy as np

log = logging.getLogger("aegis.face.lite")


class LiteFaceMatcher:
    name = "insightface"

    def __init__(self, model: str = "buffalo_l", det_size: int = 480) -> None:
        try:
            from insightface.app import FaceAnalysis
        except ImportError as e:  # noqa: BLE001
            raise ImportError("insightface not installed") from e

        os.environ.setdefault("INSIGHTFACE_LOG_LEVEL", "WARN")
        # buffalo_l = SCRFD-10G detector + w600k_r50 (ResNet-50) recognition —
        # far more discriminative than the MobileFaceNet in buffalo_sc, so it
        # separates similar people much better. ~330 MB, downloaded once.
        # Falls back to the compact model if the big one can't be obtained.
        self.model_name = model
        try:
            self._app = FaceAnalysis(
                name=model,
                providers=["CPUExecutionProvider"],
                allowed_modules=["detection", "recognition"],
            )
        except Exception as e:  # noqa: BLE001
            log.warning("face model %s unavailable (%s) — using buffalo_sc", model, e)
            self.model_name = "buffalo_sc"
            self._app = FaceAnalysis(
                name="buffalo_sc",
                providers=["CPUExecutionProvider"],
                allowed_modules=["detection", "recognition"],
            )
        self._app.prepare(ctx_id=-1, det_size=(det_size, det_size))
        log.info("LiteFaceMatcher ready (%s, 512-D ArcFace, CPU)", self.model_name)

    def detect_all(
        self, frame_bgr: np.ndarray
    ) -> list[tuple[tuple[float, float, float, float], np.ndarray, float]]:
        """Detect every face in the full frame at its natural scale and return
        (bbox, embedding, quality) for each. Far more reliable than running
        detection on a tight per-track crop — SCRFD-10G sees the real image."""
        if frame_bgr is None or frame_bgr.size == 0:
            return []
        try:
            faces = self._app.get(frame_bgr)
        except Exception as e:  # noqa: BLE001
            log.debug("insightface detect_all failed: %s", e)
            return []
        out = []
        for f in faces:
            emb = np.asarray(f.normed_embedding, dtype=np.float32)
            x1, y1, x2, y2 = (float(v) for v in f.bbox)
            q = self._quality(frame_bgr, f)
            out.append(((x1, y1, x2, y2), emb, q))
        return out

    def embed(self, face_bgr: np.ndarray) -> tuple[np.ndarray | None, float]:
        """Detect + embed the largest face in ``face_bgr``.

        Returns (512-D L2-normed vector, QUALITY) or (None, 0.0). Quality
        (0-1) blends detector score, face pixel size and sharpness — a tiny
        / blurry far-away face scores low so it is never trusted to teach
        recognition, only to track + capture evidence.
        """
        if face_bgr is None or face_bgr.size == 0:
            return None, 0.0
        try:
            faces = self._app.get(face_bgr)
        except Exception as e:  # noqa: BLE001
            log.debug("insightface embed failed: %s", e)
            return None, 0.0
        if not faces:
            return None, 0.0
        faces.sort(
            key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]),
            reverse=True,
        )
        f = faces[0]
        emb = np.asarray(f.normed_embedding, dtype=np.float32)
        quality = self._quality(face_bgr, f)
        return emb, quality

    @staticmethod
    def _quality(img: np.ndarray, face) -> float:
        """Heuristic 0-1 face quality: detector confidence x size x sharpness."""
        import cv2

        det = float(getattr(face, "det_score", 0.6))
        x1, y1, x2, y2 = (float(v) for v in face.bbox)
        face_w = max(1.0, x2 - x1)
        # A face needs ~110 px of width to be a confident reference.
        size_q = min(1.0, face_w / 110.0)
        sharp_q = 0.5
        try:
            ix1, iy1 = max(0, int(x1)), max(0, int(y1))
            ix2, iy2 = int(x2), int(y2)
            region = img[iy1:iy2, ix1:ix2]
            if region.size:
                gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
                lap = cv2.Laplacian(gray, cv2.CV_64F).var()
                sharp_q = min(1.0, lap / 130.0)
        except Exception:  # noqa: BLE001
            pass
        q = det * (0.45 + 0.30 * size_q + 0.25 * sharp_q)
        return float(max(0.0, min(1.0, q)))


_cached_matcher: object | None = None
_matcher_built = False


def get_face_matcher() -> object | None:
    """Cached singleton — heavy to construct (loads ONNX), reuse it."""
    global _cached_matcher, _matcher_built
    if not _matcher_built:
        _matcher_built = True
        _cached_matcher = build_face_matcher()
    return _cached_matcher


def build_face_matcher() -> object | None:
    """Build the face matcher, or None if no face library is installed.

    Soft import so the security system keeps running without recognition
    rather than refusing to start — but this is loud, because without it
    every single person stays permanently unidentified, which is a very
    different product.

    The old DeepFace fallback is gone: it produced 128-D embeddings where
    InsightFace produces 512-D, and the cosine comparison silently returns 0.0
    on a dimension mismatch. Falling back to it therefore never matched anyone
    while looking like it worked.
    """
    try:
        return LiteFaceMatcher()
    except Exception as e:  # noqa: BLE001 - any import/model failure is non-fatal
        log.error(
            "no face matcher available (%s) — AEGIS will run, but nobody will "
            "be recognised. Fix with: pip install insightface onnxruntime", e,
        )
    return None
