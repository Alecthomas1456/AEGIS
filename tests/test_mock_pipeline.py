"""End-to-end test of the mock vision backend producing detections."""
import asyncio

import numpy as np
import pytest

from backend.vision.mock_backend import MockVisionBackend
from backend.vision.geometry import pixel_to_world


@pytest.mark.asyncio
async def test_mock_emits_detections():
    backend = MockVisionBackend()
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    dets = await backend.process(frame, "cam_test")
    assert len(dets) >= 1
    for d in dets:
        assert len(d.bbox) == 4
        assert d.keypoints is not None and len(d.keypoints) == 33
        assert d.face_embedding is None or d.face_embedding.shape == (128,)


@pytest.mark.asyncio
async def test_mock_keeps_track_id_stable():
    backend = MockVisionBackend()
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    d1 = await backend.process(frame, "cam_test")
    await asyncio.sleep(0.05)
    d2 = await backend.process(frame, "cam_test")
    ids1 = {d.track_id for d in d1}
    ids2 = {d.track_id for d in d2}
    assert ids1 & ids2  # at least one ID survives


def test_geometry_origin_facing_forward():
    anchor = {"pos": [0, 0, 0], "rot_quat": [0, 0, 0, 1], "fov_deg": 78}
    p = pixel_to_world(320, 240, 5.0, 640, 480, anchor)
    # Center of frame at 5m: should sit roughly on Z=5
    assert abs(p[0]) < 0.1
    assert abs(p[2] - 5.0) < 0.1
