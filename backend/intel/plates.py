"""Licence-plate region detection + OCR, with honest degradation.

Pipeline
--------
1. **Detect** candidate plate quads. Default is pure OpenCV — blackhat +
   Sobel-x + morphological closing highlights the dense horizontal stroke
   energy of stamped characters; contours are then filtered on aspect ratio,
   area and edge density, and each survivor is perspective-rectified to a
   canonical 320x80 strip. If ``data/models/plate_det.onnx`` exists it is used
   instead (and its output shape is validated, not assumed).
2. **Read** each strip with the first available OCR backend:
   ``rapidocr_onnxruntime`` → macOS Vision (``pyobjc``) → none.

Nothing is invented. With no OCR backend installed, :meth:`PlateReader.read`
returns ``available: False`` and install hints for both options — it never
emits a plate string.

Everything here is synchronous CPU/Objective-C work: call it from an executor.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import numpy as np

log = logging.getLogger("aegis.intel.plates")

RAPIDOCR_HINT = "pip install rapidocr-onnxruntime"
PYOBJC_HINT = "pip install pyobjc-framework-Vision pyobjc-framework-Quartz"

# --- Candidate-region filtering -------------------------------------------
MIN_ASPECT = 2.0          # a plate is always much wider than it is tall
MAX_ASPECT = 6.5
MIN_AREA_PX = 900
MAX_AREA_FRACTION = 0.35  # a "plate" filling a third of the frame is not one
MIN_EDGE_DENSITY = 0.06   # stamped characters produce a lot of edge pixels
RECTIFIED_SIZE = (320, 80)

#: Characters that OCR routinely swaps on plates. Recorded so a human (or an
#: agent) can reason about a near-miss — deliberately NOT auto-corrected,
#: because silently "fixing" a plate invents evidence.
OCR_CONFUSIONS: dict[str, tuple[str, ...]] = {
    "0": ("O", "D", "Q"),
    "O": ("0", "D", "Q"),
    "1": ("I", "L", "7"),
    "I": ("1", "L"),
    "2": ("Z",),
    "Z": ("2",),
    "5": ("S",),
    "S": ("5",),
    "8": ("B",),
    "B": ("8",),
    "6": ("G",),
    "G": ("6",),
}

_PLATE_CHARS = re.compile(r"[^A-Z0-9]")


def normalise_plate(text: str) -> str:
    """Uppercase and strip everything that is not A-Z or 0-9."""
    return _PLATE_CHARS.sub("", (text or "").upper())


def confusion_notes(plate: str) -> list[str]:
    """Human-readable notes about characters this plate could be misreading.

    Purely advisory. The returned plate string is never altered.
    """
    notes: list[str] = []
    for ch in sorted(set(plate)):
        alt = OCR_CONFUSIONS.get(ch)
        if alt:
            notes.append(f"{ch} could be {'/'.join(alt)}")
    return notes


@dataclass
class PlateCandidate:
    quad: list[list[float]]        # 4 (x, y) corners in frame coordinates
    bbox: list[float]              # axis-aligned [x1, y1, x2, y2]
    image: np.ndarray              # rectified strip
    edge_density: float
    aspect: float


# ===========================================================================
# OCR backends
# ===========================================================================


class _OcrBackend:
    name = "none"

    def available(self) -> tuple[bool, str | None, str | None]:
        raise NotImplementedError

    def read(self, image: np.ndarray) -> list[tuple[str, float]]:
        raise NotImplementedError


class RapidOcrBackend(_OcrBackend):
    name = "rapidocr_onnxruntime"

    def __init__(self) -> None:
        self._engine: Any = None
        self._error: str | None = None
        self._tried = False

    def available(self) -> tuple[bool, str | None, str | None]:
        self._ensure()
        if self._engine is not None:
            return True, None, None
        return False, self._error, RAPIDOCR_HINT

    def _ensure(self) -> None:
        if self._tried:
            return
        self._tried = True
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            self._error = f"rapidocr_onnxruntime not installed ({exc})"
            return
        try:
            self._engine = RapidOCR()
        except Exception as exc:  # noqa: BLE001 - surfaced via available()
            self._error = f"{type(exc).__name__}: {exc}"
            log.warning("RapidOCR init failed: %s", self._error)

    def read(self, image: np.ndarray) -> list[tuple[str, float]]:
        self._ensure()
        if self._engine is None:
            return []
        try:
            result, _elapsed = self._engine(image)
        except Exception as exc:  # noqa: BLE001 - logged, empty result
            log.warning("RapidOCR failed on a plate strip: %s", exc)
            return []
        out: list[tuple[str, float]] = []
        for row in result or []:
            # RapidOCR rows are [box, text, score].
            if len(row) >= 3:
                out.append((str(row[1]), float(row[2])))
        return out


class MacVisionOcrBackend(_OcrBackend):
    """Apple's Vision framework via pyobjc — free, on-device, and very good.

    Uses ``VNRecognizeTextRequest`` at the accurate recognition level with
    language correction OFF (a plate is not a word; correction turns ``BD51``
    into ``BD5I`` and similar).
    """

    name = "macos_vision"

    def __init__(self) -> None:
        self._mods: dict[str, Any] | None = None
        self._error: str | None = None
        self._tried = False

    def available(self) -> tuple[bool, str | None, str | None]:
        self._ensure()
        if self._mods is not None:
            return True, None, None
        return False, self._error, PYOBJC_HINT

    def _ensure(self) -> None:
        if self._tried:
            return
        self._tried = True
        import platform

        if platform.system() != "Darwin":
            self._error = "macOS Vision is only available on macOS"
            return
        try:
            import Quartz
            import Vision
            from Foundation import NSData
        except ImportError as exc:
            self._error = f"pyobjc Vision/Quartz not installed ({exc})"
            return
        self._mods = {"Quartz": Quartz, "Vision": Vision, "NSData": NSData}

    def _cgimage(self, image: np.ndarray):
        import cv2

        assert self._mods is not None
        Quartz = self._mods["Quartz"]
        NSData = self._mods["NSData"]
        ok, buf = cv2.imencode(".png", image)
        if not ok:
            raise RuntimeError("cv2.imencode failed for the plate strip")
        data = NSData.dataWithBytes_length_(buf.tobytes(), int(buf.size))
        src = Quartz.CGImageSourceCreateWithData(data, None)
        if src is None:
            raise RuntimeError("CGImageSourceCreateWithData returned nil")
        cg = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
        if cg is None:
            raise RuntimeError("CGImageSourceCreateImageAtIndex returned nil")
        return cg

    def read(self, image: np.ndarray) -> list[tuple[str, float]]:
        self._ensure()
        if self._mods is None:
            return []
        Vision = self._mods["Vision"]
        try:
            cg = self._cgimage(image)
            handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
                cg, None
            )
            request = Vision.VNRecognizeTextRequest.alloc().init()
            # Level 0 == VNRequestTextRecognitionLevelAccurate.
            request.setRecognitionLevel_(
                getattr(Vision, "VNRequestTextRecognitionLevelAccurate", 0)
            )
            request.setUsesLanguageCorrection_(False)
            try:
                request.setRecognitionLanguages_(["en-US"])
            except Exception as exc:  # noqa: BLE001 - optional refinement only
                log.debug("could not set Vision recognition languages: %s", exc)
            ok, err = handler.performRequests_error_([request], None)
            if not ok:
                log.warning("Vision performRequests failed: %s", err)
                return []
            out: list[tuple[str, float]] = []
            for obs in request.results() or []:
                candidates = obs.topCandidates_(1)
                if not candidates:
                    continue
                cand = candidates[0]
                out.append((str(cand.string()), float(cand.confidence())))
            return out
        except Exception as exc:  # noqa: BLE001 - logged, empty result
            log.warning("macOS Vision OCR failed: %s", exc)
            return []


# ===========================================================================
# Plate reader
# ===========================================================================


class PlateReader:
    """Detect plate regions and OCR them, or say honestly that it cannot."""

    def __init__(
        self,
        *,
        confidence_floor: float = 0.45,
        model_path: Path | str | None = None,
        max_candidates: int = 6,
        min_plate_chars: int = 4,
    ) -> None:
        self.confidence_floor = float(confidence_floor)
        self.max_candidates = int(max_candidates)
        self.min_plate_chars = int(min_plate_chars)
        self._model_path = Path(model_path) if model_path else None
        self._backends: list[_OcrBackend] = [RapidOcrBackend(), MacVisionOcrBackend()]
        self._onnx: Any = None
        self._onnx_error: str | None = None
        self._onnx_tried = False

    # -- capability -----------------------------------------------------

    def backend_status(self) -> list[dict]:
        out = []
        for b in self._backends:
            ok, reason, hint = b.available()
            out.append(
                {"name": b.name, "available": ok, "reason": reason, "hint": hint}
            )
        return out

    def active_backend(self) -> _OcrBackend | None:
        for b in self._backends:
            ok, _r, _h = b.available()
            if ok:
                return b
        return None

    def capability(self) -> dict:
        backends = self.backend_status()
        active = next((b for b in backends if b["available"]), None)
        if active:
            return {
                "available": True, "reason": None, "hint": None,
                "backend": active["name"], "backends": backends,
            }
        return {
            "available": False,
            "reason": "no OCR backend available: "
                      + "; ".join(f"{b['name']}: {b['reason']}" for b in backends),
            "hint": f"{RAPIDOCR_HINT}  — or —  {PYOBJC_HINT}",
            "backend": None,
            "backends": backends,
        }

    # -- main entry point -----------------------------------------------

    def read(self, frame: np.ndarray) -> dict:
        """``{available, plates: [{text, confidence, bbox, quad}], ...}``.

        Synchronous and CPU-bound — run it in an executor.
        """
        cap = self.capability()
        base = {
            "available": cap["available"],
            "plates": [],
            "backend": cap["backend"],
            "backends": cap["backends"],
            "reason": cap["reason"],
            "hint": cap["hint"],
            "confidence_floor": self.confidence_floor,
        }
        if frame is None or getattr(frame, "size", 0) == 0:
            base["reason"] = "empty frame"
            return base

        candidates = self.detect_candidates(frame)
        base["candidates"] = len(candidates)
        base["detector"] = "onnx" if self._onnx is not None else "opencv"
        if not cap["available"]:
            # Detection still works and is worth reporting — it tells the user
            # a plate-shaped region WAS seen, just not read.
            base["candidate_regions"] = [
                {"bbox": c.bbox, "quad": c.quad, "edge_density": round(c.edge_density, 3)}
                for c in candidates
            ]
            return base

        backend = self.active_backend()
        assert backend is not None
        plates: list[dict] = []
        rejected: list[dict] = []
        for cand in candidates:
            for raw_text, conf in backend.read(cand.image):
                text = normalise_plate(raw_text)
                if len(text) < self.min_plate_chars:
                    continue
                entry = {
                    "text": text,
                    "raw_text": raw_text,
                    "confidence": round(float(conf), 3),
                    "bbox": [round(v, 1) for v in cand.bbox],
                    "quad": [[round(x, 1), round(y, 1)] for x, y in cand.quad],
                    "aspect": round(cand.aspect, 2),
                    "edge_density": round(cand.edge_density, 3),
                    "confusions": confusion_notes(text),
                    "backend": backend.name,
                }
                if float(conf) < self.confidence_floor:
                    entry["rejected_reason"] = (
                        f"confidence {conf:.2f} below floor {self.confidence_floor:.2f}"
                    )
                    rejected.append(entry)
                    continue
                plates.append(entry)
        plates.sort(key=lambda p: -p["confidence"])
        base["plates"] = plates
        base["below_floor"] = rejected
        return base

    # -- detection ------------------------------------------------------

    def detect_candidates(self, frame: np.ndarray) -> list[PlateCandidate]:
        onnx_boxes = self._onnx_detect(frame)
        if onnx_boxes is not None:
            return self._rectify_boxes(frame, onnx_boxes)
        return self._opencv_detect(frame)

    def _opencv_detect(self, frame: np.ndarray) -> list[PlateCandidate]:
        import cv2

        h, w = frame.shape[:2]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.bilateralFilter(gray, 7, 45, 45)

        # Blackhat pulls out dark characters on a light plate; the wide, short
        # kernel matches the shape of a row of glyphs.
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (17, 5))
        blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, kernel)

        grad = cv2.Sobel(blackhat, cv2.CV_32F, 1, 0, ksize=3)
        grad = np.absolute(grad)
        gmin, gmax = float(grad.min()), float(grad.max())
        if gmax - gmin < 1e-6:
            return []
        grad = ((grad - gmin) / (gmax - gmin) * 255).astype(np.uint8)

        grad = cv2.GaussianBlur(grad, (5, 5), 0)
        grad = cv2.morphologyEx(grad, cv2.MORPH_CLOSE, kernel)
        _t, thresh = cv2.threshold(grad, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        thresh = cv2.morphologyEx(
            thresh, cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_RECT, (21, 7)),
        )
        thresh = cv2.erode(thresh, None, iterations=1)
        thresh = cv2.dilate(thresh, None, iterations=2)

        contours, _ = cv2.findContours(
            thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        edges = cv2.Canny(gray, 80, 200)
        frame_area = float(h * w)

        scored: list[tuple[float, PlateCandidate]] = []
        for cnt in contours:
            rect = cv2.minAreaRect(cnt)
            (_cx, _cy), (rw, rh), _angle = rect
            if rw < 1 or rh < 1:
                continue
            long_side, short_side = max(rw, rh), min(rw, rh)
            aspect = long_side / short_side
            area = long_side * short_side
            if not (MIN_ASPECT <= aspect <= MAX_ASPECT):
                continue
            if area < MIN_AREA_PX or area > frame_area * MAX_AREA_FRACTION:
                continue
            box = cv2.boxPoints(rect)
            xs, ys = box[:, 0], box[:, 1]
            x1, y1 = float(max(0, xs.min())), float(max(0, ys.min()))
            x2, y2 = float(min(w, xs.max())), float(min(h, ys.max()))
            if x2 - x1 < 8 or y2 - y1 < 5:
                continue
            sub = edges[int(y1):int(y2), int(x1):int(x2)]
            density = float(sub.mean() / 255.0) if sub.size else 0.0
            if density < MIN_EDGE_DENSITY:
                continue
            rect_img = self._rectify(frame, box)
            if rect_img is None:
                continue
            scored.append(
                (
                    density * area,
                    PlateCandidate(
                        quad=[[float(p[0]), float(p[1])] for p in self.order_quad(box)],
                        bbox=[x1, y1, x2, y2],
                        image=rect_img,
                        edge_density=density,
                        aspect=aspect,
                    ),
                )
            )
        scored.sort(key=lambda t: -t[0])
        return [c for _s, c in scored[: self.max_candidates]]

    def _rectify_boxes(
        self, frame: np.ndarray, boxes: Sequence[Sequence[float]]
    ) -> list[PlateCandidate]:
        import cv2

        out: list[PlateCandidate] = []
        h, w = frame.shape[:2]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 80, 200)
        for b in boxes[: self.max_candidates]:
            x1, y1, x2, y2 = (float(v) for v in b[:4])
            x1, y1 = max(0.0, x1), max(0.0, y1)
            x2, y2 = min(float(w), x2), min(float(h), y2)
            if x2 - x1 < 8 or y2 - y1 < 5:
                continue
            quad = np.array(
                [[x1, y1], [x2, y1], [x2, y2], [x1, y2]], dtype=np.float32
            )
            img = self._rectify(frame, quad)
            if img is None:
                continue
            sub = edges[int(y1):int(y2), int(x1):int(x2)]
            out.append(
                PlateCandidate(
                    quad=[[float(p[0]), float(p[1])] for p in quad],
                    bbox=[x1, y1, x2, y2],
                    image=img,
                    edge_density=float(sub.mean() / 255.0) if sub.size else 0.0,
                    aspect=(x2 - x1) / max(1.0, (y2 - y1)),
                )
            )
        return out

    @staticmethod
    def order_quad(box: np.ndarray | Sequence[Sequence[float]]) -> np.ndarray:
        """Corners as top-left, top-right, bottom-right, bottom-left.

        ``cv2.boxPoints`` returns a cyclic order that varies with the rect's
        rotation; downstream consumers (and the warp) need a predictable one.
        """
        pts = np.asarray(box, dtype=np.float32).reshape(4, 2)
        s = pts.sum(axis=1)
        diff = np.diff(pts, axis=1).reshape(-1)
        return np.array(
            [
                pts[int(np.argmin(s))],
                pts[int(np.argmin(diff))],
                pts[int(np.argmax(s))],
                pts[int(np.argmax(diff))],
            ],
            dtype=np.float32,
        )

    @staticmethod
    def _rectify(frame: np.ndarray, box: np.ndarray) -> np.ndarray | None:
        """Perspective-warp a (possibly rotated) quad to a canonical strip."""
        import cv2

        ordered = PlateReader.order_quad(box)
        tw, th = RECTIFIED_SIZE
        dst = np.array(
            [[0, 0], [tw - 1, 0], [tw - 1, th - 1], [0, th - 1]], dtype=np.float32
        )
        try:
            m = cv2.getPerspectiveTransform(ordered, dst)
            return cv2.warpPerspective(frame, m, (tw, th))
        except cv2.error as exc:
            log.debug("plate rectification failed: %s", exc)
            return None

    # -- optional ONNX detector -----------------------------------------

    def _model_file(self) -> Path:
        if self._model_path is not None:
            return self._model_path
        from ..config import get_settings

        return get_settings().abs_path("data/models") / "plate_det.onnx"

    def _onnx_detect(self, frame: np.ndarray) -> list[list[float]] | None:
        """Run ``data/models/plate_det.onnx`` if present.

        Returns None (falling back to OpenCV) whenever the model is missing or
        its output does not match the expected ``[N, >=5]`` box layout — an
        unexpected tensor shape is reported, never reinterpreted into
        plausible-looking boxes.
        """
        sess = self._get_onnx()
        if sess is None:
            return None
        import cv2

        try:
            inp = sess.get_inputs()[0]
            shape = inp.shape
            size = 640
            if len(shape) == 4 and isinstance(shape[2], int) and shape[2] > 0:
                size = int(shape[2])
            h, w = frame.shape[:2]
            resized = cv2.resize(frame, (size, size))
            blob = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
            blob = np.transpose(blob, (2, 0, 1))[None, ...]
            outputs = sess.run(None, {inp.name: blob})
            arr = np.asarray(outputs[0])
            arr = arr.reshape(-1, arr.shape[-1]) if arr.ndim >= 2 else arr
            if arr.ndim != 2 or arr.shape[1] < 5:
                log.warning(
                    "plate_det.onnx produced an unexpected output shape %s — "
                    "falling back to the OpenCV detector",
                    np.asarray(outputs[0]).shape,
                )
                return None
            boxes: list[list[float]] = []
            sx, sy = w / float(size), h / float(size)
            for row in arr:
                score = float(row[4])
                if score < 0.35:
                    continue
                cx, cy, bw, bh = (float(v) for v in row[:4])
                boxes.append(
                    [
                        (cx - bw / 2) * sx, (cy - bh / 2) * sy,
                        (cx + bw / 2) * sx, (cy + bh / 2) * sy,
                    ]
                )
            return boxes
        except Exception as exc:  # noqa: BLE001 - logged, fall back
            log.warning("plate_det.onnx inference failed (%s) — using OpenCV", exc)
            return None

    def _get_onnx(self):
        if self._onnx_tried:
            return self._onnx
        self._onnx_tried = True
        path = self._model_file()
        if not path.exists():
            self._onnx_error = f"no ONNX plate detector at {path}"
            return None
        try:
            import onnxruntime as ort

            self._onnx = ort.InferenceSession(
                str(path), providers=["CPUExecutionProvider"]
            )
            log.info("plate detector loaded from %s", path)
        except Exception as exc:  # noqa: BLE001 - surfaced via _onnx_error
            self._onnx_error = f"{type(exc).__name__}: {exc}"
            log.warning("could not load %s: %s", path, self._onnx_error)
            self._onnx = None
        return self._onnx


_shared: PlateReader | None = None


def get_plate_reader() -> PlateReader:
    """Process-wide reader (OCR backends are expensive to construct)."""
    global _shared
    if _shared is None:
        _shared = PlateReader()
    return _shared


def capability() -> dict:
    return get_plate_reader().capability()
