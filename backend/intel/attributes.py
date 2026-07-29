"""Per-track visual attributes: clothing colour, face covering, height, accessories.

Everything in this module is **pure, synchronous CPU work with no I/O on the
event loop**. Call it from ``loop.run_in_executor(None, extractor.clothing, frame, bbox)``.
The only exception is the lazily-built MediaPipe accessory detector, which
loads a model file from disk once on first use — build it during startup (or
accept a single slow first call) rather than inside a hot loop.

Honesty rules (spec §1): every function returns an explicit ``available`` flag
plus the sample counts behind its numbers. Nothing here guesses. A missing
model produces ``available: False`` and an install/setup hint, never a made-up
value.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .colors import describe_lab, skin_mask

log = logging.getLogger("aegis.intel.attributes")

# --- Body-band geometry (fractions of the person bbox) ----------------------
# Torso: below the shoulders, above the waist, inset horizontally so the strip
# is garment rather than the silhouette edge / background either side.
TORSO_BAND = (0.22, 0.50, 0.27, 0.73)   # (y0, y1, x0, x1) as bbox fractions
# Legs: below the hip, above the ankles.
LEG_BAND = (0.58, 0.88, 0.30, 0.70)

# --- Face-covering geometry (fractions of the InsightFace bbox) ------------
FOREHEAD_BAND = (0.02, 0.22)   # (y0, y1) fractions of face bbox height
EYE_BAND_PAD = 0.14            # vertical pad around the eye landmarks, as a
                               # fraction of face height
LOWER_FACE_TOP = 0.55          # mouth/chin region starts here when landmarks
                               # are unusable

# COCO classes an EfficientDet-Lite model can actually name. Anything outside
# this set (notably "hat") is reported as unsupported rather than guessed.
ACCESSORY_CLASSES = ("backpack", "handbag", "suitcase", "umbrella", "tie")
ACCESSORY_UNSUPPORTED = ("hat", "helmet", "glasses", "weapon")


@dataclass
class CoveringThresholds:
    """Thresholds for :meth:`AttributeExtractor.face_covering`.

    Provenance — these are heuristics, not learned parameters, and they are
    deliberately biased towards *missing* a covering rather than crying
    "masked intruder" at an ordinary visitor (spec §1: a false alarm here is
    worse than a miss).

    * ``min_face_px`` — below roughly 64 px of face width the skin-ratio
      statistic is dominated by JPEG chroma noise. Same order as
      ``LiteFaceMatcher._quality``'s 110 px "confident reference" width, set
      lower here because we only need a ratio, not an embedding.
    * ``min_det_score`` — InsightFace SCRFD scores below ~0.55 are usually
      partial/blurred detections where regions land in the wrong place.
    * ``eye_skin_min`` — the control measurement. If we cannot see skin around
      the *eyes* either, the frame is too dark / the person is turned away and
      the comparison is meaningless; we abstain instead of alarming.
    * ``lower_skin_max`` / ``ratio_max`` — a surgical or cloth mask drops the
      mouth-region skin fraction to near zero. Requiring BOTH an absolute
      floor and a large drop relative to the eye region cancels out global
      lighting and skin tone, which a single absolute threshold cannot.
    * ``symmetry_min`` — a profile view legitimately hides one cheek and one
      mouth corner. When the 5-point landmarks are strongly asymmetric the
      face is not frontal, so we refuse to call it covered.
    * ``min_median_value`` / ``min_eye_saturation`` — the **measurement
      validity gate**, added after testing against this install's real
      captures. A backlit face and an IR night-mode frame both drive every
      skin ratio to zero, which the earlier logic happily reported as a
      balaclava: 11 of 50 real, uncovered faces were flagged. Skin pixels are
      only counted above V=60, so an eye band whose median V is below ~70 is
      measuring exposure, not clothing; and a greyscale (IR) capture has no
      hue for a hue gate to read.

    Both gates read the **eye band**, which no mask or scarf reaches — a
    control must be something the thing being detected cannot influence.

    **Known limitation — full coverings.** "No skin anywhere on the face" is
    what a balaclava produces, but it is *also* what a pale, dim or
    colour-cast frame produces, and a skin-ratio heuristic cannot separate the
    two: across this install's 407 real detected faces the ``full`` rule fired
    once, on an ordinary uncovered face lit through a window. ``full_min_value``
    now demands a genuinely bright eye band before that verdict, and ``full``
    is reported but deliberately **excluded from** ``ALARMING_KINDS`` — the
    payload carries the evidence so a caller can decide, while AEGIS itself
    will not raise a masked-intruder incident off it. The dependable alarming
    signal is ``mask``: the lower face loses its skin while the eye control
    stays valid, which is a *relative* measurement and therefore robust to
    lighting. Reliable balaclava detection needs a trained classifier, not
    this heuristic.

    Tune from real captures; every decision returns its measurements in
    ``evidence`` so a threshold change can be justified from logged data.
    """

    min_face_px: float = 64.0
    min_det_score: float = 0.55
    eye_skin_min: float = 0.30
    lower_skin_max: float = 0.14
    ratio_max: float = 0.42          # lower_skin / eye_skin
    # Sunglasses are opaque, so the eye region loses essentially ALL skin while
    # the mouth stays plainly visible. Tightened from 0.10/0.34 after a
    # squinting subject in shadow tripped the looser rule; the extra
    # `sunglasses_min_value` gate rejects deep eye-socket shadow, which is an
    # exposure artefact rather than an accessory.
    sunglasses_eye_max: float = 0.04
    sunglasses_lower_min: float = 0.45
    sunglasses_min_value: float = 110.0
    forehead_skin_max: float = 0.12  # hood/hat: forehead hidden, face visible
    #: Hood detection cannot separate a hood from a low fringe of hair, so its
    #: confidence is hard-capped and it never counts as `alarming`.
    hood_confidence_cap: float = 0.35
    symmetry_min: float = 0.62       # 0..1, 1 = perfectly frontal
    min_median_value: float = 70.0      # HSV V of the eye band, 0-255
    min_eye_saturation: float = 25.0    # HSV S of the eye band, 0-255
    #: The `full` verdict needs a decisively well-lit eye band, not merely one
    #: that clears the general floor — see the limitation note above.
    full_min_value: float = 120.0


@dataclass
class ClothingResult:
    upper: dict[str, Any] | None
    lower: dict[str, Any] | None
    available: bool
    reason: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "available": self.available,
            "upper": self.upper,
            "lower": self.lower,
            "reason": self.reason,
            "warnings": self.warnings,
        }


class AttributeExtractor:
    """Stateless (apart from the cached accessory detector) attribute extractor."""

    #: reference stature used by the same pinhole maths as ``lite_backend``
    PERSON_H_M = 1.7

    def __init__(
        self,
        *,
        thresholds: CoveringThresholds | None = None,
        model_dir: Path | str | None = None,
        max_kmeans_pixels: int = 2000,
    ) -> None:
        self.t = thresholds or CoveringThresholds()
        self._model_dir = Path(model_dir) if model_dir else None
        self._max_px = int(max_kmeans_pixels)
        self._accessory_detector: Any | None = None
        self._accessory_error: str | None = None
        self._accessory_tried = False

    # =================== clothing ===================

    def clothing(
        self,
        frame: np.ndarray,
        bbox: Sequence[float],
    ) -> dict:
        """Dominant upper/lower garment colour for one person box.

        Torso and leg bands are sampled separately, converted to CIELAB and
        clustered with k-means (k=3). The winning cluster is the largest one
        that is neither mostly skin nor indistinguishable from the background
        sampled just outside the box. Pure CPU; safe in an executor.
        """
        if frame is None or getattr(frame, "size", 0) == 0:
            return ClothingResult(None, None, False, "empty frame").to_dict()
        x1, y1, x2, y2 = self._clip_bbox(frame, bbox)
        if x2 - x1 < 12 or y2 - y1 < 24:
            return ClothingResult(
                None, None, False, f"person box too small ({x2 - x1}x{y2 - y1} px)"
            ).to_dict()

        bg_lab = self._background_lab(frame, (x1, y1, x2, y2))
        warnings: list[str] = []
        upper = self._band_color(frame, (x1, y1, x2, y2), TORSO_BAND, bg_lab, warnings, "upper")
        lower = self._band_color(frame, (x1, y1, x2, y2), LEG_BAND, bg_lab, warnings, "lower")
        return ClothingResult(
            upper=upper,
            lower=lower,
            available=bool(upper or lower),
            reason=None if (upper or lower) else "no usable garment pixels in either band",
            warnings=warnings,
        ).to_dict()

    def _band_color(
        self,
        frame: np.ndarray,
        box: tuple[int, int, int, int],
        band: tuple[float, float, float, float],
        bg_lab: np.ndarray | None,
        warnings: list[str],
        label: str,
    ) -> dict | None:
        import cv2

        x1, y1, x2, y2 = box
        w = x2 - x1
        h = y2 - y1
        by0, by1, bx0, bx1 = band
        ry1 = int(y1 + h * by0)
        ry2 = int(y1 + h * by1)
        rx1 = int(x1 + w * bx0)
        rx2 = int(x1 + w * bx1)
        region = frame[max(0, ry1):ry2, max(0, rx1):rx2]
        if region.size == 0 or region.shape[0] < 3 or region.shape[1] < 3:
            warnings.append(f"{label}: band outside frame")
            return None

        lab = cv2.cvtColor(region, cv2.COLOR_BGR2LAB).reshape(-1, 3).astype(np.float32)
        skin = skin_mask(region).reshape(-1)
        total = lab.shape[0]

        # Subsample for k-means. A deterministic stride keeps the result stable
        # frame to frame (a random sample makes the reported colour flicker).
        if total > self._max_px:
            stride = int(math.ceil(total / self._max_px))
            lab = lab[::stride]
            skin = skin[::stride]

        if lab.shape[0] < 12:
            warnings.append(f"{label}: only {lab.shape[0]} sample pixels")
            return None

        try:
            from sklearn.cluster import KMeans
        except ImportError as exc:  # pragma: no cover - sklearn is a hard dep
            warnings.append(f"{label}: scikit-learn unavailable ({exc})")
            return None

        # Never ask for more clusters than there are distinct colours — a flat
        # garment otherwise triggers a sklearn ConvergenceWarning every frame.
        distinct = int(np.unique(lab, axis=0).shape[0])
        k = max(1, min(3, distinct)) if lab.shape[0] >= 30 else 1
        km = KMeans(n_clusters=k, n_init=4, random_state=0)
        labels = km.fit_predict(lab)

        clusters: list[dict] = []
        for ci in range(k):
            sel = labels == ci
            n = int(sel.sum())
            if n == 0:
                continue
            centre = km.cluster_centers_[ci]
            skin_frac = float(skin[sel].mean()) if skin.size else 0.0
            bg_dist = (
                float(np.linalg.norm(centre - bg_lab)) if bg_lab is not None else 999.0
            )
            clusters.append(
                {
                    "index": ci,
                    "pixels": n,
                    "share": n / float(labels.size),
                    "centre": centre,
                    "skin_fraction": skin_frac,
                    "background_distance": bg_dist,
                }
            )
        if not clusters:
            warnings.append(f"{label}: k-means produced no clusters")
            return None

        # Demote (do not veto) clusters that look like bare skin, or that are
        # perceptually the same as the wall behind them (18 Lab units ~= "you
        # would call these the same colour"). Demotion rather than rejection
        # matters: tan and beige garments sit squarely inside the skin gate,
        # and a hard veto would report "no clothing" for anyone in chinos.
        # A clean cluster always wins; when there is none we still answer, and
        # say in `caveat` why the answer is shaky.
        clean = [
            c for c in clusters
            if c["skin_fraction"] < 0.55 and c["background_distance"] >= 18.0
        ]
        pool = clean or clusters
        best = max(pool, key=lambda c: c["pixels"])
        caveats: list[str] = []
        if not clean:
            if best["skin_fraction"] >= 0.55:
                caveats.append(
                    f"{best['skin_fraction']:.0%} of these pixels fall in the skin "
                    "colour range — this may be bare skin rather than a garment"
                )
            if best["background_distance"] < 18.0:
                caveats.append(
                    "this colour is within 18 Lab units of the background — it "
                    "may be bleed-through from behind the subject"
                )
            warnings.append(f"{label}: {'; '.join(caveats)}")

        out = describe_lab(best["centre"])
        out.update(
            {
                "share": round(best["share"], 3),
                "pixels": best["pixels"],
                "sampled_pixels": int(labels.size),
                "region_pixels": total,
                "skin_fraction": round(best["skin_fraction"], 3),
                "background_distance": round(best["background_distance"], 1),
                "clusters": k,
                "clusters_clean": len(clean),
                "confident": bool(clean),
                "caveats": caveats,
            }
        )
        return out

    def _background_lab(
        self, frame: np.ndarray, box: tuple[int, int, int, int]
    ) -> np.ndarray | None:
        """Median Lab of two vertical strips just outside the person box.

        Used only to *reject* clusters that are really the wall behind them;
        if the box hugs the frame edge we return None and skip that check
        rather than substituting a wrong background.
        """
        import cv2

        x1, y1, x2, y2 = box
        h, w = frame.shape[:2]
        pad = max(4, int((x2 - x1) * 0.18))
        strips = []
        left = frame[y1:y2, max(0, x1 - pad):x1]
        right = frame[y1:y2, x2:min(w, x2 + pad)]
        for s in (left, right):
            if s.size and s.shape[0] >= 3 and s.shape[1] >= 2:
                strips.append(cv2.cvtColor(s, cv2.COLOR_BGR2LAB).reshape(-1, 3))
        if not strips:
            return None
        allpx = np.concatenate(strips, axis=0).astype(np.float32)
        return np.median(allpx, axis=0)

    # =================== face covering ===================

    def face_covering(self, frame: np.ndarray, face: Any) -> dict:
        """Detect a mask / balaclava / hood / sunglasses on one InsightFace face.

        ``face`` is an InsightFace ``Face`` object (needs ``.bbox``; uses
        ``.kps`` and ``.det_score`` when present). Pure CPU.

        Method: compare the fraction of skin-coloured pixels in the lower face
        (mouth + chin) against the same fraction around the eyes. The eye
        region is the control — it cancels lighting and skin tone, which an
        absolute skin threshold cannot. A frontality gate from the 5-point
        landmark symmetry suppresses the verdict on profile views, where one
        side is legitimately hidden.

        Returns ``{covered, kind, confidence, evidence, available}``. When the
        face is too small, too low-scoring, or the eye control fails, it
        returns ``covered: False`` with ``kind: "none"``, confidence 0 and an
        evidence entry saying why it abstained — never a guess.
        """
        ev: list[str] = []
        if frame is None or getattr(frame, "size", 0) == 0:
            return self._covering_result(False, "none", 0.0, ["empty frame"], False)
        bbox = getattr(face, "bbox", None)
        if bbox is None:
            return self._covering_result(
                False, "none", 0.0, ["face object has no bbox"], False
            )
        fx1, fy1, fx2, fy2 = self._clip_bbox(frame, bbox)
        fw = fx2 - fx1
        fh = fy2 - fy1
        if fw < self.t.min_face_px or fh < self.t.min_face_px:
            return self._covering_result(
                False, "none", 0.0,
                [f"face {fw}x{fh}px below min_face_px={self.t.min_face_px:g} — abstained"],
                True,
            )
        det = float(getattr(face, "det_score", 1.0) or 0.0)
        if det < self.t.min_det_score:
            return self._covering_result(
                False, "none", 0.0,
                [f"det_score {det:.2f} < {self.t.min_det_score:g} — abstained"],
                True,
            )

        kps = getattr(face, "kps", None)
        kps_arr = np.asarray(kps, dtype=np.float32) if kps is not None else None
        symmetry = self._landmark_symmetry(kps_arr, (fx1, fy1, fx2, fy2))
        ev.append(f"landmark_symmetry={symmetry:.2f}")

        eye_region, lower_region, forehead_region = self._face_regions(
            frame, (fx1, fy1, fx2, fy2), kps_arr
        )

        eye_skin = self._skin_ratio(eye_region)
        lower_skin = self._skin_ratio(lower_region)
        fore_skin = self._skin_ratio(forehead_region)
        if eye_skin is None or lower_skin is None:
            return self._covering_result(
                False, "none", 0.0, ev + ["face regions unusable — abstained"], True
            )
        ev.append(f"eye_skin={eye_skin:.2f}")
        ev.append(f"lower_face_skin={lower_skin:.2f}")
        if fore_skin is not None:
            ev.append(f"forehead_skin={fore_skin:.2f}")

        if symmetry < self.t.symmetry_min:
            return self._covering_result(
                False, "none", 0.0,
                ev + [
                    f"non-frontal (symmetry < {self.t.symmetry_min:g}) — "
                    "refusing to call a profile view covered"
                ],
                True,
            )

        # --- sunglasses: evaluated FIRST, against its own control ---
        # Every other verdict is gated on the eye band being well exposed, but
        # dark lenses are precisely what sunglasses produce — that gate would
        # veto the thing it is meant to measure. So sunglasses uses the MOUTH
        # band as its control: the frame is proven good because the lower face
        # is bright and full of skin, while the eye band is opaque.
        lower_v = self._median_value(lower_region)
        if (
            eye_skin <= self.t.sunglasses_eye_max
            and lower_skin >= self.t.sunglasses_lower_min
            and lower_v is not None
            and lower_v >= self.t.sunglasses_min_value
        ):
            conf = self._confidence(
                min(1.0, (self.t.sunglasses_lower_min - eye_skin)), det, symmetry
            )
            return self._covering_result(
                True, "sunglasses", conf,
                ev + [
                    f"mouth band is bright (median V {lower_v:.0f}) and full of "
                    "skin while the eye band is opaque"
                ],
                True,
            )

        # --- measurement validity gate -------------------------------
        # Before trusting the eye band as a control, check the skin gate can
        # work on it at all. Without this, every backlit or IR frame reads as a
        # balaclava (see CoveringThresholds for the measured false-alarm rate).
        valid, why, stats = self._measurement_valid(frame, eye_region)
        ev.append(
            f"eye_band_value={stats['eye_median_v']:.0f} "
            f"eye_band_sat={stats['eye_median_s']:.0f}"
        )
        if not valid:
            return self._covering_result(False, "none", 0.0, ev + [why], True)

        # --- full covering (balaclava / helmet visor): nothing visible ---
        # Only reachable when the validity gate passed, i.e. the eye band is
        # properly exposed in a colour frame and STILL shows no skin. Without
        # that gate "no skin anywhere" just means the measurement failed.
        if (
            eye_skin < self.t.sunglasses_eye_max
            and lower_skin < self.t.lower_skin_max
            and stats["eye_median_v"] >= self.t.full_min_value
        ):
            conf = self._confidence(
                1.0 - max(eye_skin, lower_skin), det, symmetry
            )
            return self._covering_result(
                True, "full", conf,
                ev + [
                    "eye band is brightly lit and coloured yet shows no skin, "
                    "and neither does the mouth region. Advisory only: a pale "
                    "or colour-cast frame produces the same signature, so this "
                    "does not by itself justify a masked-person incident"
                ],
                True,
            )

        # --- mask: eye control passes, mouth region loses its skin ---
        if eye_skin >= self.t.eye_skin_min:
            ratio = lower_skin / eye_skin
            ev.append(f"lower/eye ratio={ratio:.2f}")
            if lower_skin <= self.t.lower_skin_max and ratio <= self.t.ratio_max:
                conf = self._confidence(
                    min(1.0, (self.t.ratio_max - ratio) / max(self.t.ratio_max, 1e-6)),
                    det,
                    symmetry,
                )
                return self._covering_result(
                    True, "mask", conf,
                    ev + [
                        "mouth/chin skin far below the eye-region control "
                        "— consistent with a mask or scarf"
                    ],
                    True,
                )

        # --- hood / hat: face visible, forehead+hairline covered ---
        if (
            fore_skin is not None
            and fore_skin <= self.t.forehead_skin_max
            and lower_skin >= self.t.sunglasses_lower_min
            and eye_skin >= self.t.eye_skin_min
        ):
            return self._covering_result(
                True, "hood",
                min(
                    self.t.hood_confidence_cap,
                    self._confidence(0.45, det, symmetry),
                ),
                ev + [
                    "forehead covered while the rest of the face is visible; "
                    "a low fringe of hair produces exactly this signature, so "
                    "hood is advisory only and never counts as alarming"
                ],
                True,
            )

        return self._covering_result(
            False, "none", 0.0, ev + ["face reads as uncovered"], True
        )

    #: Kinds that may justify raising a masked-person incident, and the
    #: confidence a consumer should require before doing so. Every other kind
    #: is informational because each has a benign look-alike this method
    #: cannot rule out: ``hood`` vs a low fringe of hair, ``sunglasses`` vs
    #: deep eye shadow, ``full`` vs a pale or colour-cast frame. Only ``mask``
    #: rests on a relative measurement against a validated control.
    ALARMING_KINDS = ("mask",)
    ALARMING_MIN_CONFIDENCE = 0.60

    @classmethod
    def _covering_result(
        cls, covered: bool, kind: str, confidence: float,
        evidence: list[str], available: bool,
    ) -> dict:
        conf = round(float(confidence), 3)
        return {
            "covered": bool(covered),
            "kind": kind,
            "confidence": conf,
            "evidence": evidence,
            "available": bool(available),
            # Explicit so a caller cannot accidentally raise "masked intruder"
            # off an advisory hood/sunglasses reading.
            "alarming": bool(
                covered
                and kind in cls.ALARMING_KINDS
                and conf >= cls.ALARMING_MIN_CONFIDENCE
            ),
        }

    @staticmethod
    def _confidence(strength: float, det_score: float, symmetry: float) -> float:
        """Blend signal strength with how much we trust the detection itself.

        Capped at 0.92 — this is a heuristic, never a certainty.
        """
        s = max(0.0, min(1.0, float(strength)))
        return float(min(0.92, 0.35 + 0.40 * s + 0.15 * det_score + 0.10 * symmetry) * (0.5 + 0.5 * s))

    def _measurement_valid(
        self, frame: np.ndarray, eye_region: np.ndarray | None
    ) -> tuple[bool, str, dict]:
        """Can the HSV skin gate say anything useful about this face?

        Both checks read the **eye band**, which no mask or scarf reaches, so
        the thing being detected cannot suppress its own control. See
        :class:`CoveringThresholds` for where the numbers come from and for
        the limitation this deliberately accepts.

        Returns ``(valid, reason_if_not, stats)``.
        """
        import cv2

        stats = {"eye_median_v": 0.0, "eye_median_s": 0.0}
        if eye_region is None or eye_region.size == 0:
            return False, "eye band unusable — abstained", stats
        eye_hsv = cv2.cvtColor(eye_region, cv2.COLOR_BGR2HSV)
        stats["eye_median_v"] = float(np.median(eye_hsv[..., 2]))
        stats["eye_median_s"] = float(np.median(eye_hsv[..., 1]))
        if stats["eye_median_s"] < self.t.min_eye_saturation:
            return (
                False,
                f"eye band is near-greyscale (median S {stats['eye_median_s']:.0f} "
                f"< {self.t.min_eye_saturation:g}, e.g. IR night mode or a grey "
                "covering); a hue-based skin gate cannot tell those apart "
                "— abstained",
                stats,
            )
        if stats["eye_median_v"] < self.t.min_median_value:
            return (
                False,
                f"eye band is underexposed (median V {stats['eye_median_v']:.0f} "
                f"< {self.t.min_median_value:g}); skin pixels are only counted "
                "above V=60, so this measures exposure, not coverage — abstained",
                stats,
            )
        return True, "", stats

    def _face_regions(
        self,
        frame: np.ndarray,
        box: tuple[int, int, int, int],
        kps: np.ndarray | None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
        """(eye band, lower-face band, forehead band) crops."""
        x1, y1, x2, y2 = box
        h = y2 - y1
        pad_y = int(h * EYE_BAND_PAD)

        if kps is not None and kps.shape[0] >= 5:
            eye_y = float((kps[0][1] + kps[1][1]) / 2.0)
            mouth_y = float((kps[3][1] + kps[4][1]) / 2.0)
            nose_y = float(kps[2][1])
            ey1 = int(max(y1, eye_y - pad_y))
            ey2 = int(min(y2, eye_y + pad_y))
            ly1 = int(max(y1, (nose_y + mouth_y) / 2.0 - pad_y * 0.5))
            ly2 = int(min(y2, mouth_y + pad_y * 1.4))
        else:
            ey1 = int(y1 + h * 0.28)
            ey2 = int(y1 + h * 0.46)
            ly1 = int(y1 + h * LOWER_FACE_TOP)
            ly2 = int(y1 + h * 0.92)

        fy1 = int(y1 + h * FOREHEAD_BAND[0])
        fy2 = int(y1 + h * FOREHEAD_BAND[1])
        eye = frame[max(0, ey1):max(ey1 + 1, ey2), x1:x2]
        lower = frame[max(0, ly1):max(ly1 + 1, ly2), x1:x2]
        fore = frame[max(0, fy1):max(fy1 + 1, fy2), x1:x2]
        return eye, lower, (fore if fore.size else None)

    @staticmethod
    def _skin_ratio(region: np.ndarray | None) -> float | None:
        if region is None or region.size == 0 or region.shape[0] < 2:
            return None
        m = skin_mask(region)
        return float(m.mean())

    @staticmethod
    def _median_value(region: np.ndarray | None) -> float | None:
        """Median HSV value (brightness) of a region, or None if unusable."""
        import cv2

        if region is None or region.size == 0 or region.shape[0] < 2:
            return None
        return float(np.median(cv2.cvtColor(region, cv2.COLOR_BGR2HSV)[..., 2]))

    @staticmethod
    def _landmark_symmetry(
        kps: np.ndarray | None, box: tuple[int, int, int, int]
    ) -> float:
        """0..1 frontality score from the InsightFace 5-point landmarks.

        InsightFace exposes no per-landmark confidence, so we use the geometric
        equivalent: on a frontal face the nose sits midway between the eyes and
        midway between the mouth corners. On a profile it does not. Returns 1.0
        when landmarks are missing so the caller's other gates still apply.
        """
        if kps is None or kps.shape[0] < 5:
            return 1.0
        le, re, nose, lm, rm = (kps[i] for i in range(5))
        eye_span = float(abs(re[0] - le[0])) or 1.0
        eye_mid = (le[0] + re[0]) / 2.0
        mouth_span = float(abs(rm[0] - lm[0])) or 1.0
        mouth_mid = (lm[0] + rm[0]) / 2.0
        eye_off = abs(float(nose[0]) - eye_mid) / eye_span
        mouth_off = abs(float(nose[0]) - mouth_mid) / mouth_span
        off = (eye_off + mouth_off) / 2.0
        # off ~0 frontal, ~0.5+ hard profile.
        return float(max(0.0, min(1.0, 1.0 - 2.0 * off)))

    # =================== height ===================

    def height_estimate(
        self,
        bbox: Sequence[float],
        camera_intrinsics: dict | None = None,
    ) -> dict:
        """Estimate stature in metres from a person bbox.

        Uses the same pinhole model as ``vision/lite_backend.py``
        (``fy = (frame_h/2) / tan(fov/2)``, ``depth = 1.7 * fy / body_px``),
        run backwards. Monocular vision cannot recover scale on its own, so
        one of two extra facts is required:

        * ``depth_m`` — distance to the subject (e.g. from a depth sensor, or
          ``lite_backend``'s own 1.7 m-reference depth if you accept the
          circularity) → ``method="pinhole_depth"``.
        * ``camera_height_m`` — mount height above the floor, with the subject
          standing on that floor → ``method="ground_plane"``; depth comes from
          how far the feet fall below the principal point, which is the
          textbook single-camera ground-plane solution and does NOT assume the
          person's stature.

        With neither, it returns ``value: None`` and says why. Pure CPU.
        """
        ci = dict(camera_intrinsics or {})
        x1, y1, x2, y2 = (float(v) for v in bbox)
        body_px = y2 - y1
        if body_px <= 1:
            return {
                "value": None, "confidence": 0.0, "method": "unavailable",
                "reason": "degenerate bbox height",
            }

        frame_h = float(ci.get("frame_h") or ci.get("height") or 0.0)
        fy = ci.get("fy")
        if fy is None:
            fov_deg = float(ci.get("fov_deg", 78.0))
            if frame_h <= 0:
                return {
                    "value": None, "confidence": 0.0, "method": "unavailable",
                    "reason": "need camera_intrinsics.fy or (frame_h + fov_deg)",
                }
            fy = (frame_h / 2.0) / math.tan(math.radians(fov_deg) / 2.0)
        fy = float(fy)

        notes: list[str] = []
        depth_m = ci.get("depth_m")
        method: str
        if depth_m is not None and float(depth_m) > 0:
            depth = float(depth_m)
            method = "pinhole_depth"
        else:
            cam_h = ci.get("camera_height_m")
            if cam_h is None or float(cam_h) <= 0:
                return {
                    "value": None, "confidence": 0.0, "method": "unavailable",
                    "reason": (
                        "monocular scale is ambiguous — supply "
                        "camera_intrinsics.depth_m or camera_intrinsics.camera_height_m"
                    ),
                }
            cy = float(ci.get("cy", (frame_h / 2.0) if frame_h > 0 else 0.0))
            foot_offset = y2 - cy
            if foot_offset <= 2.0:
                return {
                    "value": None, "confidence": 0.0, "method": "ground_plane",
                    "reason": (
                        "feet are at or above the horizon in this frame; the "
                        "ground-plane solution is undefined there"
                    ),
                }
            depth = float(cam_h) * fy / foot_offset
            method = "ground_plane"
            notes.append(f"depth={depth:.2f}m from ground plane")

        value = depth * body_px / fy

        # Confidence: penalise truncation at the frame edge, small boxes and
        # implausible results. Never exceeds 0.85 — this is an estimate.
        conf = 0.65
        frame_w = float(ci.get("frame_w") or ci.get("width") or 0.0)
        if frame_h > 0 and (y1 <= 1.0 or y2 >= frame_h - 1.0):
            conf -= 0.35
            notes.append("bbox touches the top/bottom frame edge — likely truncated")
        if frame_w > 0 and (x1 <= 1.0 or x2 >= frame_w - 1.0):
            conf -= 0.10
            notes.append("bbox touches a side frame edge")
        if body_px < 80:
            conf -= 0.20
            notes.append(f"only {body_px:.0f}px of body height")
        if method == "pinhole_depth" and ci.get("depth_from_stature_prior"):
            conf = 0.0
            notes.append(
                "depth was itself derived from a 1.7 m stature prior — the "
                "result is circular and carries no information"
            )
        if not (1.0 <= value <= 2.3):
            conf = min(conf, 0.15)
            notes.append(f"{value:.2f}m is outside the plausible human range")
        conf = float(max(0.0, min(0.85, conf)))

        return {
            "value": round(float(value), 3),
            "confidence": round(conf, 3),
            "method": method,
            "depth_m": round(float(depth), 3),
            "body_px": round(body_px, 1),
            "fy": round(fy, 2),
            "notes": notes,
            "reference_stature_m": self.PERSON_H_M,
        }

    # =================== accessories ===================

    def accessories(self, frame: np.ndarray, bbox: Sequence[float]) -> dict:
        """Best-effort bag / backpack detection on a person crop.

        Uses the same MediaPipe EfficientDet-Lite model the vision backend
        already caches in ``data/models/``. That model is COCO-trained, so it
        can name ``backpack``/``handbag``/``suitcase``/``umbrella``/``tie`` and
        genuinely cannot name a hat — those are listed in ``unsupported`` and
        never inferred.

        Returns ``{available, accessories, unsupported, reason, hint}``.
        Builds the detector on first call (disk I/O) — safe in an executor,
        not on the event loop.
        """
        det = self._get_accessory_detector()
        if det is None:
            return {
                "available": False,
                "accessories": [],
                "supported": list(ACCESSORY_CLASSES),
                "unsupported": list(ACCESSORY_UNSUPPORTED),
                "reason": self._accessory_error,
                "hint": (
                    "needs mediapipe plus data/models/efficientdet_lite0.tflite "
                    "(the vision backend downloads it on first live run)"
                ),
            }
        if frame is None or getattr(frame, "size", 0) == 0:
            return {
                "available": True, "accessories": [], "supported": list(ACCESSORY_CLASSES),
                "unsupported": list(ACCESSORY_UNSUPPORTED), "reason": "empty frame",
                "hint": None,
            }

        import cv2
        import mediapipe as mp

        x1, y1, x2, y2 = self._clip_bbox(frame, bbox)
        # Widen: a backpack or a shoulder bag sits outside the person box.
        pad_x = int((x2 - x1) * 0.35)
        pad_y = int((y2 - y1) * 0.12)
        h, w = frame.shape[:2]
        cx1, cy1 = max(0, x1 - pad_x), max(0, y1 - pad_y)
        cx2, cy2 = min(w, x2 + pad_x), min(h, y2 + pad_y)
        crop = frame[cy1:cy2, cx1:cx2]
        if crop.size == 0:
            return {
                "available": True, "accessories": [], "supported": list(ACCESSORY_CLASSES),
                "unsupported": list(ACCESSORY_UNSUPPORTED), "reason": "empty crop",
                "hint": None,
            }
        rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        try:
            res = det.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb))
        except Exception as exc:  # noqa: BLE001 - surfaced, not hidden
            log.warning("accessory detection failed: %s", exc)
            return {
                "available": False, "accessories": [],
                "supported": list(ACCESSORY_CLASSES),
                "unsupported": list(ACCESSORY_UNSUPPORTED),
                "reason": f"detector raised {type(exc).__name__}: {exc}",
                "hint": None,
            }

        found: list[dict] = []
        for d in res.detections or []:
            if not d.categories:
                continue
            cat = d.categories[0]
            name = (cat.category_name or "").lower()
            if name not in ACCESSORY_CLASSES:
                continue
            bb = d.bounding_box
            found.append(
                {
                    "kind": name,
                    "confidence": round(float(cat.score), 3),
                    "bbox": [
                        float(cx1 + bb.origin_x), float(cy1 + bb.origin_y),
                        float(cx1 + bb.origin_x + bb.width),
                        float(cy1 + bb.origin_y + bb.height),
                    ],
                }
            )
        found.sort(key=lambda a: a["confidence"], reverse=True)
        return {
            "available": True,
            "accessories": found,
            "supported": list(ACCESSORY_CLASSES),
            "unsupported": list(ACCESSORY_UNSUPPORTED),
            "reason": None,
            "hint": None,
        }

    def accessory_backend_status(self) -> dict:
        """``{available, reason, hint}`` without running a detection."""
        det = self._get_accessory_detector()
        return {
            "available": det is not None,
            "reason": self._accessory_error,
            "hint": None if det is not None else (
                "install mediapipe and let the vision backend download "
                "data/models/efficientdet_lite0.tflite"
            ),
        }

    def _model_path(self) -> Path:
        if self._model_dir is not None:
            return self._model_dir / "efficientdet_lite0.tflite"
        from ..config import get_settings

        return get_settings().abs_path("data/models") / "efficientdet_lite0.tflite"

    def _get_accessory_detector(self):
        if self._accessory_tried:
            return self._accessory_detector
        self._accessory_tried = True
        try:
            from mediapipe.tasks.python import vision as mp_vision
            from mediapipe.tasks.python.core.base_options import BaseOptions
        except ImportError as exc:
            self._accessory_error = f"mediapipe not importable: {exc}"
            log.info("accessory detection unavailable — %s", self._accessory_error)
            return None
        path = self._model_path()
        if not path.exists():
            self._accessory_error = f"object-detector model missing at {path}"
            log.info("accessory detection unavailable — %s", self._accessory_error)
            return None
        try:
            opts = mp_vision.ObjectDetectorOptions(
                base_options=BaseOptions(model_asset_path=str(path)),
                running_mode=mp_vision.RunningMode.IMAGE,
                score_threshold=0.35,
                max_results=8,
            )
            self._accessory_detector = mp_vision.ObjectDetector.create_from_options(opts)
        except Exception as exc:  # noqa: BLE001 - surfaced via _accessory_error
            self._accessory_error = f"{type(exc).__name__}: {exc}"
            log.warning("accessory detector build failed: %s", self._accessory_error)
            return None
        return self._accessory_detector

    # =================== shared ===================

    @staticmethod
    def _clip_bbox(frame: np.ndarray, bbox: Sequence[float]) -> tuple[int, int, int, int]:
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = (float(v) for v in bbox)
        return (
            max(0, min(int(x1), w - 1)),
            max(0, min(int(y1), h - 1)),
            max(1, min(int(x2), w)),
            max(1, min(int(y2), h)),
        )


def capability() -> dict:
    """``{available, reason, hint}`` for the attributes subsystem."""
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
