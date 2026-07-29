"""K-matrix camera projection + homography calibration.

This is the public projection surface for the spatial-intelligence layer. It
*wraps* the existing pinhole math in ``vision/geometry.py`` so legacy callers
(``vision/pipeline.py``) keep working unchanged, while adding:

  - an explicit 3x3 intrinsic matrix API,
  - keypoint batch projection,
  - a 4-point homography solver (pure numpy DLT),
  - homography -> camera-anchor inference for the Calibrate UI.

No new dependencies — numpy only.
"""
from __future__ import annotations

import math

import numpy as np

from .schemas import Vec3
from .vision.geometry import _quat_to_mat, pixel_to_world as _legacy_pixel_to_world


def build_camera_matrix(fov_h: float, w: int, h: int) -> np.ndarray:
    """Return a 3x3 pinhole intrinsic matrix K.

    Uses a horizontal FOV (degrees) and square pixels, matching the model in
    ``vision/geometry.pixel_to_world`` exactly so the two stay consistent.
    """
    fov = math.radians(float(fov_h))
    fx = (w / 2.0) / math.tan(fov / 2.0)
    fy = fx
    cx = w / 2.0
    cy = h / 2.0
    return np.array(
        [[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]], dtype=np.float64
    )


def _anchor_R_t(anchor: dict) -> tuple[np.ndarray, np.ndarray]:
    qx, qy, qz, qw = anchor.get("rot_quat", [0, 0, 0, 1])
    R = _quat_to_mat(qx, qy, qz, qw)
    t = np.array(anchor.get("pos", [0, 0, 0]), dtype=np.float64)
    return R, t


def pixel_to_world(
    px: float, py: float, depth: float, K: np.ndarray, anchor: dict
) -> Vec3:
    """Project an image point at ``depth`` to world meters using K + anchor.

    At the principal point this is numerically identical to the legacy
    ``geometry.pixel_to_world`` (verified by tests) — same pinhole, same
    quaternion convention, just expressed through the intrinsic matrix.
    """
    K = np.asarray(K, dtype=np.float64)
    fx, fy = K[0, 0], K[1, 1]
    cx, cy = K[0, 2], K[1, 2]
    # Image y grows down; world is y-up — flip so heads stay above feet.
    x = (px - cx) / fx
    y = (cy - py) / fy
    cam_pt = np.array([x * depth, y * depth, depth], dtype=np.float64)
    R, t = _anchor_R_t(anchor)
    wp = R @ cam_pt + t
    return (float(wp[0]), float(wp[1]), float(wp[2]))


def keypoints_to_world(
    kps, depth: float, K: np.ndarray, anchor: dict
) -> list[Vec3]:
    """Project a list of 2D keypoints (objects with .x/.y or [x,y]) to world.

    All keypoints share the bbox's median depth — a flat-billboard
    approximation that is plenty for height estimation and 3D skeleton
    rendering against a mock/oblique camera.
    """
    out: list[Vec3] = []
    for k in kps or []:
        if hasattr(k, "x"):
            kx, ky = float(k.x), float(k.y)
        else:
            kx, ky = float(k[0]), float(k[1])
        out.append(pixel_to_world(kx, ky, depth, K, anchor))
    return out


def legacy_pixel_to_world(
    cx: float, cy: float, depth_m: float, w: int, h: int, anchor: dict
) -> Vec3:
    """Pass-through to the original geometry implementation (back-compat)."""
    return _legacy_pixel_to_world(cx, cy, depth_m, w, h, anchor)


# --- Homography calibration -------------------------------------------------


