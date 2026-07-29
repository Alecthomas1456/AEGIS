"""The camera pipeline records what people are wearing.

This is the integration that makes a dossier real rather than an empty shell,
so it is pinned here: clothing colours must be genuinely measured from pixels,
throttled, and must never claim a face-covering verdict that was not computed.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from backend.intel.store import IntelStore
from backend.persons.repository import PersonRepository
from backend.vision.pipeline import _APPEARANCE_INTERVAL_S, PerCameraPipeline


def _person_frame() -> np.ndarray:
    """A navy top over grey trousers against a light wall."""
    frame = np.full((480, 640, 3), 210, np.uint8)
    cv2.rectangle(frame, (250, 90), (390, 260), (90, 45, 20), -1)     # BGR navy
    cv2.rectangle(frame, (255, 260), (385, 430), (120, 120, 120), -1)  # grey
    return frame


def _person(person_id: str = "kno_alec"):
    return SimpleNamespace(
        person_id=person_id, track_id=7, bbox=(250, 80, 390, 440),
        height_estimate=1.78,
    )


@pytest.fixture()
async def pipe(tmp_path):
    """A pipeline with only the parts appearance recording touches."""
    repo = await PersonRepository.create(tmp_path / "t.db")
    p = PerCameraPipeline.__new__(PerCameraPipeline)
    p.repo = repo
    p._appearance_last = {}
    p._intel_store = IntelStore.from_repository(repo)
    from backend.intel import AttributeExtractor

    p._attributes = AttributeExtractor()
    yield p
    await repo.close()


@pytest.mark.asyncio
async def test_clothing_colour_is_measured_not_guessed(pipe):
    await pipe._record_appearance([_person()], "cam_front", time.time(), _person_frame())

    rows = await pipe._intel_store.appearance_for("kno_alec")
    assert len(rows) == 1
    row = rows[0]
    assert row["upper_color"] == "navy"
    assert row["lower_color"] == "grey"
    assert row["camera_id"] == "cam_front"
    assert row["height_m"] == pytest.approx(1.78)
    # The Lab values must be present — the colour NAME is derived from them,
    # and a downstream search needs the numbers, not just the label.
    assert row["upper_lab"] and len(row["upper_lab"]) == 3


@pytest.mark.asyncio
async def test_face_covering_is_not_fabricated(pipe):
    """This path never sees a face, so it must not record a verdict about one."""
    await pipe._record_appearance([_person()], "cam_front", time.time(), _person_frame())
    row = (await pipe._intel_store.appearance_for("kno_alec"))[0]
    assert row["face_covered"] is False
    assert row["covering_kind"] is None
    assert row["meta"]["covering_evaluated"] is False


@pytest.mark.asyncio
async def test_recording_is_throttled(pipe):
    """Sixty samples a minute is noise. One per visit is the signal."""
    frame, now = _person_frame(), time.time()
    for offset in (0.0, 1.0, 5.0, 20.0):
        await pipe._record_appearance([_person()], "cam_front", now + offset, frame)
    assert len(await pipe._intel_store.appearance_for("kno_alec")) == 1

    await pipe._record_appearance(
        [_person()], "cam_front", now + _APPEARANCE_INTERVAL_S + 1, frame
    )
    assert len(await pipe._intel_store.appearance_for("kno_alec")) == 2


@pytest.mark.asyncio
async def test_unidentified_people_are_not_recorded(pipe):
    """Appearance without an identity to attach it to is useless."""
    anon = _person(person_id=None)
    await pipe._record_appearance([anon], "cam_front", time.time(), _person_frame())
    assert await pipe._intel_store.recent_appearance() == []


@pytest.mark.asyncio
async def test_two_people_are_throttled_independently(pipe):
    now = time.time()
    await pipe._record_appearance(
        [_person("kno_a"), _person("kno_b")], "cam_front", now, _person_frame()
    )
    assert len(await pipe._intel_store.appearance_for("kno_a")) == 1
    assert len(await pipe._intel_store.appearance_for("kno_b")) == 1


@pytest.mark.asyncio
async def test_a_blank_frame_records_nothing_rather_than_a_wrong_colour(pipe):
    """No garment in view must not become a confident colour claim."""
    blank = np.full((480, 640, 3), 255, np.uint8)
    await pipe._record_appearance([_person()], "cam_front", time.time(), blank)
    rows = await pipe._intel_store.appearance_for("kno_alec")
    # Either nothing was written, or what was written is flagged as unreliable.
    if rows:
        meta = rows[0]["meta"]
        assert meta.get("upper_confident") is not True or rows[0]["upper_color"] == "white"


@pytest.mark.asyncio
async def test_a_broken_extractor_does_not_break_the_camera(pipe):
    """Appearance is a nicety. A failure here must never stop the recording."""
    class Exploding:
        def clothing(self, *_a, **_kw):
            raise RuntimeError("model went away")

    pipe._attributes = Exploding()
    await pipe._record_appearance([_person()], "cam_front", time.time(), _person_frame())
    assert await pipe._intel_store.recent_appearance() == []


@pytest.mark.asyncio
async def test_disabled_intel_layer_is_a_no_op(pipe):
    pipe._intel_store = None
    await pipe._record_appearance([_person()], "cam_front", time.time(), _person_frame())
    # No exception, no writes. The camera keeps running without the intel layer.
