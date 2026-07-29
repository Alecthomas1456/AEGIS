"""Multi-view face aggregation: pose binning, coverage, atlas, 3D head model.

What this genuinely produces
----------------------------
* A pose-binned record of the best face crop we hold per viewing angle
  (``face_views`` table), scored on sharpness, size, detector score and
  landmark symmetry.
* A **coverage report** — which angles are filled, which are missing, a 0-1
  completeness score, and a plain sentence saying what still needs capturing.
* A **texture atlas** PNG: every kept view similarity-aligned to the canonical
  ArcFace 5-point frame and tiled into a grid.
* A **3D landmark point set**: the 5 facial landmarks triangulated across yaw
  bins under an orthographic camera. Five points is a real, checkable 3D
  measurement — and it is five points, not a face mesh.
* A **fitted head mesh**, exported as GLB. The generic head from
  :mod:`backend.intel.head_template` is warped onto those five measured points
  (similarity transform, then an anisotropic scale, then a Gaussian RBF
  displacement) and textured by projecting the captures onto it.

Say what that mesh is, exactly
------------------------------
It is a **proportion-fitted generic head carrying a projected photographic
texture**. It is not a scan and it is not a likeness. Five landmarks can pin
down the placement of the eyes, nose and mouth and the overall proportions of
the head; they say nothing at all about the shape of a nose, the line of a jaw
or the back of a skull, and this module never pretends otherwise. Every build
carries a per-region breakdown of what is:

``measured``   constrained by the triangulated landmarks from real captures
``inferred``   interpolated between measured points, or mirrored from the
               other side of the face under the bilateral-symmetry assumption
``template``   generic head geometry with no data behind it at all

Mirrored views
--------------
Faces are approximately symmetric, so a missing ``right`` can be synthesised by
flipping ``left``. Those synthetic views fill the atlas and the texture, and
they are marked ``inferred`` everywhere they appear. They are **never** used
for recognition or matching, and they are used for the *geometry* only when the
real views alone cannot solve it — forcing symmetry onto a face we could
actually measure would make the result worse, not better.

Threading: DB access is async; all OpenCV/InsightFace work happens in
``run_in_executor``.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from .head_template import (
    ADJACENT_REGIONS,
    ANCHOR_NAMES,
    LANDMARK_REGIONS,
    REGION_LABELS,
    TEMPLATE_VERSION,
    HeadTemplate,
    get_head_template,
    region_provenance_codes,
    summarise_regions,
    vertex_normals,
    write_glb,
)

log = logging.getLogger("aegis.intel.face3d")

#: Bump when the fitting maths changes, so stored models rebuild themselves.
MODEL_VERSION = "1"

#: Every pose bin we try to fill. Order matters — it is the atlas layout order.
BINS: tuple[str, ...] = (
    "frontal", "left", "right", "up", "down", "profile_l", "profile_r",
)

#: Bins that must be filled before a multi-view reconstruction is worth doing.
CORE_BINS: tuple[str, ...] = ("frontal", "left", "right")

# Yaw/pitch cut points in degrees. Approximate by construction (see
# :func:`estimate_pose`), so the bands are wide.
YAW_FRONTAL_DEG = 18.0
YAW_PROFILE_DEG = 45.0
PITCH_DEG = 18.0

#: ArcFace's canonical 5-point template at 112x112 — the same alignment target
#: InsightFace uses internally, so aligned crops are directly comparable.
ARCFACE_5PT = np.array(
    [
        [38.2946, 51.6963],   # left eye
        [73.5318, 51.5014],   # right eye
        [56.0252, 71.7366],   # nose tip
        [41.5493, 92.3655],   # left mouth corner
        [70.7299, 92.2041],   # right mouth corner
    ],
    dtype=np.float32,
)
ALIGNED_SIZE = 160
ATLAS_COLS = 4

LANDMARK_NAMES = ("left_eye", "right_eye", "nose", "mouth_left", "mouth_right")

HUMAN_BIN_NAMES = {
    "frontal": "a straight-on view",
    "left": "a three-quarter view from their left",
    "right": "a three-quarter view from their right",
    "up": "a view looking up at them",
    "down": "a view looking down at them",
    "profile_l": "a full left-profile view",
    "profile_r": "a full right-profile view",
}

#: Bins that can stand in for each other under bilateral symmetry. ``up`` and
#: ``down`` have no partner — a face is symmetric left-to-right, not
#: top-to-bottom — so those stay genuinely missing rather than being invented.
MIRROR_PAIRS: dict[str, str] = {
    "left": "right",
    "right": "left",
    "profile_l": "profile_r",
    "profile_r": "profile_l",
}

#: Texture/geometry weight applied to a mirrored view relative to a real one.
MIRROR_WEIGHT = 0.7

#: How much better a view must be before it is worth rebuilding the model.
QUALITY_MARGIN = 0.05

#: Shortest gap between two automatic refresh attempts for one person.
REFRESH_COOLDOWN_S = 300.0

#: Baked texture resolution. 512 is well past the resolution of the captures
#: this is built from; larger would only interpolate noise.
TEXTURE_SIZE = 512

#: Neutral fill for texels no capture ever saw. Deliberately a flat grey and
#: not an extrapolated skin tone — untextured must *look* untextured.
UNTEXTURED_BGR = (184, 184, 184)


@dataclass
class ViewCandidate:
    path: str
    bin: str
    yaw: float
    pitch: float
    roll: float
    quality: float
    landmarks: np.ndarray            # 5x2, frame coordinates
    aligned: np.ndarray | None = None
    detail: dict = field(default_factory=dict)


# ===========================================================================
# pose + quality (pure functions — executor-safe)
# ===========================================================================


def estimate_pose(kps: np.ndarray) -> tuple[float, float, float]:
    """Approximate (yaw, pitch, roll) in degrees from InsightFace 5 points.

    InsightFace's ``buffalo_*`` bundles used here load only the detection and
    recognition modules, so ``face.pose`` (which comes from the 3D-landmark
    module) is not populated. These are geometric approximations:

    * **roll** — exact: the angle of the inter-ocular line.
    * **yaw** — from how far the nose sits off the eye midpoint along the
      inter-ocular direction, normalised by the eye span. Frontal ≈ 0; the
      nose reaches the eye line at a full profile, hence the 90° scaling.
    * **pitch** — from where the nose falls between the eye line and the mouth
      line. On a frontal face it sits near 45% of the way down; looking up
      pushes it down that axis and vice versa.

    Sign convention: positive yaw = head turned toward the **image right**;
    positive pitch = face tilted **up**. Accurate to roughly ±10°, which is
    why the bin bands are wide.
    """
    k = np.asarray(kps, dtype=np.float64).reshape(-1, 2)
    if k.shape[0] < 5:
        return 0.0, 0.0, 0.0
    le, re, nose, ml, mr = k[0], k[1], k[2], k[3], k[4]

    eye_vec = re - le
    eye_span = float(np.linalg.norm(eye_vec)) or 1.0
    roll = math.degrees(math.atan2(float(eye_vec[1]), float(eye_vec[0])))

    eye_mid = (le + re) / 2.0
    axis = eye_vec / eye_span
    offset = float(np.dot(nose - eye_mid, axis)) / eye_span
    yaw = float(np.clip(offset * 2.0, -1.0, 1.0)) * 90.0

    mouth_mid = (ml + mr) / 2.0
    vertical = mouth_mid - eye_mid
    v_len = float(np.linalg.norm(vertical)) or 1.0
    v_axis = vertical / v_len
    down = float(np.dot(nose - eye_mid, v_axis)) / v_len
    # 0.45 is where the nose tip sits on a level face; ±0.45 covers the range.
    pitch = float(np.clip((0.45 - down) / 0.45, -1.0, 1.0)) * 45.0
    return float(yaw), float(pitch), float(roll)


def bin_for_pose(yaw: float, pitch: float) -> str:
    """Map an approximate (yaw, pitch) to one of :data:`BINS`."""
    if abs(yaw) >= YAW_PROFILE_DEG:
        return "profile_r" if yaw > 0 else "profile_l"
    if abs(yaw) >= YAW_FRONTAL_DEG:
        return "right" if yaw > 0 else "left"
    if pitch >= PITCH_DEG:
        return "up"
    if pitch <= -PITCH_DEG:
        return "down"
    return "frontal"


def landmark_symmetry(kps: np.ndarray) -> float:
    """0-1 frontality: 1 = the nose sits dead centre, 0 = hard profile.

    Same definition as ``attributes.AttributeExtractor._landmark_symmetry`` —
    the nose's offset from the eye and mouth midpoints, normalised by their
    spans — so "frontal" means the same thing everywhere in the codebase.
    A distance-based balance measure was tried first and rejected: it still
    read 0.91 on a 70° profile, because foreshortening shrinks both distances
    together.

    In :func:`view_quality` this acts as a mild preference for well-framed
    views; it is not a gate, so genuinely wanted profile views still win their
    own bin.
    """
    k = np.asarray(kps, dtype=np.float64).reshape(-1, 2)
    if k.shape[0] < 5:
        return 0.0
    le, re, nose, ml, mr = k[0], k[1], k[2], k[3], k[4]
    eye_span = float(abs(re[0] - le[0])) or 1.0
    mouth_span = float(abs(mr[0] - ml[0])) or 1.0
    eye_off = abs(float(nose[0]) - (le[0] + re[0]) / 2.0) / eye_span
    mouth_off = abs(float(nose[0]) - (ml[0] + mr[0]) / 2.0) / mouth_span
    off = (eye_off + mouth_off) / 2.0
    return float(max(0.0, min(1.0, 1.0 - 2.0 * off)))


def view_quality(image: np.ndarray, bbox: Sequence[float], det_score: float,
                 kps: np.ndarray) -> tuple[float, dict]:
    """Blend sharpness, face size, detector score and symmetry into 0-1.

    Sharpness is the variance of the Laplacian, normalised by 130 — the same
    constant ``vision/face_lite.LiteFaceMatcher._quality`` uses, so the two
    scores stay comparable.
    """
    import cv2

    x1, y1, x2, y2 = (int(v) for v in bbox)
    h, w = image.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)
    crop = image[y1:y2, x1:x2]
    sharp_raw = 0.0
    if crop.size:
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        sharp_raw = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    sharp_q = min(1.0, sharp_raw / 130.0)
    size_q = min(1.0, max(0.0, (x2 - x1) / 110.0))
    sym = landmark_symmetry(kps)
    score = (
        0.35 * sharp_q + 0.25 * size_q + 0.25 * float(det_score) + 0.15 * sym
    )
    return float(max(0.0, min(1.0, score))), {
        "sharpness": round(sharp_raw, 1),
        "sharpness_norm": round(sharp_q, 3),
        "size_px": int(x2 - x1),
        "size_norm": round(size_q, 3),
        "det_score": round(float(det_score), 3),
        "symmetry": round(sym, 3),
    }


def align_face(image: np.ndarray, kps: np.ndarray,
               size: int = ALIGNED_SIZE) -> np.ndarray | None:
    """Similarity-transform a face onto the canonical ArcFace 5-point frame."""
    import cv2

    src = np.asarray(kps, dtype=np.float32).reshape(-1, 2)[:5]
    if src.shape[0] < 5:
        return None
    dst = ARCFACE_5PT * (size / 112.0)
    m, _inliers = cv2.estimateAffinePartial2D(
        src, dst, method=cv2.LMEDS, refineIters=20
    )
    if m is None:
        return None
    return cv2.warpAffine(image, m, (size, size), borderValue=(0, 0, 0))


def triangulate_landmarks(views: Sequence[dict]) -> dict:
    """Orthographic multi-view triangulation of the 5 landmarks.

    Model: with the head rotating about the vertical axis by yaw ``θ`` and an
    orthographic camera,

        x_img = X·cos θ + Z·sin θ      y_img = Y

    Landmarks are first normalised per view (origin at the eye midpoint) so
    the views share a metric. Each landmark's ``(X, Z)`` then comes from a
    least-squares solve over the views, and ``Y`` is the mean of the
    normalised image ordinates.

    The scale must be **yaw-invariant**, so it is the vertical eye-to-mouth
    distance, not the inter-ocular distance: rotation about the vertical axis
    leaves image ``y`` untouched but foreshortens eye separation by
    ``cos(yaw)``, and normalising by that would rescale every view differently
    and bias the solve (it left a ~0.06 residual on synthetic data that should
    fit exactly).

    Needs at least two views whose yaw differs by ≥15°, otherwise the system
    is degenerate and we say so instead of returning a flat "3D" set.
    """
    usable = [v for v in views if v.get("landmarks") is not None]
    if len(usable) < 2:
        return {
            "available": False,
            "reason": f"need 2+ views with landmarks, have {len(usable)}",
            "points": [],
        }
    yaws = [float(v["yaw"]) for v in usable]
    spread = max(yaws) - min(yaws)
    if spread < 15.0:
        return {
            "available": False,
            "reason": (
                f"yaw spread is only {spread:.1f}° — orthographic "
                "triangulation is degenerate below 15°"
            ),
            "points": [],
            "yaw_spread_deg": round(spread, 1),
        }

    normalised: list[tuple[float, np.ndarray]] = []
    for v in usable:
        k = np.asarray(v["landmarks"], dtype=np.float64).reshape(-1, 2)[:5]
        if k.shape[0] < 5:
            continue
        eye_mid = (k[0] + k[1]) / 2.0
        mouth_mid = (k[3] + k[4]) / 2.0
        scale = abs(float(mouth_mid[1] - eye_mid[1]))
        if scale < 1e-6:
            continue
        normalised.append((math.radians(float(v["yaw"])), (k - eye_mid) / scale))
    if len(normalised) < 2:
        return {"available": False, "reason": "landmark arrays malformed", "points": []}

    points: list[dict] = []
    residuals: list[float] = []
    for i in range(5):
        A = np.array([[math.cos(t), math.sin(t)] for t, _k in normalised])
        b = np.array([k[i][0] for _t, k in normalised])
        sol, res, rank, _sv = np.linalg.lstsq(A, b, rcond=None)
        if rank < 2:
            return {
                "available": False,
                "reason": "view geometry is rank-deficient",
                "points": [],
            }
        X, Z = float(sol[0]), float(sol[1])
        # Image y is negative-down; flip so +Y is up, like the X/Z axes.
        Y = float(-np.mean([k[i][1] for _t, k in normalised]))
        err = float(np.sqrt(res[0] / len(normalised))) if res.size else 0.0
        residuals.append(err)
        points.append(
            {
                "name": LANDMARK_NAMES[i],
                "xyz": [round(X, 4), round(Y, 4), round(Z, 4)],
                "residual": round(err, 4),
                "views": len(normalised),
            }
        )
    return {
        "available": True,
        "reason": None,
        "points": points,
        "views_used": len(normalised),
        "yaw_spread_deg": round(spread, 1),
        "mean_residual": round(float(np.mean(residuals)), 4),
        "units": (
            "eye-to-mouth distances (eye midpoint at the origin, +Y up, "
            "+Z forward); this scale is chosen because it is invariant to yaw"
        ),
        "method": "orthographic least squares across yaw bins",
    }


# ===========================================================================
# symmetry: mirroring a captured angle onto its missing partner
# ===========================================================================


def mirror_landmarks(kps: np.ndarray, width: float) -> np.ndarray:
    """Reflect 5 landmarks into a horizontally flipped image of that width.

    Flipping the image also swaps which side of the face each point is on, so
    the InsightFace ordering (left eye, right eye, nose, left mouth corner,
    right mouth corner) must be re-ordered — otherwise "left eye" would end up
    on the right of the mirrored image and every downstream measurement that
    assumes the ordering would be quietly wrong.
    """
    k = np.asarray(kps, dtype=np.float64).reshape(-1, 2).copy()
    if k.shape[0] < 5:
        return k
    k[:, 0] = float(width) - 1.0 - k[:, 0]
    return k[[1, 0, 2, 4, 3]]


def mirror_view(view: dict, target_bin: str) -> dict | None:
    """Synthesise ``target_bin`` by flipping ``view``. Marked ``inferred``.

    Everything that has a handedness is flipped together: the aligned tile,
    the landmark ordering, the yaw sign and the roll sign. Quality is carried
    across unchanged but weighted down by :data:`MIRROR_WEIGHT` wherever it is
    used, because a mirrored view is an assumption, not an observation.
    """
    import cv2

    image = view.get("image")
    aligned = view.get("aligned")
    kps = view.get("landmarks")
    if kps is None:
        return None
    width = float(image.shape[1]) if image is not None else 0.0
    if width <= 0:
        return None
    out = dict(view)
    out["bin"] = target_bin
    out["source_bin"] = view["bin"]
    out["inferred"] = True
    out["yaw"] = -float(view.get("yaw") or 0.0)
    out["roll"] = -float(view.get("roll") or 0.0)
    out["image"] = cv2.flip(image, 1)
    out["aligned"] = cv2.flip(aligned, 1) if aligned is not None else None
    out["landmarks"] = mirror_landmarks(kps, width)
    return out


def add_mirrored_views(views: Sequence[dict]) -> list[dict]:
    """Fill mirrorable empty bins from their partner. Never overwrites a real
    capture, and never invents ``up``/``down``."""
    have = {v["bin"] for v in views}
    out = list(views)
    for source in list(views):
        target = MIRROR_PAIRS.get(source["bin"])
        if target is None or target in have:
            continue
        mirrored = mirror_view(source, target)
        if mirrored is None:
            continue
        out.append(mirrored)
        have.add(target)
    return sorted(
        out, key=lambda v: BINS.index(v["bin"]) if v["bin"] in BINS else len(BINS)
    )


def landmark_asymmetry(kps: np.ndarray) -> float | None:
    """How lopsided a face is, 0 (perfectly symmetric) to 1, or ``None``.

    The midline is the line through the eye midpoint and the mouth midpoint.
    Each paired landmark's signed distance from it should be equal and
    opposite; the residual, normalised by the pair's own span, is the
    asymmetry. Because rotation about the vertical axis foreshortens both
    sides of the pair by the same ``cos(yaw)`` under an orthographic camera,
    this ratio is close to yaw-invariant — which is why it can be measured at
    all on a face that is not perfectly square-on.
    """
    k = np.asarray(kps, dtype=np.float64).reshape(-1, 2)
    if k.shape[0] < 5:
        return None
    le, re, nose, ml, mr = k[0], k[1], k[2], k[3], k[4]
    eye_mid = (le + re) / 2.0
    mouth_mid = (ml + mr) / 2.0
    axis = mouth_mid - eye_mid
    length = float(np.linalg.norm(axis))
    if length < 1e-6:
        return None
    axis = axis / length
    normal = np.array([-axis[1], axis[0]])

    def side(p: np.ndarray) -> float:
        return float(np.dot(p - eye_mid, normal))

    parts: list[float] = []
    for a, b in ((le, re), (ml, mr)):
        sa, sb = side(a), side(b)
        span = abs(sa) + abs(sb)
        if span > 1e-6:
            parts.append(abs(sa + sb) / span)
    # The nose should sit on the midline; how far off it is, in eye-span units.
    eye_span = float(np.linalg.norm(re - le))
    if eye_span > 1e-6:
        parts.append(min(1.0, abs(side(nose)) / eye_span))
    if not parts:
        return None
    return float(np.clip(float(np.mean(parts)), 0.0, 1.0))


def symmetry_confidence(views: Sequence[dict]) -> dict:
    """How much a mirrored view can be trusted for *this* face.

    Measured on the most front-on real capture we hold: the more lopsided that
    face actually is, the less a mirror of one side tells us about the other.
    Reported, never assumed — and capped below 1.0, because bilateral symmetry
    is an approximation for every real face.
    """
    real = [
        v for v in views
        if not v.get("inferred") and v.get("landmarks") is not None
    ]
    if not real:
        return {
            "confidence": 0.0,
            "asymmetry": None,
            "measured_on": None,
            "reason": "no real capture to measure symmetry on",
        }
    best = min(real, key=lambda v: abs(float(v.get("yaw") or 0.0)))
    asym = landmark_asymmetry(best["landmarks"])
    yaw = abs(float(best.get("yaw") or 0.0))
    if asym is None:
        return {
            "confidence": 0.0,
            "asymmetry": None,
            "measured_on": best["bin"],
            "reason": "landmarks on the most front-on view were unusable",
        }
    # 2.2 maps the ~0.35 asymmetry of a markedly lopsided face onto a
    # confidence of ~0.2; a square-on symmetric face lands at the 0.95 cap.
    conf = float(np.clip(1.0 - 2.2 * asym, 0.05, 0.95))
    reason = (
        f"measured on {HUMAN_BIN_NAMES.get(best['bin'], best['bin'])} "
        f"({asym * 100:.0f}% left/right landmark asymmetry)"
    )
    if yaw > 25.0:
        # Off-angle measurement is noisier; say so and discount it.
        conf *= 0.8
        reason += f"; that view is {yaw:.0f}° off-centre, so the reading is rough"
    return {
        "confidence": round(conf, 3),
        "asymmetry": round(asym, 4),
        "measured_on": best["bin"],
        "reason": reason,
    }


# ===========================================================================
# fitting the generic head onto the measured landmarks
# ===========================================================================


def _umeyama(src: np.ndarray, dst: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    """Least-squares similarity transform ``dst ~= s * R @ src + t`` (Kabsch
    with scale). Returns ``(s, R, t)``."""
    src = np.asarray(src, dtype=np.float64)
    dst = np.asarray(dst, dtype=np.float64)
    mu_s, mu_d = src.mean(0), dst.mean(0)
    a, b = src - mu_s, dst - mu_d
    cov = (b.T @ a) / src.shape[0]
    u, s_vals, vt = np.linalg.svd(cov)
    d = np.eye(3)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        d[2, 2] = -1.0            # never allow a reflection
    rot = u @ d @ vt
    var = float((a ** 2).sum() / src.shape[0])
    scale = float((s_vals * np.diag(d)).sum() / var) if var > 1e-12 else 1.0
    return scale, rot, mu_d - scale * (rot @ mu_s)


def _rbf_warp(
    control: np.ndarray,
    displacement: np.ndarray,
    query: np.ndarray,
    *,
    sigma: float,
    smoothing: float,
) -> np.ndarray:
    """Gaussian radial-basis interpolation of a displacement field.

    A Gaussian kernel rather than a pure thin-plate spline on purpose: the TPS
    Green's function in 3D grows with distance, so five control points around
    the eyes and mouth would drag the back of the skull around by an amount
    nobody measured. The Gaussian decays to zero, so the displacement is local
    to where the evidence is and everything beyond it stays template — which
    is exactly what the provenance report then claims.
    """
    from scipy.linalg import solve
    from scipy.spatial.distance import cdist

    eps = 1.0 / (max(sigma, 1e-6) * math.sqrt(2.0))
    k = np.exp(-((cdist(control, control) * eps) ** 2))
    k += smoothing * np.eye(k.shape[0])
    weights = solve(k, displacement, assume_a="pos")
    kq = np.exp(-((cdist(query, control) * eps) ** 2))
    return kq @ weights


@dataclass
class HeadFit:
    """A fitted head plus everything needed to say how much of it is real."""

    vertices: np.ndarray
    normals: np.ndarray
    template: HeadTemplate
    mode: str
    anchor_residual_mean: float
    anchor_residual_max: float
    scale: float
    anisotropic: tuple[float, float, float]
    clamped: bool


def fit_head(
    template: HeadTemplate,
    targets: np.ndarray,
    *,
    mode: str,
    sigma: float = 0.75,
    smoothing: float = 0.01,
    aniso_limits: tuple[float, float] = (0.75, 1.35),
) -> HeadFit:
    """Warp the generic head so its anchors land on the measured landmarks.

    Three stages, coarse to fine, each one doing strictly less than the last:

    1. **Similarity** (Kabsch with scale) — orientation and overall size. This
       moves every vertex, including the back of the head, because the whole
       head really is that size and pointing that way.
    2. **Anisotropic scale** — one factor per axis about the centroid, so a
       narrow face gets a narrow head. Clamped to ``aniso_limits``: five
       landmarks cannot justify an extreme, and an unclamped solve on a bad
       triangulation produces a caricature.
    3. **Gaussian RBF displacement** — the residual at the five anchors,
       smoothly interpolated and decaying to nothing away from them.

    Nothing here invents detail: between and around the anchors the surface is
    the template's, moved by an interpolation of five measurements.
    """
    dst = np.asarray(targets, dtype=np.float64).reshape(-1, 3)
    src = template.anchor_points()
    if dst.shape != src.shape:
        raise ValueError(f"expected {src.shape} target points, got {dst.shape}")

    scale, rot, trans = _umeyama(src, dst)
    verts = (template.vertices @ rot.T) * scale + trans
    anchors = (src @ rot.T) * scale + trans

    centroid = dst.mean(0)
    p = anchors - centroid
    q = dst - centroid
    denom = (p * p).sum(axis=0)
    aniso = np.where(denom > 1e-9, (p * q).sum(axis=0) / np.where(denom > 1e-9, denom, 1.0), 1.0)
    clamped = bool(np.any(aniso < aniso_limits[0]) or np.any(aniso > aniso_limits[1]))
    aniso = np.clip(aniso, *aniso_limits)
    verts = (verts - centroid) * aniso + centroid
    anchors = (anchors - centroid) * aniso + centroid

    residual = dst - anchors
    verts = verts + _rbf_warp(
        anchors, residual, verts, sigma=sigma, smoothing=smoothing
    )
    fitted_anchors = np.array(
        [verts[template.anchors[n]] for n in ANCHOR_NAMES], dtype=np.float64
    )
    err = np.linalg.norm(fitted_anchors - dst, axis=1)
    return HeadFit(
        vertices=verts,
        normals=vertex_normals(verts, template.faces),
        template=template,
        mode=mode,
        anchor_residual_mean=float(err.mean()),
        anchor_residual_max=float(err.max()),
        scale=float(scale),
        anisotropic=(float(aniso[0]), float(aniso[1]), float(aniso[2])),
        clamped=clamped,
    )


def provenance_classes(mode: str) -> dict[str, str]:
    """Which provenance class every head region falls into, for this fit mode.

    ``measured``   the landmark regions, when real captures from two or more
                   distinct angles pinned them down in 3D.
    ``inferred``   regions the fit interpolates rather than measures, plus the
                   landmark regions themselves whenever the 3D positions
                   leaned on mirrored views or on a single frontal view.
    ``template``   everything else. The back of a head has never been in front
                   of a camera and this never claims otherwise.
    """
    classes: dict[str, str] = {}
    landmark_class = "measured" if mode == "multiview" else "inferred"
    for region in LANDMARK_REGIONS:
        classes[region] = landmark_class
    for region in ADJACENT_REGIONS:
        classes[region] = "inferred"
    return classes


def provenance_sentence(
    mode: str, summary: dict[str, list[str]], symmetry: dict, textured: float
) -> str:
    """One plain sentence a person can read without a glossary."""
    if mode == "multiview":
        head = (
            "The eyes, nose and mouth are placed from landmarks triangulated "
            "across real captures from different angles"
        )
    elif mode == "multiview_symmetric":
        head = (
            "The eyes, nose and mouth are placed from landmarks that needed a "
            "mirrored view to solve, so their 3D positions assume the face is "
            "left-right symmetric"
        )
    else:
        head = (
            "The eyes, nose and mouth are placed from a single straight-on "
            "capture, so their width and height are measured but their depth "
            "is generic"
        )
    inferred = summary.get("inferred") or []
    template = summary.get("template") or []
    parts = [head + "."]
    if inferred:
        parts.append(
            "The "
            + _english_list([REGION_LABELS.get(r, r) for r in inferred])
            + " are interpolated between those points, not measured."
        )
    if template:
        parts.append(
            "The "
            + _english_list([REGION_LABELS.get(r, r) for r in template])
            + " are generic head shape with no data behind them."
        )
    parts.append(f"About {textured * 100:.0f}% of the surface carries a real photograph.")
    if symmetry.get("confidence"):
        parts.append(
            f"Left/right symmetry confidence for this face is "
            f"{symmetry['confidence']:.2f} ({symmetry.get('reason')})."
        )
    parts.append(
        "This is a proportion-fitted generic head with a projected texture — "
        "not a scan and not a likeness."
    )
    return " ".join(parts)


def _english_list(items: Sequence[str]) -> str:
    items = list(items)
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]


# ===========================================================================
# projecting captures onto the fitted head
# ===========================================================================


def view_rotation(yaw_deg: float, pitch_deg: float) -> np.ndarray:
    """Model→camera rotation for a view, matching the triangulation's camera.

    :func:`triangulate_landmarks` models the image as ``x = X cos θ + Z sin θ``
    with ``y`` untouched, i.e. a rotation about the vertical axis; the same
    matrix has to be used here or the texture lands on the wrong part of the
    head. Pitch is a rotation about the horizontal axis with the opposite sign,
    because positive pitch means the face is tilted **up**, which moves the
    protruding nose *up* the image.
    """
    t = math.radians(float(yaw_deg))
    a = -math.radians(float(pitch_deg))
    ry = np.array([[math.cos(t), 0.0, math.sin(t)],
                   [0.0, 1.0, 0.0],
                   [-math.sin(t), 0.0, math.cos(t)]])
    rx = np.array([[1.0, 0.0, 0.0],
                   [0.0, math.cos(a), -math.sin(a)],
                   [0.0, math.sin(a), math.cos(a)]])
    return rx @ ry


def _similarity_2d(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """2x3 similarity (uniform scale + rotation + translation) mapping src→dst."""
    src = np.asarray(src, dtype=np.float64)
    dst = np.asarray(dst, dtype=np.float64)
    mu_s, mu_d = src.mean(0), dst.mean(0)
    a, b = src - mu_s, dst - mu_d
    cov = (b.T @ a) / src.shape[0]
    u, s_vals, vt = np.linalg.svd(cov)
    d = np.eye(2)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        d[1, 1] = -1.0
    rot = u @ d @ vt
    var = float((a ** 2).sum() / src.shape[0])
    scale = float((s_vals * np.diag(d)).sum() / var) if var > 1e-12 else 1.0
    m = np.zeros((2, 3))
    m[:, :2] = scale * rot
    m[:, 2] = mu_d - scale * (rot @ mu_s)
    return m


def project_view(
    points: np.ndarray, normals: np.ndarray, view: dict, anchors: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Project model points into one capture.

    Returns ``(pixels, facing)`` where ``pixels`` is (N, 2) image coordinates
    and ``facing`` is the camera-space Z of each normal — positive means the
    surface turns toward the camera, so it is a visibility test *and* a
    grazing-angle weight in one number.
    """
    rot = view_rotation(view.get("yaw") or 0.0, view.get("pitch") or 0.0)
    cam = points @ rot.T
    flat = np.stack([cam[:, 0], -cam[:, 1]], axis=1)
    anchor_cam = anchors @ rot.T
    anchor_flat = np.stack([anchor_cam[:, 0], -anchor_cam[:, 1]], axis=1)
    m = _similarity_2d(anchor_flat, np.asarray(view["landmarks"], dtype=np.float64))
    pixels = flat @ m[:, :2].T + m[:, 2]
    facing = (normals @ rot.T)[:, 2]
    return pixels, facing


