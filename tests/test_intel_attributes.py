"""Colour naming, clothing sampling, height geometry and covering gates.

Uses synthetic frames with known ground truth: a colour we painted in must
come back out with the right name, and the pinhole maths must recover a
stature we constructed the bounding box from.
"""
from __future__ import annotations

import math

import cv2
import numpy as np
import pytest

from backend.intel.attributes import AttributeExtractor, CoveringThresholds
from backend.intel.colors import (
    SWATCHES,
    _bgr_to_lab,
    _hex_to_bgr,
    describe_lab,
    lab_to_hex,
    name_for_lab,
)


@pytest.fixture
def extractor():
    return AttributeExtractor()


# =================== colour naming ===================


@pytest.mark.parametrize("name", sorted(SWATCHES))
def test_each_swatch_names_itself(name: str) -> None:
    lab = _bgr_to_lab(_hex_to_bgr(SWATCHES[name]))
    got, dist = name_for_lab(lab)
    assert got == name
    assert dist == pytest.approx(0.0, abs=1e-6)


def test_lab_hex_roundtrip() -> None:
    for hexval in SWATCHES.values():
        lab = _bgr_to_lab(_hex_to_bgr(hexval))
        back = lab_to_hex(lab)
        r1, g1, b1 = (int(hexval[i:i + 2], 16) for i in (1, 3, 5))
        r2, g2, b2 = (int(back[i:i + 2], 16) for i in (1, 3, 5))
        # 8-bit Lab quantisation costs a couple of levels per channel.
        assert abs(r1 - r2) <= 3 and abs(g1 - g2) <= 3 and abs(b1 - b2) <= 3


def test_navy_and_black_are_not_confused() -> None:
    """The reason for working in Lab rather than RGB."""
    navy = describe_lab(_bgr_to_lab(_hex_to_bgr(SWATCHES["navy"])))
    black = describe_lab(_bgr_to_lab(_hex_to_bgr(SWATCHES["black"])))
    assert navy["name"] == "navy"
    assert black["name"] == "black"


def test_describe_lab_shape() -> None:
    out = describe_lab(_bgr_to_lab(_hex_to_bgr(SWATCHES["red"])))
    assert set(out) == {"name", "hex", "lab", "distance"}
    assert out["hex"].startswith("#") and len(out["hex"]) == 7


# =================== clothing ===================


def _person_frame(top_bgr, leg_bgr, bg=200):
    frame = np.full((480, 640, 3), bg, np.uint8)
    cv2.rectangle(frame, (260, 80), (380, 460), top_bgr, -1)
    cv2.rectangle(frame, (265, 300), (375, 460), leg_bgr, -1)
    return frame


def test_clothing_recovers_painted_colours(extractor) -> None:
    navy = _hex_to_bgr(SWATCHES["navy"])
    green = _hex_to_bgr(SWATCHES["green"])
    frame = _person_frame(navy, green)
    got = extractor.clothing(frame, (260, 80, 380, 460))
    assert got["available"] is True
    assert got["upper"]["name"] == "navy"
    assert got["lower"]["name"] == "green"
    assert got["upper"]["pixels"] > 0
    assert got["upper"]["confident"] is True


def test_clothing_reports_sample_counts(extractor) -> None:
    frame = _person_frame(_hex_to_bgr(SWATCHES["red"]), _hex_to_bgr(SWATCHES["blue"]))
    up = extractor.clothing(frame, (260, 80, 380, 460))["upper"]
    for key in ("pixels", "sampled_pixels", "region_pixels", "share", "clusters"):
        assert key in up, f"missing sample count {key}"
    assert 0.0 < up["share"] <= 1.0


def test_clothing_flags_a_skin_coloured_garment_rather_than_dropping_it(extractor):
    """Tan trousers sit inside the skin gate; we still name them, with a caveat."""
    frame = _person_frame(_hex_to_bgr(SWATCHES["navy"]), _hex_to_bgr(SWATCHES["tan"]))
    got = extractor.clothing(frame, (260, 80, 380, 460))
    assert got["lower"] is not None, "a tan garment must not vanish"
    assert got["lower"]["name"] == "tan"
    assert got["lower"]["confident"] is False
    assert got["lower"]["caveats"], "an unconfident colour must explain itself"


def test_clothing_rejects_tiny_and_empty_input(extractor) -> None:
    frame = _person_frame((40, 40, 40), (40, 40, 40))
    small = extractor.clothing(frame, (10, 10, 15, 20))
    assert small["available"] is False
    assert "too small" in small["reason"]
    assert extractor.clothing(np.zeros((0, 0, 3), np.uint8), (0, 0, 1, 1))[
        "available"
    ] is False


