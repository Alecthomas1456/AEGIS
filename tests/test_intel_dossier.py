"""Dossier assembly: correlation windows, sample counts, insufficient-data honesty."""
from __future__ import annotations

import time

import numpy as np
import pytest

from backend.intel.dossier import (
    MIN_ASSOCIATE_COOCCURRENCES,
    MIN_HEIGHT_SAMPLES,
    MIN_SIGHTINGS_FOR_RHYTHM,
    DossierBuilder,
)
from backend.intel.store import IntelStore
from backend.persons.repository import PersonRepository

NOW = time.time()


@pytest.fixture
async def repo(tmp_path):
    r = await PersonRepository.create(tmp_path / "dossier.db")
    yield r
    await r.close()


@pytest.fixture
async def store(repo):
    return IntelStore.from_repository(repo)


@pytest.fixture
async def builder(repo, store):
    return DossierBuilder(repo, store)


async def _person(repo, name="Alec", status="known"):
    return await repo.upsert_known(name, np.zeros(512, np.float32), status=status)


# =================== basics ===================


async def test_unknown_person_is_reported_not_invented(builder):
    got = await builder.build("nope")
    assert got["found"] is False
    assert got["error"]


async def test_dossier_has_every_section(builder, repo):
    pid = await _person(repo)
    got = await builder.build(pid)
    assert got["found"] is True
    for section in (
        "identity", "timeline", "presence", "appearance",
        "speech", "vehicles", "associates", "media", "risk",
    ):
        assert section in got, f"missing section {section}"


async def test_empty_person_says_insufficient_data_everywhere(builder, repo):
    pid = await _person(repo)
    got = await builder.build(pid)
    assert got["timeline"]["insufficient_data"] is True
    assert got["presence"]["insufficient_data"] is True
    assert got["appearance"]["insufficient_data"] is True
    assert got["speech"]["insufficient_data"] is True
    assert got["media"]["insufficient_data"] is True
    # And crucially, no invented numbers.
    assert got["appearance"]["height"]["value"] is None
    assert got["presence"]["favourite_zone"] is None


# =================== identity ===================


async def test_manual_name_is_fully_confident(builder, repo):
    pid = await _person(repo, "Alec")
    ident = (await builder.build(pid))["identity"]
    assert ident["name"] == "Alec"
    assert ident["name_confidence"] == 1.0
    assert ident["name_source"] == "manual"
    assert ident["name_is_placeholder"] is False


async def test_speech_derived_name_carries_its_confidence(builder, repo, store):
    pid = await repo.create_unknown(np.zeros(512, np.float32))
    await store.add_name_evidence(
        name="Marcus", person_id=pid, source="speech", confidence=0.7
    )
    ident = (await builder.build(pid))["identity"]
    assert ident["name_is_placeholder"] is True
    assert ident["name_confidence"] == 0.7
    assert ident["name_source"] == "speech:speech"
    assert ident["name_evidence_count"] == 1


async def test_unnamed_unknown_has_zero_name_confidence(builder, repo):
    pid = await repo.create_unknown(np.zeros(512, np.float32))
    ident = (await builder.build(pid))["identity"]
    assert ident["name_confidence"] == 0.0
    assert ident["name_source"] == "placeholder"


# =================== timeline + presence ===================


async def test_timeline_counts_sightings_per_day(builder, repo):
    pid = await _person(repo)
    for i in range(4):
        await repo.add_screenshot(pid, f"/x/{i}.jpg", 0.9, "cam0")
    tl = (await builder.build(pid))["timeline"]
    assert tl["sighting_count"] == 4
    assert sum(d["count"] for d in tl["per_day"]) == 4
    assert tl["per_day_window_days"] == 30


async def test_rhythm_needs_enough_samples(builder, repo, store):
    pid = await _person(repo)
    for i in range(MIN_SIGHTINGS_FOR_RHYTHM - 1):
        await store.add_appearance(person_id=pid, camera_id="cam0", ts=NOW - i)
    pres = (await builder.build(pid))["presence"]
    assert pres["insufficient_data"] is True
    assert pres["typical_hours"] == [0] * 24, "no histogram from thin data"
    assert pres["typical_weekdays"] == []
    assert str(MIN_SIGHTINGS_FOR_RHYTHM) in pres["insufficient_data_note"]

    await store.add_appearance(person_id=pid, camera_id="cam0", ts=NOW)
    pres = (await builder.build(pid))["presence"]
    assert pres["insufficient_data"] is False
    assert sum(pres["typical_hours"]) == MIN_SIGHTINGS_FOR_RHYTHM
    assert pres["rhythm_samples"] == MIN_SIGHTINGS_FOR_RHYTHM