def _sample_weights(
    points: np.ndarray, normals: np.ndarray, view: dict, anchors: np.ndarray,
    shape: tuple[int, int],
) -> tuple[np.ndarray, np.ndarray]:
    pixels, facing = project_view(points, normals, view, anchors)
    h, w = shape
    inside = (
        (pixels[:, 0] >= 0) & (pixels[:, 0] <= w - 1)
        & (pixels[:, 1] >= 0) & (pixels[:, 1] <= h - 1)
    )
    weight = np.clip(facing, 0.0, 1.0) ** 2
    weight *= float(view.get("quality") or 0.0) + 0.05
    if view.get("inferred"):
        weight *= MIRROR_WEIGHT
    weight = np.where(inside & (facing > 0.15), weight, 0.0)
    return pixels, weight


def bake_texture(
    fit: HeadFit, views: Sequence[dict], size: int = TEXTURE_SIZE
) -> tuple[np.ndarray, dict]:
    """Project every capture onto the fitted head and blend into a UV texture.

    The template's UVs come straight from its lat/lon grid, so a texel maps to
    a fractional grid coordinate and the 3D point behind it is a bilinear
    lookup — no rasteriser needed. Each view contributes where its surface
    faces the camera, weighted by ``facing²`` (grazing angles are unreliable)
    and by the view's quality score, halved again for mirrored views.

    Texels no capture ever saw are filled flat grey and counted, never
    extrapolated: an invented cheek is exactly the kind of thing this system
    must not do.
    """
    import cv2

    tmpl = fit.template
    grid_p = fit.vertices.reshape(tmpl.n_lat + 1, tmpl.n_lon + 1, 3)
    grid_n = fit.normals.reshape(tmpl.n_lat + 1, tmpl.n_lon + 1, 3)

    u = (np.arange(size, dtype=np.float64) + 0.5) / size
    v = (np.arange(size, dtype=np.float64) + 0.5) / size
    U, V = np.meshgrid(u, v)
    gj = np.clip(U * tmpl.n_lon, 0, tmpl.n_lon - 1e-6)
    gi = np.clip((1.0 - V) * tmpl.n_lat, 0, tmpl.n_lat - 1e-6)
    i0, j0 = gi.astype(int), gj.astype(int)
    fi, fj = (gi - i0)[..., None], (gj - j0)[..., None]

    def bilinear(grid: np.ndarray) -> np.ndarray:
        return (
            grid[i0, j0] * (1 - fi) * (1 - fj)
            + grid[i0, j0 + 1] * (1 - fi) * fj
            + grid[i0 + 1, j0] * fi * (1 - fj)
            + grid[i0 + 1, j0 + 1] * fi * fj
        )

    pts = bilinear(grid_p).reshape(-1, 3)
    nrm = bilinear(grid_n)
    nrm /= np.maximum(np.linalg.norm(nrm, axis=-1, keepdims=True), 1e-9)
    nrm = nrm.reshape(-1, 3)

    anchors = np.array(
        [fit.vertices[tmpl.anchors[n]] for n in ANCHOR_NAMES], dtype=np.float64
    )
    accum = np.zeros((size * size, 3), dtype=np.float64)
    total = np.zeros(size * size, dtype=np.float64)
    contributions: list[dict] = []

    for view in views:
        image = view.get("image")
        if image is None or view.get("landmarks") is None:
            continue
        pixels, weight = _sample_weights(
            pts, nrm, view, anchors, image.shape[:2]
        )
        covered = float((weight > 0).mean())
        contributions.append({
            "bin": view["bin"],
            "inferred": bool(view.get("inferred")),
            "source_bin": view.get("source_bin"),
            "surface_fraction": round(covered, 3),
        })
        if not np.any(weight > 0):
            continue
        map_x = pixels[:, 0].reshape(size, size).astype(np.float32)
        map_y = pixels[:, 1].reshape(size, size).astype(np.float32)
        sampled = cv2.remap(
            image, map_x, map_y, cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0),
        ).reshape(-1, 3).astype(np.float64)
        accum += sampled * weight[:, None]
        total += weight

    seen = total > 1e-6
    out = np.empty((size * size, 3), dtype=np.float64)
    out[:] = np.array(UNTEXTURED_BGR, dtype=np.float64)
    out[seen] = accum[seen] / total[seen, None]
    texture = np.clip(out, 0, 255).astype(np.uint8).reshape(size, size, 3)

    # Per-vertex coverage, so the report can talk in regions rather than texels.
    vertex_total = np.zeros(fit.vertices.shape[0], dtype=np.float64)
    for view in views:
        image = view.get("image")
        if image is None or view.get("landmarks") is None:
            continue
        _px, weight = _sample_weights(
            fit.vertices, fit.normals, view, anchors, image.shape[:2]
        )
        vertex_total += weight

    return texture, {
        "size": size,
        "textured_fraction": round(float(seen.mean()), 3),
        "vertex_textured": vertex_total > 1e-6,
        "contributions": contributions,
    }


