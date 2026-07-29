"""Vehicle registration, colour, body type and plate linkage.

:class:`VehicleTracker` turns a vehicle detection (a bbox in a frame) into a
durable record: dominant paint colour via the same Lab k-means used for
clothing, a low-confidence body-type guess from the bbox aspect ratio, and a
plate read from :class:`~backend.intel.plates.PlateReader` when an OCR backend
is installed.

Deduplication is deliberately conservative:

* A confident plate is the identity — same plate, same vehicle.
* With no plate we fall back to *same camera + same colour + a recent
  sighting*, and the resulting record is flagged ``identified_by:
  "appearance"`` so nobody mistakes it for a plate match.

The colour/body analysis is pure CPU (executor-safe); the register/list
methods are async because they hit sqlite.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Sequence

import numpy as np

from .colors import describe_lab

log = logging.getLogger("aegis.intel.vehicles")

#: Vehicle classes an EfficientDet/COCO detector can name.
VEHICLE_CLASSES = ("car", "truck", "bus", "motorcycle", "bicycle", "train")

#: Aspect-ratio (width/height) bands for a crude body-type guess. These are
#: viewpoint-dependent — a car photographed head-on looks like a "boxy" one —
#: so every result is labelled low confidence and carries this caveat.
BODY_TYPE_BANDS: tuple[tuple[float, float, str], ...] = (
    (0.0, 1.15, "narrow/front-or-rear view"),
    (1.15, 1.75, "tall body (SUV, van or truck)"),
    (1.75, 2.60, "saloon/hatchback profile"),
    (2.60, 99.0, "long body (van, bus or truck)"),
)
BODY_TYPE_CONFIDENCE = 0.25
BODY_TYPE_CAVEAT = (
    "body type is inferred from the bounding-box aspect ratio alone and is "
    "strongly affected by viewing angle — treat it as a hint, not a fact"
)

#: A no-plate sighting merges into an existing vehicle only within this window.
APPEARANCE_MERGE_WINDOW_S = 900.0


@dataclass
class VehicleAnalysis:
    color: dict | None
    body_type: str | None
    body_type_confidence: float
    aspect: float
    warnings: list[str]

    def to_dict(self) -> dict:
        return {
            "color": self.color,
            "body_type": self.body_type,
            "body_type_confidence": self.body_type_confidence,
            "body_type_caveat": BODY_TYPE_CAVEAT,
            "aspect": round(self.aspect, 3),
            "warnings": self.warnings,
        }


class VehicleTracker:
    """Registers vehicle sightings and keeps the ``vehicles`` table tidy."""

    def __init__(
        self,
        store,
        *,
        plate_reader: Any | None = None,
        max_kmeans_pixels: int = 2000,
    ) -> None:
        self.store = store
        self._plates = plate_reader
        self._max_px = int(max_kmeans_pixels)

    # -- plate reader ---------------------------------------------------

    @property
    def plates(self):
        if self._plates is None:
            from .plates import get_plate_reader

            self._plates = get_plate_reader()
        return self._plates

    # -- pure analysis (executor-safe) ----------------------------------

    def analyse(self, frame: np.ndarray, bbox: Sequence[float]) -> VehicleAnalysis:
        """Dominant paint colour + body-type hint. Synchronous CPU work."""
        warnings: list[str] = []
        aspect = 0.0
        color: dict | None = None
        if frame is None or getattr(frame, "size", 0) == 0:
            return VehicleAnalysis(None, None, 0.0, 0.0, ["empty frame"])
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = (float(v) for v in bbox)
        ix1, iy1 = max(0, int(x1)), max(0, int(y1))
        ix2, iy2 = min(w, int(x2)), min(h, int(y2))
        if ix2 - ix1 < 16 or iy2 - iy1 < 12:
            return VehicleAnalysis(
                None, None, 0.0, 0.0, [f"box too small ({ix2 - ix1}x{iy2 - iy1} px)"]
            )
        aspect = (ix2 - ix1) / float(max(1, iy2 - iy1))
        color = self._dominant_color(frame[iy1:iy2, ix1:ix2], warnings)
        body = None
        for lo, hi, name in BODY_TYPE_BANDS:
            if lo <= aspect < hi:
                body = name
                break
        return VehicleAnalysis(
            color=color, body_type=body,
            body_type_confidence=BODY_TYPE_CONFIDENCE if body else 0.0,
            aspect=aspect, warnings=warnings,
        )

    def _dominant_color(self, crop: np.ndarray, warnings: list[str]) -> dict | None:
        """Largest Lab k-means cluster over the vehicle's central body panel.

        The middle band is sampled rather than the whole box: the top of a car
        is glass and sky reflection, the bottom is shadow and tyre.
        """
        import cv2

        h, w = crop.shape[:2]
        band = crop[int(h * 0.30):int(h * 0.72), int(w * 0.15):int(w * 0.85)]
        if band.size == 0 or band.shape[0] < 3:
            warnings.append("body band empty")
            return None
        lab = cv2.cvtColor(band, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
        if lab.shape[0] > self._max_px:
            stride = int(np.ceil(lab.shape[0] / self._max_px))
            lab = lab[::stride]
        if lab.shape[0] < 12:
            warnings.append(f"only {lab.shape[0]} sample pixels")
            return None
        try:
            from sklearn.cluster import KMeans
        except ImportError as exc:  # pragma: no cover - hard dep
            warnings.append(f"scikit-learn unavailable ({exc})")
            return None
        # Never ask for more clusters than there are distinct colours — flat
        # paint otherwise triggers a sklearn ConvergenceWarning every frame.
        distinct = int(np.unique(lab, axis=0).shape[0])
        k = max(1, min(3, distinct)) if lab.shape[0] >= 30 else 1
        km = KMeans(n_clusters=k, n_init=4, random_state=0)
        labels = km.fit_predict(lab)
        counts = np.bincount(labels, minlength=k)
        win = int(np.argmax(counts))
        out = describe_lab(km.cluster_centers_[win])
        out.update(
            {
                "share": round(float(counts[win]) / float(labels.size), 3),
                "pixels": int(counts[win]),
                "sampled_pixels": int(labels.size),
                "clusters": k,
            }
        )
        return out

    def read_plate(self, frame: np.ndarray, bbox: Sequence[float] | None = None) -> dict:
        """OCR any plate inside the vehicle box. Synchronous — use an executor."""
        if bbox is None:
            return self.plates.read(frame)
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = (float(v) for v in bbox)
        crop = frame[max(0, int(y1)):min(h, int(y2)), max(0, int(x1)):min(w, int(x2))]
        if crop.size == 0:
            return {"available": False, "plates": [], "reason": "empty vehicle crop"}
        result = self.plates.read(crop)
        # Translate plate coordinates back into frame space.
        for p in result.get("plates", []) + result.get("below_floor", []):
            p["bbox"] = [
                p["bbox"][0] + x1, p["bbox"][1] + y1,
                p["bbox"][2] + x1, p["bbox"][3] + y1,
            ]
            p["quad"] = [[qx + x1, qy + y1] for qx, qy in p["quad"]]
        return result

    # -- registration (async) -------------------------------------------

    async def register_sighting(
        self,
        *,
        camera_id: str | None = None,
        analysis: VehicleAnalysis | dict | None = None,
        plate: dict | None = None,
        clip_id: str | None = None,
        capture_path: str | None = None,
        ts: float | None = None,
        meta: dict | None = None,
    ) -> dict:
        """Record one vehicle sighting, deduping into an existing vehicle.

        ``plate`` is a single entry from :meth:`PlateReader.read`'s ``plates``
        list (already above the confidence floor), or ``None``.
        """
        when = float(ts if ts is not None else time.time())
        a = analysis.to_dict() if isinstance(analysis, VehicleAnalysis) else (analysis or {})
        color_name = (a.get("color") or {}).get("name")
        body = a.get("body_type")
        plate_text = (plate or {}).get("text")
        plate_conf = (plate or {}).get("confidence")

        identified_by = "new"
        vehicle_id: str | None = None
        if plate_text:
            existing = await self.store.find_vehicle_by_plate(plate_text)
            if existing:
                vehicle_id = existing["id"]
                identified_by = "plate"
        if vehicle_id is None and not plate_text:
            vehicle_id = await self._match_by_appearance(camera_id, color_name, when)
            if vehicle_id:
                identified_by = "appearance"

        vehicle_id = await self.store.upsert_vehicle(
            vehicle_id=vehicle_id,
            plate=plate_text,
            plate_confidence=plate_conf,
            color=color_name,
            body_type=body,
            ts=when,
        )
        sighting_id = await self.store.add_vehicle_sighting(
            vehicle_id=vehicle_id,
            camera_id=camera_id,
            clip_id=clip_id,
            capture_path=capture_path,
            plate_text=plate_text,
            plate_confidence=plate_conf,
            meta={
                **(meta or {}),
                "analysis": a,
                "identified_by": identified_by,
                "body_type_confidence": a.get("body_type_confidence", 0.0),
            },
            ts=when,
        )
        return {
            "vehicle_id": vehicle_id,
            "sighting_id": sighting_id,
            "identified_by": identified_by,
            "plate": plate_text,
            "plate_confidence": plate_conf,
            "color": color_name,
            "body_type": body,
            "body_type_confidence": a.get("body_type_confidence", 0.0),
            "body_type_caveat": BODY_TYPE_CAVEAT,
            "ts": when,
        }

    async def _match_by_appearance(
        self, camera_id: str | None, color_name: str | None, when: float
    ) -> str | None:
        """Same camera + same colour + seen very recently → probably the same car.

        Returns None whenever the evidence is thin; a new record is cheaper
        than a wrong merge.
        """
        if not camera_id or not color_name:
            return None
        for v in await self.store.list_vehicles(limit=50):
            if v.get("color") != color_name:
                continue
            if abs(when - float(v.get("last_seen") or 0.0)) > APPEARANCE_MERGE_WINDOW_S:
                continue
            last = await self.store.last_vehicle_sighting(v["id"])
            if last and last.get("camera_id") == camera_id:
                return v["id"]
        return None

    # -- accessors ------------------------------------------------------

    async def list_vehicles(self, limit: int = 100) -> list[dict]:
        vehicles = await self.store.list_vehicles(limit=limit)
        for v in vehicles:
            sightings = await self.store.vehicle_sightings(v["id"], limit=200)
            v["sighting_count"] = len(sightings)
            v["cameras"] = sorted({s["camera_id"] for s in sightings if s["camera_id"]})
            v["identified_by"] = (
                "plate" if v.get("plate") else "appearance/unidentified"
            )
        return vehicles

    async def get_vehicle(self, vehicle_id: str) -> dict | None:
        v = await self.store.get_vehicle(vehicle_id)
        if v is None:
            return None
        sightings = await self.store.vehicle_sightings(vehicle_id, limit=200)
        v["sightings"] = sightings
        v["sighting_count"] = len(sightings)
        v["cameras"] = sorted({s["camera_id"] for s in sightings if s["camera_id"]})
        v["identified_by"] = "plate" if v.get("plate") else "appearance/unidentified"
        v["body_type_caveat"] = BODY_TYPE_CAVEAT
        return v

    async def flag_vehicle(self, vehicle_id: str, flagged: bool = True) -> bool:
        if await self.store.get_vehicle(vehicle_id) is None:
            return False
        await self.store.upsert_vehicle(vehicle_id=vehicle_id, flagged=flagged)
        return True

    def capability(self) -> dict:
        """Vehicle records always work; plate reading may not."""
        plate_cap = self.plates.capability()
        return {
            "available": True,
            "reason": None,
            "hint": None,
            "plate_ocr": plate_cap,
            "detector_classes": list(VEHICLE_CLASSES),
            "note": (
                "vehicle detection itself comes from the vision backend's "
                "object detector; this module records and correlates"
            ),
        }


def capability() -> dict:
    try:
        import cv2  # noqa: F401
        import sklearn  # noqa: F401
    except ImportError as exc:
        return {
            "available": False,
            "reason": f"missing dependency: {exc}",
            "hint": "pip install opencv-python-headless scikit-learn",
        }
    return {"available": True, "reason": None, "hint": None}