# =================== height ===================


def _intrinsics(**kw):
    base = {"frame_h": 480, "frame_w": 640, "fov_deg": 78.0}
    base.update(kw)
    return base


def _fy(frame_h=480, fov_deg=78.0):
    return (frame_h / 2.0) / math.tan(math.radians(fov_deg) / 2.0)


@pytest.mark.parametrize("stature", [1.55, 1.70, 1.88, 2.05])
def test_ground_plane_recovers_a_constructed_stature(extractor, stature) -> None:
    fy, cam_h, depth = _fy(), 2.5, 5.0
    body_px = stature * fy / depth
    foot_y = 240 + cam_h * fy / depth
    top_y = foot_y - body_px
    got = extractor.height_estimate(
        (300, top_y, 360, foot_y), _intrinsics(camera_height_m=cam_h)
    )
    assert got["method"] == "ground_plane"
    assert got["value"] == pytest.approx(stature, abs=0.01)
    assert got["confidence"] > 0.0


def test_depth_method_recovers_a_constructed_stature(extractor) -> None:
    fy, depth, stature = _fy(), 4.0, 1.80
    body_px = stature * fy / depth
    got = extractor.height_estimate(
        (300, 150, 360, 150 + body_px), _intrinsics(depth_m=depth)
    )
    assert got["method"] == "pinhole_depth"
    assert got["value"] == pytest.approx(stature, abs=0.01)


def test_height_refuses_without_a_scale_reference(extractor) -> None:
    got = extractor.height_estimate((300, 100, 360, 400), _intrinsics())
    assert got["value"] is None
    assert got["confidence"] == 0.0
    assert got["method"] == "unavailable"
    assert "depth_m" in got["reason"] and "camera_height_m" in got["reason"]


def test_height_penalises_a_truncated_box(extractor) -> None:
    ci = _intrinsics(camera_height_m=2.5)
    fy, cam_h, depth = _fy(), 2.5, 5.0
    body_px = 1.75 * fy / depth
    foot_y = 240 + cam_h * fy / depth
    full = extractor.height_estimate((300, foot_y - body_px, 360, foot_y), ci)
    cut = extractor.height_estimate((300, 0.0, 360, foot_y), ci)
    assert cut["confidence"] < full["confidence"]
    assert any("truncated" in n for n in cut["notes"])


def test_height_flags_an_implausible_result(extractor) -> None:
    got = extractor.height_estimate(
        (300, 10, 360, 470), _intrinsics(camera_height_m=2.5)
    )
    assert got["confidence"] <= 0.15
    assert any("plausible human range" in n for n in got["notes"])


def test_circular_depth_carries_no_confidence(extractor) -> None:
    got = extractor.height_estimate(
        (300, 150, 360, 300),
        _intrinsics(depth_m=5.0, depth_from_stature_prior=True),
    )
    assert got["confidence"] == 0.0
    assert any("circular" in n for n in got["notes"])


# =================== face covering ===================


class _FakeFace:
    """Stand-in for an InsightFace Face object."""

    def __init__(self, bbox, kps=None, det_score=0.9):
        self.bbox = np.asarray(bbox, dtype=np.float32)
        self.kps = None if kps is None else np.asarray(kps, dtype=np.float32)
        self.det_score = det_score


def _skin_face(size=200, value=200, covered_mouth=False):
    """A synthetic well-lit face: a skin-coloured oval on a plain background."""
    frame = np.full((size * 2, size * 2, 3), 90, np.uint8)
    cv2.ellipse(
        frame, (size, size), (int(size * 0.42), int(size * 0.55)),
        0, 0, 360, (140, 170, value), -1,
    )
    if covered_mouth:
        # A real mask starts at the nose bridge, not below the mouth.
        cv2.rectangle(
            frame,
            (int(size * 0.5), int(size * 1.08)),
            (int(size * 1.5), int(size * 1.7)),
            (60, 60, 60), -1,
        )
    return frame


def _kps_for(size=200):
    return [
        [size * 0.85, size * 0.85],   # left eye
        [size * 1.15, size * 0.85],   # right eye
        [size * 1.00, size * 1.05],   # nose
        [size * 0.90, size * 1.25],   # mouth left
        [size * 1.10, size * 1.25],   # mouth right
    ]


def test_uncovered_face_is_not_flagged(extractor) -> None:
    size = 200
    frame = _skin_face(size)
    face = _FakeFace(
        (size * 0.55, size * 0.45, size * 1.45, size * 1.55), _kps_for(size)
    )
    got = extractor.face_covering(frame, face)
    assert got["covered"] is False
    assert got["kind"] == "none"
    assert got["alarming"] is False
    assert got["available"] is True


