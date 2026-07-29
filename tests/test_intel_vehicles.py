"""Vehicle records, plate normalisation, and the capability contract."""
from __future__ import annotations

import cv2
import numpy as np
import pytest

import backend.intel as intel
from backend.intel.colors import SWATCHES, _hex_to_bgr
from backend.intel.plates import (
    OCR_CONFUSIONS,
    PlateReader,
    confusion_notes,
    normalise_plate,
)
from backend.intel.store import IntelStore
from backend.intel.vehicles import BODY_TYPE_CONFIDENCE, VehicleTracker
from backend.persons.repository import PersonRepository


@pytest.fixture
async def repo(tmp_path):
    r = await PersonRepository.create(tmp_path / "veh.db")
    yield r
    await r.close()


@pytest.fixture
async def tracker(repo):
    return VehicleTracker(IntelStore.from_repository(repo))


def _car_frame(color_hex="#C0392B", with_plate=True):
    frame = np.full((480, 640, 3), 70, np.uint8)
    cv2.rectangle(frame, (120, 150), (520, 380), _hex_to_bgr(color_hex), -1)
    if with_plate:
        cv2.rectangle(frame, (230, 285), (430, 340), (245, 245, 245), -1)
        cv2.rectangle(frame, (230, 285), (430, 340), (30, 30, 30), 2)
        cv2.putText(frame, "BD51SMR", (240, 324), cv2.FONT_HERSHEY_SIMPLEX,
                    1.0, (15, 15, 15), 3, cv2.LINE_AA)
    return frame


# =================== plate text handling ===================


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("bd51 smr", "BD51SMR"),
        ("BD-51-SMR", "BD51SMR"),
        (" ab12·cde ", "AB12CDE"),
        ("", ""),
    ],
)
def test_plate_normalisation(raw, expected):
    assert normalise_plate(raw) == expected


def test_confusions_are_reported_but_never_applied():
    plate = "BD51SMR"
    notes = confusion_notes(plate)
    assert notes, "a plate with 0/1/5/8-class glyphs should carry notes"
    # The plate text itself must be untouched — silently "correcting" a plate
    # fabricates evidence.
    assert normalise_plate(plate) == "BD51SMR"
    for ch in plate:
        if ch in OCR_CONFUSIONS:
            assert any(ch in n for n in notes)


def test_no_confusions_for_unambiguous_text():
    assert confusion_notes("HXWN") == []


# =================== plate detection ===================


def test_detects_a_plate_shaped_region():
    reader = PlateReader()
    cands = reader.detect_candidates(_car_frame())
    assert cands, "a high-contrast plate panel should be found"
    best = cands[0]
    assert 2.0 <= best.aspect <= 6.5
    assert best.image.shape[:2] == (80, 320), "candidates are rectified"
    assert len(best.quad) == 4


def test_quad_corners_are_ordered_predictably():
    quad = PlateReader.order_quad([[10, 90], [10, 10], [110, 90], [110, 10]])
    tl, tr, br, bl = quad
    assert tuple(tl) == (10, 10)
    assert tuple(tr) == (110, 10)
    assert tuple(br) == (110, 90)
    assert tuple(bl) == (10, 90)


def test_read_is_honest_when_no_backend_is_available(monkeypatch):
    reader = PlateReader()
    monkeypatch.setattr(reader, "capability", lambda: {
        "available": False, "reason": "no OCR", "hint": "install something",
        "backend": None, "backends": [],
    })
    got = reader.read(_car_frame())
    assert got["available"] is False
    assert got["plates"] == [], "never emit a plate string without a backend"
    assert got["hint"]
    # Detection still reports what it saw, which is genuinely useful.
    assert "candidate_regions" in got


def test_read_handles_an_empty_frame():
    got = PlateReader().read(np.zeros((0, 0, 3), np.uint8))
    assert got["plates"] == []
    assert got["reason"]


def test_confidence_floor_is_enforced():
    reader = PlateReader(confidence_floor=0.99)
    if not reader.capability()["available"]:
        pytest.skip("no OCR backend installed on this machine")
    got = reader.read(_car_frame())
    for p in got["plates"]:
        assert p["confidence"] >= 0.99
    for p in got.get("below_floor", []):
        assert p["confidence"] < 0.99
        assert "below floor" in p["rejected_reason"]


def test_reads_a_synthetic_plate_when_ocr_is_available():
    reader = PlateReader(confidence_floor=0.3)
    cap = reader.capability()
    if not cap["available"]:
        pytest.skip(f"no OCR backend: {cap['reason']}")
    got = reader.read(_car_frame())
    assert got["available"] is True
    assert any(p["text"] == "BD51SMR" for p in got["plates"]), got["plates"]


# =================== vehicle analysis ===================


def test_analyse_recovers_the_painted_colour(tracker):
    got = tracker.analyse(_car_frame("#C0392B", with_plate=False), (120, 150, 520, 380))
    assert got.color is not None
    assert got.color["name"] == "red"
    assert got.color["pixels"] > 0
    assert got.color["share"] > 0.0