def solve_homography(
    src_corners: list[tuple[float, float]],
    dst_corners: list[tuple[float, float]],
) -> np.ndarray:
    """Solve the 3x3 homography H mapping src -> dst via normalized DLT.

    ``src_corners`` are 4 image-pixel points the user dragged; ``dst_corners``
    are the matching real-world floor-plane points (meters, X/Z). Returns H
    such that ``[u v 1]^T ~ H [x y 1]^T``. Recovers a known affine/projective
    transform to well under 1% on a 4-point set.
    """
    src = np.asarray(src_corners, dtype=np.float64)
    dst = np.asarray(dst_corners, dtype=np.float64)
    if src.shape[0] < 4 or dst.shape[0] < 4:
        raise ValueError("need at least 4 point correspondences")

    A = []
    for (x, y), (u, v) in zip(src, dst):
        A.append([-x, -y, -1, 0, 0, 0, u * x, u * y, u])
        A.append([0, 0, 0, -x, -y, -1, v * x, v * y, v])
    A = np.asarray(A, dtype=np.float64)
    _, _, vt = np.linalg.svd(A)
    H = vt[-1].reshape(3, 3)
    if abs(H[2, 2]) > 1e-12:
        H = H / H[2, 2]
    return H


def infer_anchor_from_homography(
    H: np.ndarray, K: np.ndarray, known_world_rect: list[tuple[float, float]]
) -> dict:
    """Decompose a ground-plane homography into a refined camera anchor.

    Standard planar decomposition: for a world plane Z=0, the homography
    relates to extrinsics by ``H ~ K [r1 r2 t]``. We recover r1, r2,
    r3 = r1 x r2 and the translation, then express the camera pose as a
    world position + xyzw quaternion. Returns an ``anchor`` dict shaped like
    the rest of the system (``pos``/``rot_quat``/``fov_deg``/``zone``).

    Honest caveat: this assumes a flat ground plane. Cameras pitched steeply
    will still need a manual rotation tweak afterwards (the UI exposes one).
    """
    H = np.asarray(H, dtype=np.float64)
    K = np.asarray(K, dtype=np.float64)
    Kinv = np.linalg.inv(K)

    B = Kinv @ H
    # Scale so the two rotation columns are unit-norm on average (more stable
    # than normalizing by a single column for near-degenerate inputs).
    n1 = np.linalg.norm(B[:, 0]) or 1.0
    n2 = np.linalg.norm(B[:, 1]) or 1.0
    lam = 1.0 / ((n1 + n2) / 2.0)
    r1 = B[:, 0] * lam
    r2 = B[:, 1] * lam
    t = B[:, 2] * lam
    r3 = np.cross(r1, r2)
    R = np.column_stack([r1, r2, r3])

    # Re-orthonormalize R (SVD polar decomposition).
    U, _, Vt = np.linalg.svd(R)
    R = U @ Vt
    if np.linalg.det(R) < 0:
        R = -R
        t = -t

    # Camera center in world coords: C = -R^T t
    C = -R.T @ t

    # fov from K
    fx = float(K[0, 0])
    w2 = float(K[0, 2])
    fov_deg = math.degrees(2.0 * math.atan2(w2, fx))

    return {
        "pos": [float(C[0]), float(C[1]), float(C[2])],
        "rot_quat": list(_mat_to_quat(R)),
        "fov_deg": fov_deg,
        "zone": "",
        "world_rect": [list(p) for p in known_world_rect],
    }


def _mat_to_quat(R: np.ndarray) -> tuple[float, float, float, float]:
    """3x3 rotation -> (x, y, z, w) quaternion."""
    m = np.asarray(R, dtype=np.float64)
    tr = m[0, 0] + m[1, 1] + m[2, 2]
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m[2, 1] - m[1, 2]) / s
        y = (m[0, 2] - m[2, 0]) / s
        z = (m[1, 0] - m[0, 1]) / s
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        w = (m[2, 1] - m[1, 2]) / s
        x = 0.25 * s
        y = (m[0, 1] + m[1, 0]) / s
        z = (m[0, 2] + m[2, 0]) / s
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        w = (m[0, 2] - m[2, 0]) / s
        x = (m[0, 1] + m[1, 0]) / s
        y = 0.25 * s
        z = (m[1, 2] + m[2, 1]) / s
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        w = (m[1, 0] - m[0, 1]) / s
        x = (m[0, 2] + m[2, 0]) / s
        y = (m[1, 2] + m[2, 1]) / s
        z = 0.25 * s
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    return (x / n, y / n, z / n, w / n)