async def test_zone_dwell_totals_and_favourite(builder, repo):
    pid = await _person(repo)
    await repo.start_zone_visit(pid, "kitchen", 0, "cam0", NOW)
    await repo.end_zone_visit(pid, "kitchen", NOW + 60, 60.0)
    await repo.start_zone_visit(pid, "kitchen", 0, "cam0", NOW + 100)
    await repo.end_zone_visit(pid, "kitchen", NOW + 140, 40.0)
    await repo.start_zone_visit(pid, "hall", 0, "cam1", NOW + 200)
    await repo.end_zone_visit(pid, "hall", NOW + 210, 10.0)
    pres = (await builder.build(pid))["presence"]
    assert pres["favourite_zone"] == "kitchen"
    assert pres["favourite_zone_visits"] == 2
    kitchen = next(z for z in pres["zones"] if z["zone"] == "kitchen")
    assert kitchen["dwell_seconds_total"] == 100.0
    assert kitchen["dwell_samples"] == 2
    assert kitchen["dwell_seconds_mean"] == 50.0


# =================== appearance ===================


async def test_height_needs_min_samples(builder, repo, store):
    pid = await _person(repo)
    for _ in range(MIN_HEIGHT_SAMPLES - 1):
        await store.add_appearance(person_id=pid, height_m=1.80)
    h = (await builder.build(pid))["appearance"]["height"]
    assert h["value"] is None
    assert h["insufficient_data"] is True
    assert h["samples"] == MIN_HEIGHT_SAMPLES - 1

    await store.add_appearance(person_id=pid, height_m=1.80)
    h = (await builder.build(pid))["appearance"]["height"]
    assert h["value"] == pytest.approx(1.80, abs=0.001)
    assert h["samples"] == MIN_HEIGHT_SAMPLES
    assert h["insufficient_data"] is False
    assert h["confidence"] > 0.0


async def test_disagreeing_height_estimates_lower_confidence(builder, repo, store):
    pid = await _person(repo)
    for h in (1.60, 1.80, 2.00):
        await store.add_appearance(person_id=pid, height_m=h)
    spread = (await builder.build(pid))["appearance"]["height"]

    pid2 = await _person(repo, "Tight")
    for h in (1.79, 1.80, 1.81):
        await store.add_appearance(person_id=pid2, height_m=h)
    tight = (await builder.build(pid2))["appearance"]["height"]

    assert tight["confidence"] > spread["confidence"]
    assert tight["stdev_m"] < spread["stdev_m"]


async def test_most_frequent_outfit_needs_repetition(builder, repo, store):
    pid = await _person(repo)
    await store.add_appearance(person_id=pid, upper_color="navy", lower_color="black")
    app = (await builder.build(pid))["appearance"]
    assert app["most_frequent_outfit"] is None
    assert app["most_frequent_outfit_note"]

    await store.add_appearance(person_id=pid, upper_color="navy", lower_color="black")
    app = (await builder.build(pid))["appearance"]
    assert app["most_frequent_outfit"]["upper_color"] == "navy"
    assert app["most_frequent_outfit"]["count"] == 2


async def test_face_covering_incidents_are_listed(builder, repo, store):
    pid = await _person(repo)
    await store.add_appearance(person_id=pid, face_covered=True, covering_kind="mask")
    await store.add_appearance(person_id=pid, face_covered=False)
    fc = (await builder.build(pid))["appearance"]["face_covering"]
    assert fc["count"] == 1
    assert fc["kinds"] == ["mask"]


# =================== speech ===================


async def test_quotes_are_attributed(builder, repo, store):
    pid = await _person(repo)
    tid = await store.add_transcript(text="my name is Alec", ts=NOW)
    await store.set_transcript_speaker(tid, pid)
    await store.add_transcript(text="unattributed line", ts=NOW)
    speech = (await builder.build(pid))["speech"]
    assert speech["quote_count"] == 1
    assert speech["quotes"][0]["text"] == "my name is Alec"


# =================== associates ===================


async def test_associates_need_repeat_cooccurrence(builder, repo):
    a = await _person(repo, "A")
    b = await _person(repo, "B")
    await repo.add_screenshot(a, "/a1.jpg", 0.9, "cam0")
    await repo.add_screenshot(b, "/b1.jpg", 0.9, "cam0")
    got = (await builder.build(a))["associates"]
    assert got["people"][0]["person_id"] == b
    assert got["people"][0]["name"] == "B"
    assert got["people"][0]["confident"] is (1 >= MIN_ASSOCIATE_COOCCURRENCES)
    assert got["window_s"] == 60.0


async def test_people_on_other_cameras_are_not_associates(builder, repo):
    a = await _person(repo, "A")
    b = await _person(repo, "B")
    await repo.add_screenshot(a, "/a1.jpg", 0.9, "cam0")
    await repo.add_screenshot(b, "/b1.jpg", 0.9, "cam9")
    got = (await builder.build(a))["associates"]
    assert got["people"] == []


# =================== vehicles ===================