def test_body_type_is_labelled_low_confidence(tracker):
    got = tracker.analyse(_car_frame(with_plate=False), (120, 150, 520, 380))
    assert got.body_type is not None
    assert got.body_type_confidence == BODY_TYPE_CONFIDENCE <= 0.3
    assert "viewing angle" in got.to_dict()["body_type_caveat"]


def test_analyse_rejects_a_tiny_box(tracker):
    got = tracker.analyse(_car_frame(), (0, 0, 5, 5))
    assert got.color is None
    assert got.warnings


def test_analyse_handles_an_empty_frame(tracker):
    got = tracker.analyse(np.zeros((0, 0, 3), np.uint8), (0, 0, 10, 10))
    assert got.color is None
    assert "empty frame" in got.warnings


# =================== registration + dedupe ===================


async def test_same_plate_merges_into_one_vehicle(tracker):
    a = await tracker.register_sighting(
        camera_id="drive", plate={"text": "BD51SMR", "confidence": 0.9}
    )
    b = await tracker.register_sighting(
        camera_id="street", plate={"text": "BD51SMR", "confidence": 0.8}
    )
    assert a["vehicle_id"] == b["vehicle_id"]
    assert b["identified_by"] == "plate"
    assert len(await tracker.list_vehicles()) == 1


async def test_different_plates_stay_separate(tracker):
    a = await tracker.register_sighting(plate={"text": "AAA111", "confidence": 0.9})
    b = await tracker.register_sighting(plate={"text": "BBB222", "confidence": 0.9})
    assert a["vehicle_id"] != b["vehicle_id"]
    assert len(await tracker.list_vehicles()) == 2


async def test_plateless_sightings_merge_only_on_camera_and_colour(tracker):
    analysis = {"color": {"name": "red"}, "body_type": "saloon/hatchback profile"}
    a = await tracker.register_sighting(camera_id="drive", analysis=analysis, ts=1000.0)
    same = await tracker.register_sighting(camera_id="drive", analysis=analysis, ts=1100.0)
    assert same["vehicle_id"] == a["vehicle_id"]
    assert same["identified_by"] == "appearance"

    other_cam = await tracker.register_sighting(
        camera_id="street", analysis=analysis, ts=1200.0
    )
    assert other_cam["vehicle_id"] != a["vehicle_id"]

    much_later = await tracker.register_sighting(
        camera_id="drive", analysis=analysis, ts=1000.0 + 100_000
    )
    assert much_later["vehicle_id"] != a["vehicle_id"], "stale merges are wrong merges"


async def test_registration_records_provenance(tracker):
    got = await tracker.register_sighting(
        camera_id="drive",
        analysis={"color": {"name": "blue"}, "body_type": "long body (van, bus or truck)",
                  "body_type_confidence": BODY_TYPE_CONFIDENCE},
        plate={"text": "XY99ZZZ", "confidence": 0.77},
        clip_id="clip1", capture_path="/x.jpg",
    )
    assert got["identified_by"] == "new"
    v = await tracker.get_vehicle(got["vehicle_id"])
    assert v["plate"] == "XY99ZZZ"
    assert v["color"] == "blue"
    assert v["sighting_count"] == 1
    assert v["cameras"] == ["drive"]
    assert v["identified_by"] == "plate"
    assert v["sightings"][0]["meta"]["identified_by"] == "new"


async def test_get_missing_vehicle_returns_none(tracker):
    assert await tracker.get_vehicle("veh_nope") is None
    assert await tracker.flag_vehicle("veh_nope") is False


async def test_flagging(tracker):
    got = await tracker.register_sighting(plate={"text": "FLAG111", "confidence": 0.9})
    assert await tracker.flag_vehicle(got["vehicle_id"]) is True
    assert (await tracker.get_vehicle(got["vehicle_id"]))["flagged"] is True


# =================== capabilities ===================


def test_capabilities_covers_every_subsystem():
    caps = intel.capabilities()
    assert set(caps) == {
        "store", "dossier", "attributes", "audio", "plates", "face3d", "vehicles",
    }
    for name, c in caps.items():
        assert set(c) >= {"available", "reason", "hint"}, name
        assert isinstance(c["available"], bool)
        if not c["available"]:
            assert c["reason"], f"{name} must explain why it is unavailable"
            assert c["hint"], f"{name} must say how to fix it"


def test_capabilities_never_raises(monkeypatch):
    def boom():
        raise RuntimeError("probe exploded")

    monkeypatch.setattr("backend.intel.plates.capability", boom)
    monkeypatch.setattr(
        intel, "_SUBSYSTEMS", (("plates", boom),), raising=False
    )
    caps = intel.capabilities()
    assert caps["plates"]["available"] is False
    assert "probe exploded" in caps["plates"]["reason"]


def test_store_and_dossier_are_always_available():
    caps = intel.capabilities()
    assert caps["store"]["available"] is True
    assert caps["dossier"]["available"] is True, "dossiers are pure SQL"


def test_colour_vocabulary_is_shared():
    """vehicles and attributes must name a colour the same way."""
    assert "navy" in SWATCHES and "red" in SWATCHES
    assert intel.name_for_lab(intel.describe_lab([50.0, 135.0, 104.0])["lab"])[0] == "navy"
