"""Schema, the migration runner, and IntelStore accessors."""
from __future__ import annotations

import sqlite3
import time

import numpy as np
import pytest

from backend.intel.store import IntelStore, new_incident_id
from backend.persons.db import migrate
from backend.persons.repository import PersonRepository


@pytest.fixture
async def repo(tmp_path):
    r = await PersonRepository.create(tmp_path / "intel.db")
    yield r
    await r.close()


@pytest.fixture
async def store(repo):
    return IntelStore.from_repository(repo)


# =================== migration runner ===================


async def test_migration_swallows_only_duplicate_columns(repo):
    """A repeated ALTER is a no-op; a genuinely broken one must raise.

    The old code wrapped every migration in `except Exception: pass`, so a
    typo'd or impossible migration was indistinguishable from "already
    applied" and the schema silently drifted.
    """
    applied = await migrate(repo.conn, "ALTER TABLE persons ADD COLUMN test_col TEXT")
    assert applied is True
    again = await migrate(repo.conn, "ALTER TABLE persons ADD COLUMN test_col TEXT")
    assert again is False, "a duplicate column must be reported as a no-op"


async def test_migration_reraises_real_failures(repo):
    with pytest.raises(sqlite3.OperationalError):
        await migrate(repo.conn, "ALTER TABLE table_that_does_not_exist ADD COLUMN x TEXT")
    with pytest.raises(sqlite3.OperationalError):
        await migrate(repo.conn, "ALTER TABLE persons ADD COLUMN")  # syntax error


async def test_migration_can_refuse_to_swallow_anything(repo):
    await migrate(repo.conn, "ALTER TABLE persons ADD COLUMN dup_test TEXT")
    with pytest.raises(sqlite3.OperationalError):
        await migrate(
            repo.conn,
            "ALTER TABLE persons ADD COLUMN dup_test TEXT",
            expect_duplicate=False,
        )


async def test_open_db_is_idempotent(tmp_path):
    path = tmp_path / "twice.db"
    r1 = await PersonRepository.create(path)
    await r1.close()
    r2 = await PersonRepository.create(path)  # must not raise on re-open
    await r2.close()


@pytest.mark.parametrize(
    "table",
    [
        "incidents", "transcripts", "name_evidence", "appearance",
        "vehicles", "vehicle_sightings", "face_views", "mode_history",
    ],
)
async def test_new_tables_exist(repo, table):
    cur = await repo.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    )
    assert await cur.fetchone() is not None
    await cur.close()


@pytest.mark.parametrize(
    "index",
    [
        "idx_incidents_ts", "idx_incidents_status", "idx_incidents_kind",
        "idx_transcripts_ts", "idx_appearance_person", "idx_face_views_person_bin",
    ],
)
async def test_new_indexes_exist(repo, index):
    cur = await repo.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND name=?", (index,)
    )
    assert await cur.fetchone() is not None
    await cur.close()


# =================== incidents ===================


async def test_incident_roundtrip(store):
    iid = await store.add_incident(
        kind="unknown_person", severity="high", title="Stranger at the door",
        detail="Nobody recognised", camera_id="cam0", person_ids=["p1", "p2"],
        zone="front_door", floor=0, mode="away", evidence=["a.jpg"],
        meta={"score": 0.8},
    )
    assert iid.startswith("inc_")
    got = await store.get_incident(iid)
    assert got["kind"] == "unknown_person"
    assert got["person_ids"] == ["p1", "p2"]
    assert got["evidence"] == ["a.jpg"]
    assert got["meta"] == {"score": 0.8}
    assert got["status"] == "open"
    assert got["agent_notes"] == []


async def test_incident_validation(store):
    with pytest.raises(ValueError):
        await store.add_incident(kind="x", severity="apocalyptic", title="t")
    with pytest.raises(ValueError):
        await store.add_incident(kind="x", severity="high", title="t", status="maybe")


async def test_incident_filtering(store):
    now = time.time()
    await store.add_incident(kind="unknown_person", severity="high", title="a", ts=now)
    b = await store.add_incident(kind="vehicle", severity="low", title="b", ts=now - 10)
    await store.add_incident(
        kind="vehicle", severity="low", title="c", ts=now - 5000, person_ids=["pX"]
    )
    assert len(await store.list_incidents()) == 3
    assert len(await store.list_incidents(kind="vehicle")) == 2
    assert len(await store.list_incidents(since=now - 60)) == 2
    assert len(await store.list_incidents(person_id="pX")) == 1

    await store.set_incident_status(b, "resolved")
    assert len(await store.list_incidents(status="open")) == 2
    assert (await store.incident_counts())["resolved"] == 1


async def test_incident_notes_append(store):
    iid = await store.add_incident(kind="manual", severity="info", title="t")
    assert await store.append_incident_note(iid, "looked at the clip")
    assert await store.append_incident_note(iid, "all clear", author="hermes")
    notes = (await store.get_incident(iid))["agent_notes"]
    assert [n["note"] for n in notes] == ["looked at the clip", "all clear"]
    assert notes[1]["author"] == "hermes"
    assert await store.append_incident_note("inc_nope", "x") is False


async def test_missing_incident_is_none(store):
    assert await store.get_incident(new_incident_id()) is None


# =================== transcripts + names ===================


