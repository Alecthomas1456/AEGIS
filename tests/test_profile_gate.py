"""Only a real, recognisable face may become a person.

A profile is a claim that AEGIS saw a specific human it does not know. An older
rule turned any body crop into a profile when no face was available, so the
person detector's false positives — carpet, a wall, a worktop — became
residents of the People page. Nothing can ever match a faceless record, so it
is pure noise. These tests pin the gate that stopped it.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.vision.pipeline import (
    _PROFILE_MIN_QUALITY,
    _PROFILE_MIN_SHARP,
    _is_profile_worthy,
)


def _face(q: float = 0.8, sharp: float = 120.0, emb=True) -> dict:
    return {
        "kind": "face",
        "q": q,
        "sharp": sharp,
        "emb": np.zeros(512, dtype=np.float32) if emb else None,
        "path": "/tmp/f.jpg",
        "cam": "cam_front",
        "ts": 0.0,
    }


def _body(has_pose: bool = False) -> dict:
    return {
        "kind": "body",
        "q": 0.45,
        "sharp": 0.0,
        "emb": None,
        "has_pose": has_pose,
        "path": "/tmp/b.jpg",
        "cam": "cam_front",
        "ts": 0.0,
    }


def test_a_good_face_is_profile_worthy():
    allowed, reason = _is_profile_worthy([_face()])
    assert allowed is True
    assert reason == "ok"


def test_body_crops_alone_never_become_a_person():
    """THE BUG: this is exactly how a patch of carpet became 'Unrecognised C363'."""
    allowed, reason = _is_profile_worthy([_body(), _body()])
    assert allowed is False
    assert "no face" in reason


def test_a_body_crop_with_a_pose_is_still_not_a_person():
    """A covered-face human is a real event — but with nothing to recognise
    them by, it is an incident, not an identity."""
    allowed, _ = _is_profile_worthy([_body(has_pose=True)])
    assert allowed is False


def test_a_face_crop_without_an_embedding_is_not_enough():
    """No embedding means no future match, so the record could never do its job."""
    allowed, reason = _is_profile_worthy([_face(emb=False)])
    assert allowed is False
    assert "no face" in reason


def test_a_low_confidence_face_is_rejected():
    allowed, reason = _is_profile_worthy([_face(q=_PROFILE_MIN_QUALITY - 0.05)])
    assert allowed is False
    assert "identify someone later" in reason


def test_a_blurred_face_is_rejected():
    allowed, reason = _is_profile_worthy([_face(sharp=_PROFILE_MIN_SHARP - 10)])
    assert allowed is False
    assert "blur" in reason


def test_unmeasured_sharpness_is_not_treated_as_blurry():
    """Sharpness 0 means 'never measured', which is not the same as
    'measured and terrible'. Rejecting it would drop good faces."""
    allowed, _ = _is_profile_worthy([_face(sharp=0.0)])
    assert allowed is True


def test_the_best_face_in_the_bucket_decides():
    """One sharp frame among several poor ones is enough — that is the frame
    recognition will actually use."""
    allowed, _ = _is_profile_worthy([
        _face(q=0.1, sharp=10.0),
        _face(q=0.2, sharp=12.0),
        _face(q=0.9, sharp=200.0),
    ])
    assert allowed is True


def test_an_empty_track_is_rejected():
    allowed, reason = _is_profile_worthy([])
    assert allowed is False
    assert "no face" in reason


def test_mixed_captures_are_judged_on_the_face():
    allowed, _ = _is_profile_worthy([_body(), _face(), _body()])
    assert allowed is True


@pytest.mark.parametrize("quality", [0.0, 0.1, 0.2, 0.33])
def test_everything_below_the_floor_is_rejected(quality):
    allowed, _ = _is_profile_worthy([_face(q=quality)])
    assert allowed is False


# ------------------------------------------------------- purging the junk


@pytest.mark.asyncio
async def test_purge_removes_faceless_profiles_and_keeps_real_ones(tmp_path):
    from backend.persons.repository import PersonRepository

    repo = await PersonRepository.create(tmp_path / "t.db")
    try:
        real = await repo.create_unknown(
            np.ones(512, dtype=np.float32) / np.sqrt(512)
        )
        junk = await repo.create_unknown_blank()
        named = await repo.create_unknown_blank()
        await repo.rename(named, "Mom")

        result = await repo.purge_faceless_unknowns()

        removed_ids = {p["id"] for p in result["profiles"]}
        assert junk in removed_ids, "a faceless unknown should have been removed"
        assert real not in removed_ids, "a person with a real face must be kept"
        assert named not in removed_ids, "a named person must never be removed"

        remaining = {p.id for p in await repo.all_persons()}
        assert junk not in remaining
        assert real in remaining
        assert named in remaining
    finally:
        await repo.close()


@pytest.mark.asyncio
async def test_purge_is_a_no_op_on_a_clean_database(tmp_path):
    from backend.persons.repository import PersonRepository

    repo = await PersonRepository.create(tmp_path / "t2.db")
    try:
        await repo.create_unknown(np.ones(512, dtype=np.float32) / np.sqrt(512))
        result = await repo.purge_faceless_unknowns()
        assert result["removed"] == 0
    finally:
        await repo.close()