def region_texture_coverage(
    template: HeadTemplate, vertex_textured: np.ndarray
) -> dict[str, float]:
    """Fraction of each region's vertices that any capture actually reached."""
    regions = np.array(template.regions)
    out: dict[str, float] = {}
    for name in sorted(set(template.regions)):
        mask = regions == name
        if mask.any():
            out[name] = round(float(vertex_textured[mask].mean()), 3)
    return out


def build_atlas(views: Sequence[dict], cols: int = ATLAS_COLS) -> np.ndarray | None:
    """Tile aligned crops into a labelled grid image.

    Mirrored tiles are labelled with the bin they were mirrored *from*, so the
    atlas can never be mistaken for seven real captures.
    """
    import cv2

    tiles = [
        (
            f"{v['bin']} <- mirrored {v['source_bin']}"
            if v.get("inferred") else v["bin"],
            v["aligned"],
        )
        for v in views if v.get("aligned") is not None
    ]
    if not tiles:
        return None
    cols = max(1, min(cols, len(tiles)))
    rows = int(math.ceil(len(tiles) / cols))
    cell = ALIGNED_SIZE
    label_h = 18
    canvas = np.full(
        ((cell + label_h) * rows, cell * cols, 3), 24, dtype=np.uint8
    )
    for i, (name, img) in enumerate(tiles):
        r, c = divmod(i, cols)
        y0 = r * (cell + label_h)
        x0 = c * cell
        resized = cv2.resize(img, (cell, cell))
        canvas[y0:y0 + cell, x0:x0 + cell] = resized
        # Shrink the label rather than let a mirrored tile's longer caption
        # run off the edge of its cell.
        scale = 0.42 if len(name) <= 12 else 0.30
        cv2.putText(
            canvas, name, (x0 + 4, y0 + cell + 13),
            cv2.FONT_HERSHEY_SIMPLEX, scale, (235, 235, 235), 1, cv2.LINE_AA,
        )
    return canvas