async def test_transcript_search_and_prune(store):
    now = time.time()
    await store.add_transcript(text="Hello there, my name is Alec", ts=now)
    await store.add_transcript(text="the dog is barking", ts=now - 10 * 86400,
                               audio_path="/tmp/old.wav")
    assert len(await store.recent_transcripts()) == 2
    assert len(await store.search_transcripts("MY NAME")) == 1
    assert len(await store.search_transcripts("nothing here")) == 0

    paths = await store.prune_transcripts(older_than_days=5)
    assert paths == ["/tmp/old.wav"]
    assert len(await store.recent_transcripts()) == 1
    assert await store.prune_transcripts(0) == []


async def test_transcript_speaker_attribution(store):
    tid = await store.add_transcript(text="hi")
    await store.set_transcript_speaker(tid, "p1")
    assert len(await store.transcripts_for_person("p1")) == 1


async def test_name_evidence(store):
    await store.add_name_evidence(name="Alec", person_id="p1", confidence=0.9)
    await store.add_name_evidence(name="Sarah", confidence=0.5)
    assert len(await store.name_evidence_for("p1")) == 1
    assert len(await store.recent_name_evidence()) == 2


# =================== appearance ===================


async def test_appearance_roundtrip(store):
    await store.add_appearance(
        person_id="p1", camera_id="cam0", track_id=3,
        upper_color="navy", lower_color="tan",
        upper_lab=[50.0, 135.0, 104.0], lower_lab=[175.0, 134.0, 155.0],
        height_m=1.78, face_covered=True, covering_kind="mask",
        accessories=[{"kind": "backpack", "confidence": 0.7}],
    )
    rows = await store.appearance_for("p1")
    assert len(rows) == 1
    r = rows[0]
    assert r["upper_color"] == "navy"
    assert r["upper_lab"] == [50.0, 135.0, 104.0]
    assert r["face_covered"] is True
    assert r["accessories"][0]["kind"] == "backpack"


# =================== vehicles ===================


async def test_vehicle_upsert_matches_on_plate(store):
    a = await store.upsert_vehicle(plate="BD51SMR", plate_confidence=0.9, color="red")
    b = await store.upsert_vehicle(plate="BD51SMR", color="red")
    assert a == b, "the same plate must resolve to the same vehicle"
    assert (await store.find_vehicle_by_plate("BD51SMR"))["id"] == a


async def test_vehicle_upsert_never_erases_known_fields(store):
    vid = await store.upsert_vehicle(plate="AB12CDE", color="blue", make="Ford")
    await store.upsert_vehicle(vehicle_id=vid, color="blue")  # a plate-less sighting
    v = await store.get_vehicle(vid)
    assert v["plate"] == "AB12CDE", "a later sighting must not wipe the plate"
    assert v["make"] == "Ford"


async def test_vehicle_sightings(store):
    vid = await store.upsert_vehicle(plate="XY99ZZZ")
    await store.add_vehicle_sighting(vehicle_id=vid, camera_id="drive", ts=100.0)
    await store.add_vehicle_sighting(vehicle_id=vid, camera_id="drive", ts=200.0)
    sightings = await store.vehicle_sightings(vid)
    assert len(sightings) == 2
    assert (await store.last_vehicle_sighting(vid))["ts"] == 200.0
    assert len(await store.list_vehicles()) == 1


# =================== face views ===================


async def test_face_view_keeps_only_the_best_per_bin(store):
    _id, replaced = await store.upsert_face_view(
        person_id="p1", capture_path="a.jpg", bin_name="frontal", quality=0.4
    )
    assert replaced is True
    _id, replaced = await store.upsert_face_view(
        person_id="p1", capture_path="worse.jpg", bin_name="frontal", quality=0.2
    )
    assert replaced is False, "a lower-quality view must not displace a better one"
    _id, replaced = await store.upsert_face_view(
        person_id="p1", capture_path="best.jpg", bin_name="frontal", quality=0.9
    )
    assert replaced is True
    views = await store.face_views_for("p1")
    assert len(views) == 1
    assert views[0]["capture_path"] == "best.jpg"

    await store.upsert_face_view(
        person_id="p1", capture_path="l.jpg", bin_name="profile_l", quality=0.5
    )
    assert len(await store.face_views_for("p1")) == 2
    await store.clear_face_views("p1")
    assert await store.face_views_for("p1") == []


# =================== mode history ===================


async def test_mode_history(store):
    await store.add_mode_change(mode="home", source="user", ts=100.0)
    await store.add_mode_change(mode="sleep", source="schedule", ts=200.0)
    assert (await store.current_mode())["mode"] == "sleep"
    assert len(await store.recent_mode_history()) == 2
    with pytest.raises(ValueError):
        await store.add_mode_change(mode="home", source="telepathy")


# =================== integration with the person repo ===================


async def test_store_shares_the_repository_lock(repo, store):
    assert store.conn is repo.conn
    assert store._lock is repo._lock


async def test_intel_rows_survive_person_deletion(repo, store):
    pid = await repo.upsert_known("Temp", np.zeros(512, np.float32))
    await store.add_appearance(person_id=pid, upper_color="red")
    await repo.delete(pid)
    # Evidence must outlive the profile — no FK cascade on intel tables.
    assert len(await store.appearance_for(pid)) == 1
