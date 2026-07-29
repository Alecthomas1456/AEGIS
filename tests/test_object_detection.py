"""Weapon and vehicle handling in the camera pipeline.

The honesty requirement here is load-bearing: the detector is trained on COCO,
which has no firearm class at all. These tests pin that the system says what it
actually saw rather than claiming "weapon detected".
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest

from backend.vision.pipeline import (
    _OBJECT_COOLDOWN_S,
    _VEHICLE_MIN_SCORE,
    _WEAPON_MIN_SCORE,
    PerCameraPipeline,
)


class _Bus:
    def __init__(self):
        self.raised: list[dict] = []

    async def raise_incident(self, kind, **kw):
        self.raised.append({"kind": kind, **kw})
        return SimpleNamespace(id="inc_test")


@pytest.fixture()
def pipe():
    p = PerCameraPipeline.__new__(PerCameraPipeline)
    p.incidents = _Bus()
    p.backend = SimpleNamespace(last_objects=[])
    p.anchor = {"zone": "Drive", "floor": 0, "placement": "outside"}
    p._object_cooldown = {}
    p._last_clip_by_cam = {}
    p._vehicles = None
    p.clips = None

    async def _no_clip(*_a, **_kw):
        return None

    p._save_clip = _no_clip
    return p


FRAME = np.zeros((240, 320, 3), np.uint8)


@pytest.mark.asyncio
async def test_a_knife_raises_a_weapon_incident(pipe):
    pipe.backend.last_objects = [
        {"label": "knife", "bbox": [10, 10, 60, 40], "score": 0.8}
    ]
    await pipe._handle_objects("cam_front", time.time(), FRAME)

    assert len(pipe.incidents.raised) == 1
    inc = pipe.incidents.raised[0]
    assert inc["kind"] == "weapon"
    assert "knife" in inc["title"]


@pytest.mark.asyncio
async def test_the_incident_admits_it_cannot_see_firearms(pipe):
    """A user must not read 'weapon detection' as 'gun detection'."""
    pipe.backend.last_objects = [
        {"label": "knife", "bbox": [10, 10, 60, 40], "score": 0.9}
    ]
    await pipe._handle_objects("cam_front", time.time(), FRAME)
    detail = pipe.incidents.raised[0]["detail"].lower()
    assert "firearm" in detail
    assert "verify" in detail


@pytest.mark.asyncio
async def test_a_weak_weapon_detection_is_ignored(pipe):
    """A false weapon alert at 3am is worse than a missed knife."""
    pipe.backend.last_objects = [
        {"label": "knife", "bbox": [10, 10, 60, 40], "score": _WEAPON_MIN_SCORE - 0.05}
    ]
    await pipe._handle_objects("cam_front", time.time(), FRAME)
    assert pipe.incidents.raised == []


@pytest.mark.asyncio
async def test_weapon_incidents_are_rate_limited(pipe):
    pipe.backend.last_objects = [
        {"label": "knife", "bbox": [10, 10, 60, 40], "score": 0.8}
    ]
    now = time.time()
    for offset in (0, 1, 30, 90):
        await pipe._handle_objects("cam_front", now + offset, FRAME)
    assert len(pipe.incidents.raised) == 1

    await pipe._handle_objects("cam_front", now + _OBJECT_COOLDOWN_S + 1, FRAME)
    assert len(pipe.incidents.raised) == 2


@pytest.mark.asyncio
async def test_everyday_objects_raise_nothing(pipe):
    pipe.backend.last_objects = [
        {"label": "laptop", "bbox": [0, 0, 10, 10], "score": 0.99},
        {"label": "cell phone", "bbox": [0, 0, 10, 10], "score": 0.99},
        {"label": "backpack", "bbox": [0, 0, 10, 10], "score": 0.99},
        {"label": "umbrella", "bbox": [0, 0, 10, 10], "score": 0.99},
    ]
    await pipe._handle_objects("cam_front", time.time(), FRAME)
    assert pipe.incidents.raised == []


@pytest.mark.asyncio
async def test_a_vehicle_does_not_raise_a_weapon_incident(pipe):
    pipe.backend.last_objects = [
        {"label": "car", "bbox": [0, 0, 100, 60], "score": 0.9}
    ]
    await pipe._handle_objects("cam_front", time.time(), FRAME)
    assert pipe.incidents.raised == []


@pytest.mark.asyncio
async def test_a_weak_vehicle_detection_is_ignored(pipe):
    seen = []
    pipe._vehicles = SimpleNamespace()
    pipe._register_vehicle = lambda *a, **kw: seen.append(a)  # type: ignore[method-assign]
    pipe.backend.last_objects = [
        {"label": "car", "bbox": [0, 0, 100, 60], "score": _VEHICLE_MIN_SCORE - 0.05}
    ]
    await pipe._handle_objects("cam_front", time.time(), FRAME)
    assert seen == []


@pytest.mark.asyncio
async def test_no_detector_output_is_a_no_op(pipe):
    pipe.backend.last_objects = []
    await pipe._handle_objects("cam_front", time.time(), FRAME)
    assert pipe.incidents.raised == []

    # And a backend with no such attribute at all (mock mode) must not explode.
    pipe.backend = SimpleNamespace()
    await pipe._handle_objects("cam_front", time.time(), FRAME)
    assert pipe.incidents.raised == []


@pytest.mark.asyncio
async def test_a_vehicle_tracker_failure_does_not_break_the_camera(pipe):
    class Exploding:
        def analyse(self, *_a, **_kw):
            raise RuntimeError("model gone")

        def read_plate(self, *_a, **_kw):
            raise RuntimeError("model gone")

    pipe._vehicles = Exploding()
    pipe.backend.last_objects = [
        {"label": "car", "bbox": [0, 0, 100, 60], "score": 0.9}
    ]
    # Must not raise: a supplementary feature cannot take the camera down.
    await pipe._handle_objects("cam_front", time.time(), FRAME)