async def test_vehicle_cooccurrence_is_labelled_as_such(builder, repo, store):
    pid = await _person(repo)
    await store.add_appearance(person_id=pid, camera_id="drive", ts=NOW)
    vid = await store.upsert_vehicle(plate="BD51SMR", color="red")
    await store.add_vehicle_sighting(vehicle_id=vid, camera_id="drive", ts=NOW + 30)
    got = (await builder.build(pid))["vehicles"]
    assert got["vehicles"][0]["vehicle_id"] == vid
    assert got["vehicles"][0]["plate"] == "BD51SMR"
    assert got["method"] == "co-occurrence"
    assert "not proof of ownership" in got["note"]


async def test_vehicle_outside_the_window_is_ignored(builder, repo, store):
    pid = await _person(repo)
    await store.add_appearance(person_id=pid, camera_id="drive", ts=NOW)
    vid = await store.upsert_vehicle(plate="ZZ99ZZZ")
    await store.add_vehicle_sighting(vehicle_id=vid, camera_id="drive", ts=NOW + 3600)
    assert (await builder.build(pid))["vehicles"]["vehicles"] == []


# =================== risk ===================


async def test_risk_counts_incidents_and_anomalies(builder, repo, store):
    pid = await _person(repo)
    await store.add_incident(
        kind="unknown_person", severity="high", title="a", person_ids=[pid]
    )
    resolved = await store.add_incident(
        kind="loitering", severity="low", title="b", person_ids=[pid]
    )
    await store.set_incident_status(resolved, "resolved")
    await store.add_incident(kind="vehicle", severity="low", title="other")
    await repo.log_event("warn", "occupancy_anomaly", "odd", person_id=pid)
    await repo.log_event("info", "detection", "normal", person_id=pid)

    risk = (await builder.build(pid))["risk"]
    assert risk["incident_count"] == 2
    assert risk["open_incidents"] == 1
    assert risk["incidents_by_severity"] == {"high": 1, "low": 1}
    assert risk["anomaly_count"] == 1
    assert risk["anomalies_by_kind"] == {"occupancy_anomaly": 1}
    assert "occupancy_anomaly" in risk["anomaly_kinds_counted"]


async def test_watchlist_state_is_surfaced(builder, repo):
    pid = await _person(repo, "Wanted")
    await repo.set_status(pid, "watchlist")  # this is what sets `flagged`
    risk = (await builder.build(pid))["risk"]
    assert risk["on_watchlist"] is True
    assert risk["flagged"] is True
    assert risk["status"] == "watchlist"


# =================== media ===================


async def test_captures_are_ranked_by_sharpness(builder, repo):
    pid = await _person(repo)
    await repo.add_screenshot_full(pid, "/blurry.jpg", 0.9, "cam0", sharpness=10.0)
    await repo.add_screenshot_full(pid, "/sharp.jpg", 0.5, "cam0", sharpness=900.0)
    await repo.add_screenshot_full(pid, "/binned.jpg", 0.9, "cam0",
                                   sharpness=999.0, soft_deleted=True)
    media = (await builder.build(pid))["media"]
    assert media["captures"][0]["path"] == "/sharp.jpg"
    assert media["capture_count"] == 2, "soft-deleted captures must stay out"
    assert media["captures_with_sharpness"] == 2


async def test_clips_are_linked_by_person_ids(builder, repo):
    pid = await _person(repo)
    await repo.add_clip("clip1", "cam0", "motion", None, 20, 4.0, person_ids=[pid])
    await repo.add_clip("clip2", "cam0", "motion", None, 20, 4.0, person_ids=["other"])
    media = (await builder.build(pid))["media"]
    assert media["clip_ids"] == ["clip1"]


# =================== summarize ===================


async def test_summarize_is_compact_and_consistent(builder, repo, store):
    pid = await _person(repo, "Alec")
    await repo.add_screenshot(pid, "/a.jpg", 0.9, "cam0")
    await store.add_appearance(person_id=pid, camera_id="cam0", upper_color="navy")
    full = await builder.build(pid)
    brief = await builder.summarize(pid)
    assert brief["found"] is True
    assert brief["name"] == "Alec"
    assert brief["sightings"] == full["timeline"]["sighting_count"]
    assert brief["name_confidence"] == full["identity"]["name_confidence"]
    assert "cam0" in brief["cameras"]
    assert len(brief) < len(str(full)), "the summary must be smaller than the dossier"


async def test_summarize_propagates_not_found(builder):
    assert (await builder.summarize("nope"))["found"] is False


async def test_dossier_works_without_an_intel_store(repo, store):
    """The dossier must degrade to direct SQL if no store is wired."""
    pid = await _person(repo)
    await store.add_incident(
        kind="unknown_person", severity="high", title="a", person_ids=[pid]
    )
    bare = DossierBuilder(repo)  # no store
    risk = (await bare.build(pid))["risk"]
    assert risk["incident_count"] == 1