# ===========================================================================
# change detection
# ===========================================================================


def built_from(rows: Sequence[dict]) -> dict[str, dict]:
    """The per-bin snapshot a build was made from: id, path and quality.

    Kept as a snapshot rather than re-derived, so a run of tiny quality
    improvements accumulates against the version that was actually built
    instead of resetting the comparison every time.
    """
    out: dict[str, dict] = {}
    for r in rows:
        b = r.get("bin")
        if not b:
            continue
        out[str(b)] = {
            "id": r.get("id"),
            "path": r.get("capture_path"),
            "quality": round(float(r.get("quality") or 0.0), 6),
        }
    return out


def views_signature(rows: Sequence[dict]) -> str:
    """Content hash of the views a model would be built from.

    Includes the code versions, so a change to the template or the fitting
    maths invalidates every stored model instead of leaving stale geometry
    that no longer matches what the current code would produce.
    """
    payload = json.dumps(
        {
            "model": MODEL_VERSION,
            "template": TEMPLATE_VERSION,
            "views": built_from(rows),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _storable(result: dict) -> dict:
    """The parts of a build worth keeping in the DB.

    ``coverage`` and ``ingest`` are dropped: both are cheap to recompute and
    both go stale the moment another capture lands, and a stale coverage
    report presented as current is precisely the sort of quiet lie this
    module exists to avoid.
    """
    return {k: v for k, v in result.items() if k not in ("coverage", "ingest")}


# ===========================================================================
# builder
# ===========================================================================


class FaceModelBuilder:
    """Turns a person's captures into a pose-binned record and a fitted head."""

    def __init__(
        self,
        repo,
        store,
        *,
        faces_dir: Path | str | None = None,
        captures_dir: Path | str | None = None,
        model_dir: Path | str | None = None,
        face_app: Any | None = None,
    ) -> None:
        self.repo = repo
        self.store = store
        self._faces_dir = Path(faces_dir) if faces_dir else None
        self._captures_dir = Path(captures_dir) if captures_dir else None
        # Accepted and ignored. It used to point at a licensed 3DMM basis;
        # the head template is generated in code now, so there is nothing to
        # find on disk. Kept so existing callers do not break.
        self._model_dir = Path(model_dir) if model_dir else None
        self._app = face_app
        self._app_error: str | None = None
        self._app_tried = face_app is not None

    # -- paths ----------------------------------------------------------

    def faces_dir(self) -> Path:
        if self._faces_dir is not None:
            return self._faces_dir
        from ..config import get_settings

        return get_settings().abs_path("data/faces")

    def captures_dir(self) -> Path:
        if self._captures_dir is not None:
            return self._captures_dir
        from ..config import get_settings

        s = get_settings()
        return s.abs_path(s.captures_dir)

    # -- InsightFace ----------------------------------------------------

    def _get_app(self):
        if self._app_tried:
            return self._app
        self._app_tried = True
        try:
            from ..vision.face_lite import get_face_matcher

            matcher = get_face_matcher()
        except Exception as exc:  # noqa: BLE001 - surfaced via _app_error
            self._app_error = f"{type(exc).__name__}: {exc}"
            log.warning("face matcher unavailable: %s", self._app_error)
            return None
        if matcher is None:
            self._app_error = "no face matcher available (InsightFace not installed)"
            return None
        app = getattr(matcher, "_app", None)
        if app is None:
            self._app_error = (
                f"face matcher {type(matcher).__name__} does not expose an "
                "InsightFace app with 5-point landmarks"
            )
            return None
        self._app = app
        return app

    def capability(self) -> dict:
        app = self._get_app()
        if app is None:
            return {
                "available": False,
                "reason": self._app_error,
                "hint": "pip install insightface onnxruntime",
            }
        return {"available": True, "reason": None, "hint": None}

    # -- capture discovery ----------------------------------------------

    def _resolve(self, path: str) -> Path | None:
        p = Path(path)
        if p.exists():
            return p
        root = self.captures_dir()
        cand = list(root.glob(f"*/{p.name}"))
        if cand:
            return cand[0]
        cand = list(root.glob(p.name))
        return cand[0] if cand else None

    # -- analysis (sync, executor-safe) ---------------------------------

    def analyse_captures(self, paths: Sequence[str]) -> dict:
        """Detect + pose-bin every capture. **Synchronous** — run in an executor.

        Returns ``{available, views, skipped, reason, hint}``. ``views`` holds
        the single best candidate per bin.
        """
        app = self._get_app()
        if app is None:
            return {
                "available": False, "views": [], "skipped": [],
                "reason": self._app_error,
                "hint": "pip install insightface onnxruntime",
            }
        import cv2

        best: dict[str, ViewCandidate] = {}
        skipped: list[dict] = []
        for raw in paths:
            resolved = self._resolve(raw)
            if resolved is None:
                skipped.append({"path": raw, "reason": "file not found"})
                continue
            img = cv2.imread(str(resolved))
            if img is None:
                skipped.append({"path": str(resolved), "reason": "unreadable image"})
                continue
            try:
                faces = app.get(img)
            except Exception as exc:  # noqa: BLE001 - reported per-file
                skipped.append({"path": str(resolved), "reason": f"detect failed: {exc}"})
                continue
            if not faces:
                skipped.append({"path": str(resolved), "reason": "no face detected"})
                continue
            faces.sort(
                key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]),
                reverse=True,
            )
            face = faces[0]
            kps = getattr(face, "kps", None)
            if kps is None:
                skipped.append({"path": str(resolved), "reason": "no 5-point landmarks"})
                continue
            kps = np.asarray(kps, dtype=np.float32).reshape(-1, 2)
            pose = getattr(face, "pose", None)
            if pose is not None and len(pose) >= 3:
                # InsightFace's own pose when the 3D-landmark module is loaded:
                # (pitch, yaw, roll) in degrees.
                pitch, yaw, roll = (float(pose[0]), float(pose[1]), float(pose[2]))
                pose_src = "insightface.pose"
            else:
                yaw, pitch, roll = estimate_pose(kps)
                pose_src = "5-point geometry (approximate, ±10°)"
            bin_name = bin_for_pose(yaw, pitch)
            q, detail = view_quality(
                img, face.bbox, float(getattr(face, "det_score", 0.5) or 0.0), kps
            )
            detail["pose_source"] = pose_src
            cand = ViewCandidate(
                path=str(resolved), bin=bin_name, yaw=yaw, pitch=pitch, roll=roll,
                quality=q, landmarks=kps, aligned=align_face(img, kps), detail=detail,
            )
            prev = best.get(bin_name)
            if prev is None or cand.quality > prev.quality:
                best[bin_name] = cand
        return {
            "available": True,
            "views": [best[b] for b in BINS if b in best],
            "skipped": skipped,
            "reason": None,
            "hint": None,
        }

    # -- async orchestration --------------------------------------------

    async def ingest(self, person_id: str, limit: int = 60) -> dict:
        """Scan a person's captures and record the best view per pose bin."""
        shots = await self.repo.screenshots_full(person_id, limit=limit)
        paths = [s["path"] for s in shots]
        if not paths:
            return {
                "available": True, "person_id": person_id, "stored": 0,
                "views": [], "skipped": [],
                "reason": "this person has no active captures yet",
            }
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, self.analyse_captures, paths)
        if not result["available"]:
            return {"person_id": person_id, "stored": 0, **result}
        stored = 0
        views_out: list[dict] = []
        for v in result["views"]:
            _rid, replaced = await self.store.upsert_face_view(
                person_id=person_id, capture_path=v.path, bin_name=v.bin,
                yaw=v.yaw, pitch=v.pitch, roll=v.roll, quality=v.quality,
            )
            stored += int(replaced)
            views_out.append(
                {
                    "bin": v.bin, "path": v.path, "yaw": round(v.yaw, 1),
                    "pitch": round(v.pitch, 1), "roll": round(v.roll, 1),
                    "quality": round(v.quality, 3), "stored": replaced,
                    "detail": v.detail,
                }
            )
        return {
            "available": True,
            "person_id": person_id,
            "stored": stored,
            "views": views_out,
            "skipped": result["skipped"],
            "captures_scanned": len(paths),
            "reason": None,
        }

    async def coverage(self, person_id: str) -> dict:
        """Which pose bins are filled, which are missing, and what to do next."""
        rows = await self.store.face_views_for(person_id)
        have = {r["bin"]: r for r in rows if r.get("bin")}
        filled = [b for b in BINS if b in have]
        missing = [b for b in BINS if b not in have]
        core_missing = [b for b in CORE_BINS if b not in have]
        score = len(filled) / float(len(BINS))
        if not filled:
            need = (
                "No usable face views yet — capture a straight-on view first."
            )
        elif core_missing:
            need = "Still need " + ", ".join(
                HUMAN_BIN_NAMES[b] for b in core_missing
            ) + "."
        elif missing:
            need = "Optional angles still missing: " + ", ".join(
                HUMAN_BIN_NAMES[b] for b in missing
            ) + "."
        else:
            need = "All pose bins are covered."
        return {
            "person_id": person_id,
            "bins": list(BINS),
            "filled": filled,
            "missing": missing,
            "core_bins": list(CORE_BINS),
            "core_missing": core_missing,
            "completeness": round(score, 3),
            "reconstruction_ready": not core_missing,
            "needed": need,
            "views": [
                {"bin": r["bin"], "quality": r["quality"], "yaw": r["yaw"],
                 "pitch": r["pitch"], "ts": r["ts"], "path": r["capture_path"]}
                for r in rows
            ],
            "view_count": len(rows),
        }

    # -- build ----------------------------------------------------------

    async def build(self, person_id: str, *, reingest: bool = True) -> dict:
        """Produce the atlas, the 3D landmark set and the fitted head GLB.

        Set ``reingest=False`` to build purely from the stored ``face_views``
        rows without rescanning captures.
        """
        ingest_report: dict | None = None
        if reingest:
            ingest_report = await self.ingest(person_id)
            if not ingest_report.get("available", True):
                return {
                    "person_id": person_id, "available": False,
                    "reason": ingest_report.get("reason"),
                    "hint": ingest_report.get("hint"),
                    "mesh_available": False,
                    "mesh_reason": "face analysis unavailable",
                }
        cov = await self.coverage(person_id)
        rows = await self.store.face_views_for(person_id)
        if not rows:
            return {
                "person_id": person_id,
                "available": False,
                "reason": "no face views stored for this person",
                "hint": "capture some images of them first",
                "coverage": cov,
                "ingest": ingest_report,
                "mesh_available": False,
                "mesh_reason": "no input views",
            }
        out_dir = self.faces_dir() / person_id
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None, self._build_sync, person_id, rows, out_dir
        )
        result["coverage"] = cov
        result["ingest"] = ingest_report
        await self._remember(person_id, rows, result)
        return result

    # -- sync build (executor) ------------------------------------------

    def _load_views(self, rows: list[dict]) -> tuple[list[dict], list[dict]]:
        """Re-read and re-detect every stored view. Returns (views, problems)."""
        import cv2

        app = self._get_app()
        views: list[dict] = []
        problems: list[dict] = []
        # face_views_for() returns bins alphabetically; lay the atlas out in
        # pose order instead so `frontal` leads and the profiles bookend it.
        rows = sorted(
            rows,
            key=lambda r: BINS.index(r["bin"]) if r.get("bin") in BINS else len(BINS),
        )
        for r in rows:
            p = self._resolve(r["capture_path"])
            if p is None:
                problems.append({"path": r["capture_path"], "reason": "file missing"})
                continue
            img = cv2.imread(str(p))
            if img is None:
                problems.append({"path": str(p), "reason": "unreadable image"})
                continue
            try:
                faces = app.get(img)
            except Exception as exc:  # noqa: BLE001 - reported per-file
                problems.append({"path": str(p), "reason": f"detect failed: {exc}"})
                continue
            if not faces:
                problems.append({"path": str(p), "reason": "no face on re-detect"})
                continue
            faces.sort(
                key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]),
                reverse=True,
            )
            face = faces[0]
            kps = np.asarray(face.kps, dtype=np.float32).reshape(-1, 2)
            views.append(
                {
                    "bin": r["bin"],
                    "view_id": r.get("id"),
                    "path": str(p),
                    "yaw": float(r["yaw"] if r["yaw"] is not None else estimate_pose(kps)[0]),
                    "pitch": float(r["pitch"] or 0.0),
                    "roll": float(r["roll"] or 0.0),
                    "quality": float(r["quality"] or 0.0),
                    "landmarks": kps,
                    "aligned": align_face(img, kps),
                    "image": img,
                    "inferred": False,
                    "source_bin": None,
                }
            )
        return views, problems

    def _build_sync(self, person_id: str, rows: list[dict], out_dir: Path) -> dict:
        import cv2

        app = self._get_app()
        if app is None:
            return {
                "person_id": person_id, "available": False,
                "reason": self._app_error,
                "hint": "pip install insightface onnxruntime",
                "mesh_available": False,
                "mesh_reason": "face analysis unavailable",
            }
        views, problems = self._load_views(rows)
        if not views:
            return {
                "person_id": person_id, "available": False,
                "reason": "none of the stored views could be re-read",
                "problems": problems,
                "mesh_available": False,
                "mesh_reason": "no usable input views",
            }

        real_views = list(views)
        all_views = add_mirrored_views(views)
        mirrored = [v for v in all_views if v.get("inferred")]
        symmetry = symmetry_confidence(real_views)

        out_dir.mkdir(parents=True, exist_ok=True)
        atlas = build_atlas(all_views)
        atlas_path: str | None = None
        if atlas is not None:
            atlas_file = out_dir / "atlas.png"
            if cv2.imwrite(str(atlas_file), atlas):
                atlas_path = str(atlas_file)
            else:
                problems.append(
                    {"path": str(atlas_file), "reason": "cv2.imwrite failed"}
                )

        # Geometry from real captures wherever possible. A mirrored view adds
        # no information about a face we can already measure — it only forces
        # symmetry onto it — so it is a fallback, not an input.
        points = triangulate_landmarks(real_views)
        mode = "multiview"
        if not points.get("available") and mirrored:
            symmetric = triangulate_landmarks(all_views)
            if symmetric.get("available"):
                points, mode = symmetric, "multiview_symmetric"
        mesh = self._fit_head(
            person_id, points, real_views, all_views, out_dir, mode, symmetry
        )

        result = {
            "person_id": person_id,
            "available": True,
            "reason": None,
            "generated_at": time.time(),
            "output_dir": str(out_dir),
            "atlas_path": atlas_path,
            "atlas_tiles": [
                v["bin"] for v in all_views if v.get("aligned") is not None
            ],
            "aligned_to": "ArcFace canonical 5-point frame",
            "point_set": points,
            "symmetry": symmetry,
            "views_used": [
                {
                    "bin": v["bin"], "yaw": round(v["yaw"], 1),
                    "quality": round(v["quality"], 3), "path": v["path"],
                    "inferred": bool(v.get("inferred")),
                    "source_bin": v.get("source_bin"),
                }
                for v in all_views
            ],
            "mirrored_bins": [
                {"bin": v["bin"], "source_bin": v["source_bin"]} for v in mirrored
            ],
            "problems": problems,
            **mesh,
        }
        # Loaded frames are large; do not let them escape the executor.
        for v in all_views:
            v.pop("image", None)
        return result

    # -- head fitting ---------------------------------------------------

    def _frontal_targets(self, views: Sequence[dict]) -> tuple[np.ndarray | None, str]:
        """Landmark targets from one near-frontal view: X and Y measured, Z
        taken from the template. Half a measurement, reported as such."""
        candidates = [
            v for v in views
            if not v.get("inferred") and v.get("landmarks") is not None
        ]
        if not candidates:
            return None, "no real view with landmarks"
        best = min(candidates, key=lambda v: abs(float(v.get("yaw") or 0.0)))
        yaw = abs(float(best.get("yaw") or 0.0))
        if yaw > 25.0:
            return None, (
                f"the most front-on capture is {yaw:.0f}° off-centre, which is "
                "too oblique to read width and height from"
            )
        k = np.asarray(best["landmarks"], dtype=np.float64).reshape(-1, 2)[:5]
        eye_mid = (k[0] + k[1]) / 2.0
        mouth_mid = (k[3] + k[4]) / 2.0
        scale = abs(float(mouth_mid[1] - eye_mid[1]))
        if scale < 1e-6:
            return None, "the frontal view's landmarks are degenerate"
        norm = (k - eye_mid) / scale
        tmpl = get_head_template()
        targets = tmpl.anchor_points().copy()
        targets[:, 0] = norm[:, 0]
        targets[:, 1] = -norm[:, 1]
        return targets, best["bin"]

    def _fit_head(
        self,
        person_id: str,
        points: dict,
        real_views: Sequence[dict],
        all_views: Sequence[dict],
        out_dir: Path,
        mode: str,
        symmetry: dict,
    ) -> dict:
        """Fit the generic head, texture it, write the GLB, report provenance."""
        import cv2

        targets: np.ndarray | None = None
        depth_source = "measured"
        if points.get("available"):
            by_name = {p["name"]: p["xyz"] for p in points["points"]}
            try:
                targets = np.array(
                    [by_name[n] for n in LANDMARK_NAMES], dtype=np.float64
                )
            except KeyError as exc:
                return {
                    "mesh_available": False,
                    "mesh_reason": f"triangulation is missing landmark {exc}",
                }
        else:
            targets, source = self._frontal_targets(real_views)
            if targets is None:
                return {
                    "mesh_available": False,
                    "mesh_reason": (
                        "not enough of this face has been captured to fit a head: "
                        f"{points.get('reason')}, and {source}"
                    ),
                    "mesh_hint": (
                        "capture a straight-on view plus one from each side; two "
                        "angles at least 15° apart are needed for 3D"
                    ),
                }
            mode = "frontal_2d"
            depth_source = "template"

        tmpl = get_head_template()
        try:
            fit = fit_head(tmpl, targets, mode=mode)
            texture, tex_report = bake_texture(fit, all_views)
        except Exception as exc:  # noqa: BLE001 - surfaced, never hidden
            log.warning("head fit failed for %s: %s", person_id, exc)
            return {
                "mesh_available": False,
                "mesh_reason": f"head fit failed: {type(exc).__name__}: {exc}",
            }

        classes = provenance_classes(mode)
        summary = summarise_regions(tmpl.regions, classes)
        codes = region_provenance_codes(tmpl.regions, classes)
        ok, png = cv2.imencode(".png", texture)
        texture_png = png.tobytes() if ok else None
        if not ok:
            log.warning("texture PNG encode failed for %s", person_id)

        glb_path = out_dir / "head.glb"
        extras = {
            "generator": "AEGIS face3d",
            "model_version": MODEL_VERSION,
            "template_version": TEMPLATE_VERSION,
            "units": "eye-to-mouth distances",
            "fit_mode": mode,
            "provenance": {
                "codes": {"0": "template", "1": "inferred", "2": "measured"},
                "regions": classes,
            },
            "caveat": (
                "A generic head warped onto five measured landmarks, with the "
                "captures projected onto it. Not a scan, not a likeness."
            ),
        }
        try:
            size = write_glb(
                glb_path,
                vertices=fit.vertices,
                faces=tmpl.faces,
                uv=tmpl.uv,
                normals=fit.normals,
                provenance=codes,
                texture_png=texture_png,
                name=f"head_{person_id}",
                extras=extras,
            )
        except Exception as exc:  # noqa: BLE001 - surfaced, never hidden
            log.warning("GLB export failed for %s: %s", person_id, exc)
            return {
                "mesh_available": False,
                "mesh_reason": f"GLB export failed: {type(exc).__name__}: {exc}",
            }

        textured = float(tex_report["textured_fraction"])
        coverage = region_texture_coverage(tmpl, tex_report["vertex_textured"])
        return {
            "mesh_available": True,
            "mesh_reason": None,
            "mesh_path": str(glb_path),
            "mesh_bytes": int(size),
            "mesh_format": "glb",
            "mesh_vertices": tmpl.vertex_count,
            "mesh_triangles": tmpl.triangle_count,
            "mesh_units": "eye-to-mouth distances (eye midpoint at the origin)",
            "fit_mode": mode,
            "fit": {
                "mode": mode,
                "depth_source": depth_source,
                "scale": round(fit.scale, 4),
                "anisotropic_scale": [round(v, 4) for v in fit.anisotropic],
                "anisotropic_clamped": fit.clamped,
                "anchor_residual_mean": round(fit.anchor_residual_mean, 5),
                "anchor_residual_max": round(fit.anchor_residual_max, 5),
                "method": (
                    "Kabsch similarity, then a clamped per-axis scale, then a "
                    "Gaussian RBF displacement over the 5 landmark anchors"
                ),
            },
            "provenance": {
                "regions": classes,
                "summary": summary,
                "region_labels": {
                    r: REGION_LABELS.get(r, r) for r in tmpl.regions
                },
                "vertex_share": {
                    cls: round(
                        float(np.mean([
                            classes.get(r, "template") == cls for r in tmpl.regions
                        ])), 3
                    )
                    for cls in ("measured", "inferred", "template")
                },
                "texture_coverage": coverage,
                "textured_fraction": round(textured, 3),
                "contributions": tex_report["contributions"],
                "sentence": provenance_sentence(mode, summary, symmetry, textured),
            },
            "mesh_caveat": (
                "Proportion-fitted generic head with a projected photographic "
                "texture. The measured part is the placement of five landmarks; "
                "everything else is template geometry or interpolation."
            ),
        }

    # ==================== automatic refresh ============================

    async def _remember(self, person_id: str, rows: list[dict], result: dict) -> None:
        """Record what this build was made from, so the next call can tell
        whether anything has actually changed."""
        try:
            await self.store.save_face_model(
                person_id=person_id,
                content_hash=views_signature(rows),
                built_from=built_from(rows),
                view_ids=[r.get("id") for r in rows if r.get("id") is not None],
                glb_path=result.get("mesh_path"),
                model=_storable(result),
            )
        except Exception as exc:  # noqa: BLE001 - a cache miss, not a failure
            log.warning("could not record the face model state: %s", exc)

    async def stored_model(self, person_id: str) -> dict | None:
        """The last built model for this person, or ``None``."""
        try:
            state = await self.store.get_face_model(person_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not read the stored face model: %s", exc)
            return None
        if not state or not state.get("model"):
            return None
        model = dict(state["model"])
        model["last_built"] = state.get("last_built")
        model["built_from_view_ids"] = state.get("view_ids") or []
        model["content_hash"] = state.get("content_hash")
        return model

    async def maybe_refresh(
        self,
        person_id: str,
        *,
        cooldown: float = REFRESH_COOLDOWN_S,
        force: bool = False,
        scan_limit: int = 24,
    ) -> dict:
        """Rebuild the model if — and only if — a new capture would change it.

        Cheap to call from the capture path. The order matters:

        1. A per-person cooldown, recorded *before* any work, so a build that
           dies mid-way cannot turn into a hot loop.
        2. An ingest pass, which is what actually notices a new angle.
        3. A comparison against what the stored model was built from: a bin
           that was empty and now is not, or a view that improved by at least
           :data:`QUALITY_MARGIN`. A content hash catches "nothing moved at
           all" without needing to reason about it.

        Returns ``{refreshed, reason}`` and never raises — the caller is the
        camera pipeline.
        """
        now = time.time()
        try:
            state = await self.store.get_face_model(person_id)
        except Exception as exc:  # noqa: BLE001
            return {"refreshed": False, "reason": f"model state unreadable: {exc}",
                    "person_id": person_id}
        last_attempt = float((state or {}).get("last_attempt") or 0.0)
        if not force and now - last_attempt < cooldown:
            wait = int(cooldown - (now - last_attempt))
            return {
                "refreshed": False, "person_id": person_id,
                "reason": f"checked {int(now - last_attempt)}s ago; next check in {wait}s",
            }
        try:
            await self.store.touch_face_model_attempt(person_id, now)
        except Exception as exc:  # noqa: BLE001
            return {"refreshed": False, "reason": f"model state unwritable: {exc}",
                    "person_id": person_id}

        ingest = await self.ingest(person_id, limit=scan_limit)
        if not ingest.get("available", True):
            return {"refreshed": False, "person_id": person_id,
                    "reason": ingest.get("reason") or "face analysis unavailable"}

        rows = await self.store.face_views_for(person_id)
        if not rows:
            return {"refreshed": False, "person_id": person_id,
                    "reason": "no usable face views yet"}

        baseline = (state or {}).get("built_from") or {}
        signature = views_signature(rows)
        glb = (state or {}).get("glb_path")
        glb_missing = bool(glb) and not Path(glb).exists()

        if state is None or not state.get("last_built"):
            reason = "no model has been built for this person yet"
        elif glb_missing:
            reason = "the stored mesh file is gone"
        elif signature == state.get("content_hash"):
            return {"refreshed": False, "person_id": person_id,
                    "reason": "the stored model already reflects every view we hold"}
        else:
            current = built_from(rows)
            new_bins = sorted(set(current) - set(baseline))
            improved = sorted(
                b for b, v in current.items()
                if b in baseline
                and v["quality"] - float(baseline[b].get("quality") or 0.0)
                >= QUALITY_MARGIN
            )
            if not new_bins and not improved:
                return {
                    "refreshed": False, "person_id": person_id,
                    "reason": (
                        "the stored views changed but none by enough to change "
                        f"the model (needs a new angle or a {QUALITY_MARGIN:+.2f} "
                        "quality gain)"
                    ),
                }
            bits = []
            if new_bins:
                bits.append("new " + ", ".join(new_bins))
            if improved:
                bits.append("better " + ", ".join(improved))
            reason = "; ".join(bits)

        result = await self.build(person_id, reingest=False)
        return {
            "refreshed": bool(result.get("available")),
            "person_id": person_id,
            "reason": reason,
            "mesh_available": bool(result.get("mesh_available")),
            "mesh_reason": result.get("mesh_reason"),
        }


def capability() -> dict:
    """``{available, reason, hint}`` for the face3d subsystem."""
    try:
        import cv2  # noqa: F401
    except ImportError as exc:
        return {
            "available": False,
            "reason": f"opencv missing ({exc})",
            "hint": "pip install opencv-python-headless",
        }
    try:
        import insightface  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError as exc:
        return {
            "available": False,
            "reason": f"insightface/onnxruntime missing ({exc})",
            "hint": "pip install insightface onnxruntime",
        }
    return {"available": True, "reason": None, "hint": None}
