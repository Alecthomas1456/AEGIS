"""Camera-relative pixel + depth -> world coords."""
from __future__ import annotations

import math

import numpy as np

from ..schemas import Vec3


def pixel_to_world(
    cx: float,
    cy: float,
    depth_m: float,
    frame_w: int,
    frame_h: int,
    anchor: dict,
) -> Vec3:
    """Project an image-plane point at given depth into world space.

    Uses a simple pinhole model:
      - assume horizontal FOV from anchor.fov_deg, square pixels.
      - camera at anchor.pos, oriented by anchor.rot_quat (xyzw).
    Returns (x, y, z) in world meters.
    """
    fov_deg = float(anchor.get("fov_deg", 78))
    fov = math.radians(fov_deg)
    fx = (frame_w / 2.0) / math.tan(fov / 2.0)
    fy = fx
    # Image coords: y grows DOWN. We render in a y-UP world, so negate y
    # before lifting into 3D. (Without this the avatar appears upside-down
    # in the Tactical view — feet at top, head at bottom.)
    px = (cx - frame_w / 2.0) / fx
    py = (frame_h / 2.0 - cy) / fy
    cam_pt = np.array([px * depth_m, py * depth_m, depth_m], dtype=np.float64)
    # Rotate by quaternion
    qx, qy, qz, qw = anchor.get("rot_quat", [0, 0, 0, 1])
    R = _quat_to_mat(qx, qy, qz, qw)
    world_pt = R @ cam_pt + np.array(anchor.get("pos", [0, 0, 0]), dtype=np.float64)
    return (float(world_pt[0]), float(world_pt[1]), float(world_pt[2]))


def _quat_to_mat(x: float, y: float, z: float, w: float) -> np.ndarray:
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def viewer_distance(world_pos: Vec3, anchor: dict) -> float:
    cam = np.array(anchor.get("pos", [0, 0, 0]), dtype=np.float64)
    p = np.array(world_pos, dtype=np.float64)
    return float(np.linalg.norm(p - cam))


# --- Compatibility shims ----------------------------------------------------
# The K-matrix / homography API now lives in ``backend.projection``. These thin
# lazy re-exports let callers reach the new surface from the historical
# geometry module without an import cycle (projection imports this file).


def build_camera_matrix(fov_h: float, w: int, h: int):
    from ..projection import build_camera_matrix as _f

    return _f(fov_h, w, h)


def __getattr__(name: str):  # pragma: no cover - thin delegation
    if name in {"keypoints_to_world", "solve_homography", "infer_anchor_from_homography"}:
        import backend.projection as _p

        return getattr(_p, name)
    raise AttributeError(name)
