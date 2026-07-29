"""K-matrix projection + homography calibration."""
import numpy as np

from backend.projection import (
    build_camera_matrix,
    infer_anchor_from_homography,
    pixel_to_world,
    solve_homography,
)
from backend.vision.geometry import pixel_to_world as legacy_pixel_to_world


def test_camera_matrix_shape_and_values():
    K = build_camera_matrix(78, 640, 480)
    assert K.shape == (3, 3)
    assert K[0, 2] == 320.0  # cx
    assert K[1, 2] == 240.0  # cy
    assert K[0, 0] == K[1, 1]  # square pixels
    assert K[2, 2] == 1.0


def test_center_matches_legacy_geometry():
    """At the principal point the K-API must equal the legacy pinhole."""
    anchor = {"pos": [1.0, 1.5, -2.0], "rot_quat": [0, 0, 0, 1], "fov_deg": 78}
    K = build_camera_matrix(78, 640, 480)
    new = pixel_to_world(320, 240, 5.0, K, anchor)
    old = legacy_pixel_to_world(320, 240, 5.0, 640, 480, anchor)
    assert np.allclose(new, old, atol=1e-9)


def test_offcenter_consistent_with_legacy():
    anchor = {"pos": [0, 0, 0], "rot_quat": [0, 0, 0, 1], "fov_deg": 78}
    K = build_camera_matrix(78, 640, 480)
    for px, py in [(100, 80), (500, 400), (0, 0)]:
        new = pixel_to_world(px, py, 4.0, K, anchor)
        old = legacy_pixel_to_world(px, py, 4.0, 640, 480, anchor)
        assert np.allclose(new, old, atol=1e-9)


def test_homography_recovers_known_affine():
    # A known affine: scale 2x in x, 3x in y, translate (5, -1).
    src = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    dst = [(5.0, -1.0), (7.0, -1.0), (7.0, 2.0), (5.0, 2.0)]
    H = solve_homography(src, dst)
    for (x, y), (u, v) in zip(src, dst):
        p = H @ np.array([x, y, 1.0])
        p = p / p[2]
        assert abs(p[0] - u) / (abs(u) + 1e-6) < 0.01
        assert abs(p[1] - v) / (abs(v) + 1e-6) < 0.01


def test_infer_anchor_returns_well_formed_anchor():
    src = [(100.0, 100.0), (540.0, 100.0), (540.0, 380.0), (100.0, 380.0)]
    dst = [(-2.0, 2.0), (2.0, 2.0), (2.0, -2.0), (-2.0, -2.0)]
    H = solve_homography(src, dst)
    K = build_camera_matrix(78, 640, 480)
    anchor = infer_anchor_from_homography(H, K, dst)
    assert set(["pos", "rot_quat", "fov_deg"]).issubset(anchor)
    assert len(anchor["pos"]) == 3
    assert len(anchor["rot_quat"]) == 4
    q = np.array(anchor["rot_quat"])
    assert abs(np.linalg.norm(q) - 1.0) < 1e-6
    assert 60 < anchor["fov_deg"] < 95