def test_covered_mouth_is_flagged_as_a_mask(extractor) -> None:
    size = 200
    frame = _skin_face(size, covered_mouth=True)
    face = _FakeFace(
        (size * 0.55, size * 0.45, size * 1.45, size * 1.55), _kps_for(size)
    )
    got = extractor.face_covering(frame, face)
    assert got["covered"] is True
    assert got["kind"] == "mask"
    assert got["alarming"] is True
    assert any("mask" in e for e in got["evidence"])


def test_underexposed_face_abstains_instead_of_alarming(extractor) -> None:
    """The regression that mattered: a backlit face is not a balaclava.

    Against this install's real captures the un-gated logic flagged 11 of 50
    ordinary faces as fully covered, purely because the HSV skin gate cannot
    see skin below V=60.
    """
    size = 200
    frame = (_skin_face(size).astype(np.float32) * 0.18).astype(np.uint8)
    face = _FakeFace(
        (size * 0.55, size * 0.45, size * 1.45, size * 1.55), _kps_for(size)
    )
    got = extractor.face_covering(frame, face)
    assert got["covered"] is False
    assert got["alarming"] is False
    assert any("underexposed" in e for e in got["evidence"])


def test_greyscale_night_frame_abstains(extractor) -> None:
    size = 200
    colour = _skin_face(size)
    grey = cv2.cvtColor(cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
    face = _FakeFace(
        (size * 0.55, size * 0.45, size * 1.45, size * 1.55), _kps_for(size)
    )
    got = extractor.face_covering(grey, face)
    assert got["covered"] is False
    assert any("greyscale" in e for e in got["evidence"])


def test_tiny_face_abstains(extractor) -> None:
    frame = _skin_face(200)
    got = extractor.face_covering(frame, _FakeFace((0, 0, 40, 40)))
    assert got["covered"] is False
    assert any("min_face_px" in e for e in got["evidence"])


def test_low_detection_score_abstains(extractor) -> None:
    size = 200
    frame = _skin_face(size)
    face = _FakeFace(
        (size * 0.55, size * 0.45, size * 1.45, size * 1.55),
        _kps_for(size), det_score=0.2,
    )
    got = extractor.face_covering(frame, face)
    assert got["covered"] is False
    assert any("det_score" in e for e in got["evidence"])


def test_profile_view_is_never_called_covered(extractor) -> None:
    """A turned head hides one side legitimately."""
    size = 200
    frame = _skin_face(size, covered_mouth=True)
    profile_kps = [
        [size * 0.85, size * 0.85], [size * 1.15, size * 0.85],
        [size * 1.34, size * 1.05],                      # nose way off centre
        [size * 0.90, size * 1.25], [size * 1.10, size * 1.25],
    ]
    face = _FakeFace(
        (size * 0.55, size * 0.45, size * 1.45, size * 1.55), profile_kps
    )
    got = extractor.face_covering(frame, face)
    assert got["covered"] is False
    assert any("non-frontal" in e for e in got["evidence"])


def test_face_without_a_bbox_is_unavailable(extractor) -> None:
    class _Bare:
        bbox = None

    got = extractor.face_covering(_skin_face(200), _Bare())
    assert got["available"] is False
    assert got["covered"] is False


def test_advisory_kinds_are_never_alarming() -> None:
    # `full` is advisory too: a pale or colour-cast frame produces the same
    # zero-skin signature as a balaclava, so it must not raise an incident.
    for kind in ("hood", "sunglasses", "full", "none"):
        res = AttributeExtractor._covering_result(True, kind, 0.9, [], True)
        assert res["alarming"] is False, f"{kind} must not raise an alarm"
    assert AttributeExtractor._covering_result(True, "mask", 0.9, [], True)["alarming"]
    # ...and only above the confidence bar.
    assert not AttributeExtractor._covering_result(True, "mask", 0.2, [], True)["alarming"]


def test_thresholds_are_overridable() -> None:
    strict = AttributeExtractor(thresholds=CoveringThresholds(min_face_px=1000.0))
    got = strict.face_covering(_skin_face(200), _FakeFace((0, 0, 400, 400)))
    assert got["covered"] is False
    assert any("min_face_px" in e for e in got["evidence"])


# =================== accessories ===================


def test_accessories_never_fabricate(extractor) -> None:
    frame = _person_frame((60, 60, 60), (60, 60, 60))
    got = extractor.accessories(frame, (260, 80, 380, 460))
    assert isinstance(got["accessories"], list)
    assert "hat" in got["unsupported"], "COCO has no hat class — say so"
    if not got["available"]:
        assert got["reason"] and got["hint"]
    for acc in got["accessories"]:
        assert acc["kind"] in got["supported"]
