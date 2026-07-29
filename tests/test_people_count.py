"""Per-room people counting — the user's actual goal, and its anti-phantom rules.

``RoomPeopleFusion`` answers "how many people are in each room". Everything here
is a scripted scenario against the real ``compute()``, driven at the production
0.3 s tick through a virtual clock so the hold/persistence timers are exercised
honestly rather than slept through.

The rules being pinned (each one is a bug that actually shipped):

  * A PERSON is a persistent, coherent source — a steady breathing lock (still)
    or sustained motion (walking). A transient (picking up a cup, nudging a
    chair, a door) must count as ZERO. 2026-06-02.
  * One person heard by three boards is ONE person. Heart-rate values are never
    compared across boards, because the same body reads a different rate on each
    one — clustering them turned one user into three phantoms. 2026-06-02.
  * Leaving a room clears it immediately (room switch), while leaving the HOUSE
    is held briefly so a dropped packet doesn't blink the count.
  * Confidence is derived from the signal. It was once hard-coded to 0.85 and the
    user caught it; a constant here is a bug.
"""
from __future__ import annotations

import pytest

from backend.sensors import people as people_mod
from backend.sensors.people import RoomPeopleFusion
from backend.world import SensorSpec

TICK_S = 0.3          # matches main._fusion_broadcaster
CLEAR_SCORE = 1.0     # presence_score of an empty room
BUSY_SCORE = 2.6      # presence_score with a body nearby


class Clock:
    """Virtual clock swapped in for ``people.time`` so 8-second holds cost 0 ms."""

    def __init__(self, t0: float = 1_700_000_000.0):
        self.now = t0

    def time(self) -> float:
        return self.now

    def advance(self, dt: float) -> None:
        self.now += dt


class Cfg:
    def __init__(self, sensors):
        self.sensors = sensors


class State:
    def __init__(self):
        self.latest_sensor_scene = {}
        self.per_person_vitals = {}


def spec(node_id, room, x, z, floor=0, source="ruview://1"):
    return SensorSpec(
        node_id=node_id, source=source, name=room, room=room, floor=floor,
        firmware="ruview", ruview_node_id=abs(hash(node_id)) % 200 + 1,
        world_position=[x, 1.0, z],
    )


class House:
    """Three boards in three rooms — the user's real setup."""

    def __init__(self, sensors=None):
        self.clock = Clock()
        self.fusion = RoomPeopleFusion()
        self.state = State()
        self.cfg = Cfg(sensors or [
            spec("table", "Dining room", -1.1, 1.5),
            spec("kitchen", "Kitchen", -2.9, -0.9),
            spec("living", "Living room", -3.2, -6.4),
        ])

    def sense(self, node_id, *, present=False, breathing=None, heart=None,
              motion_energy=0.0, score=None):
        """What one board reports this tick."""
        self.state.latest_sensor_scene[node_id] = {
            "node_id": node_id,
            "present": present,
            "presence_score": score if score is not None else (
                BUSY_SCORE if present else CLEAR_SCORE),
            "motion_energy": motion_energy,
            "breathing_bpm": breathing,
            "heart_bpm": heart,
            "world_pos": [0.0, 1.0, 0.0],
            "ts": self.clock.now,
        }

    def clear_all(self):
        for s in self.cfg.sensors:
            self.sense(s.node_id)

    def tick(self, n=1):
        result = None
        for _ in range(n):
            result = self.fusion.compute(self.state, self.cfg)
            self.clock.advance(TICK_S)
            # Re-stamp so readings stay "fresh" as the virtual clock moves on.
            for snap in self.state.latest_sensor_scene.values():
                snap["ts"] = self.clock.now
            for entry in self.state.per_person_vitals.values():
                entry["ts"] = self.clock.now
        return result

    def rooms(self, result):
        return {r["room"]: r["count"] for r in result["rooms"]}


@pytest.fixture(autouse=True)
def virtual_clock(monkeypatch):
    """Every House gets its own clock; patch the module to read the active one."""
    holder = {}

    class Proxy:
        @staticmethod
        def time():
            return holder["clock"].now

    monkeypatch.setattr(people_mod, "time", Proxy)
    yield holder


@pytest.fixture
def house(virtual_clock):
    h = House()
    virtual_clock["clock"] = h.clock
    return h


# --- the scripted scenario --------------------------------------------------

def test_empty_house_counts_nobody(house):
    house.clear_all()
    result = house.tick(20)
    assert result["total"] == 0
    assert all(r["count"] == 0 for r in result["rooms"])
    assert all(not r["present"] for r in result["rooms"])


def test_one_person_sits_down_and_is_counted_once(house):
    """A still person with a clean respiration lock at the table board."""
    house.clear_all()
    house.tick(6)

    house.sense("table", present=True, breathing=14.5, heart=68.0)
    result = house.tick(12)

    assert result["total"] == 1
    assert house.rooms(result)["Dining room"] == 1
    person = next(r for r in result["rooms"] if r["room"] == "Dining room")["people"][0]
    assert person["breathing_bpm"] == 14.5
    assert person["activity"] in ("sitting", "standing", "sleeping")
    assert "breathing" in person["evidence"]
    assert person["is_estimate"] is True


def test_one_person_heard_by_three_boards_is_still_one_person(house):
    """REGRESSION (2026-06-02): one user read as THREE people.

    All three boards hear the same body and each reports its OWN, wildly
    different heart rate (the real capture was 19.7 / 11.5 / 11.3 br-min from one
    seated user). The board next to them locks every tick; the two through a
    wall catch only a flickery echo. The count must be 1 — and specifically the
    disagreeing rates must never be clustered into extra people.
    """
    house.clear_all()
    house.tick(6)
    result = None
    for i in range(24):
        house.sense("table", present=True, breathing=14.5, heart=68.0, score=2.8)
        # Through-wall bleed: intermittent lock, weaker signal, different rates.
        if i % 3 == 0:
            house.sense("kitchen", present=True, breathing=19.7, heart=88.0, score=1.7)
        else:
            house.sense("kitchen", present=True, score=1.5)
        if i % 4 == 0:
            house.sense("living", present=True, breathing=11.3, heart=60.0, score=1.6)
        else:
            house.sense("living", present=True, score=1.4)
        result = house.tick(1)

    assert result["total"] == 1, house.rooms(result)
    occupied = [r["room"] for r in result["rooms"] if r["count"] > 0]
    assert occupied == ["Dining room"]


def test_disagreeing_heart_rates_within_one_room_do_not_multiply_people(house):
    """The board itself resolves co-located people; near-equal rates on one board
    are the SAME body (RuView over-splits across subcarriers). Two clearly
    distinct rates on ONE board are two people, and only that board's own
    measurement is ever compared."""
    house.clear_all()
    house.tick(6)
    house.sense("table", present=True, breathing=14.5, heart=68.0)
    house.state.per_person_vitals["table"] = {
        "ts": house.clock.now, "count": 2,
        "people": [{"breathing_bpm": 14.5, "heart_bpm": 68.0},
                   {"breathing_bpm": 17.0, "heart_bpm": 95.0}],
    }
    result = house.tick(16)
    assert house.rooms(result)["Dining room"] == 2


def test_second_person_in_another_room_is_counted(house):
    """Two independent, strong, sustained locks = two people."""
    house.clear_all()
    house.tick(6)
    house.sense("table", present=True, breathing=14.5, heart=68.0)
    house.tick(12)

    house.sense("living", present=True, breathing=17.0, heart=80.0)
    result = house.tick(20)

    assert result["total"] == 2, house.rooms(result)
    counts = house.rooms(result)
    assert counts["Dining room"] == 1
    assert counts["Living room"] == 1
    # 2+ is honestly flagged as approximate on this hardware.
    assert result["approx"] is True


def test_both_leave_and_the_count_returns_to_zero(house):
    house.clear_all()
    house.tick(6)
    house.sense("table", present=True, breathing=14.5, heart=68.0)
    house.sense("living", present=True, breathing=17.0, heart=80.0)
    assert house.tick(20)["total"] == 2

    house.clear_all()
    # The count is HELD briefly so one dropped packet doesn't blink it...
    held = house.tick(2)
    assert held["total"] >= 1
    # ...and then genuinely drops. The full settle is the count hold plus the
    # rolling lock window draining (a board keeps "seeing" a person for a few
    # ticks after they leave, by design), so budget both plus margin.
    budget_s = people_mod._COUNT_HOLD_S + people_mod._LOCK_WIN * TICK_S + 3.0
    result = None
    for _ in range(int(budget_s / TICK_S)):
        result = house.tick(1)
        if result["total"] == 0:
            break
    assert result["total"] == 0, f"still {house.rooms(result)} after {budget_s:.0f}s"
    assert all(r["count"] == 0 for r in result["rooms"])


def test_walking_person_with_no_breathing_lock_still_counts(house):
    """Sustained motion is evidence too — a walking person is never invisible."""
    house.clear_all()
    house.tick(6)
    house.sense("kitchen", present=True, motion_energy=0.7)
    result = house.tick(20)

    assert result["total"] == 1
    kitchen = next(r for r in result["rooms"] if r["room"] == "Kitchen")
    assert kitchen["count"] == 1
    assert kitchen["motion"] == "active"
    assert "motion" in kitchen["people"][0]["evidence"]


# --- the anti-phantom cases -------------------------------------------------

def test_picking_up_a_cup_is_not_a_person(house):
    """THE persistence gate. A 2-tick disturbance with no sustained evidence
    must never become a person."""
    house.clear_all()
    house.tick(10)

    for _ in range(6):
        # ~0.6 s of motion, then quiet again — repeatedly.
        house.sense("kitchen", present=True, motion_energy=0.7)
        assert house.tick(2)["total"] == 0
        house.sense("kitchen")
        assert house.tick(12)["total"] == 0


def test_a_rearranged_object_that_settles_is_not_a_person(house):
    """Moving a chair spikes motion, then leaves an elevated-but-static level.
    No breathing, no sustained motion → nobody."""
    house.clear_all()
    house.tick(10)
    house.sense("living", present=True, motion_energy=0.7)
    house.tick(3)
    # Settled: still reads "present" from the changed RF, but nothing moves and
    # there is no respiration.
    house.sense("living", present=True, motion_energy=0.0, score=1.9)
    result = house.tick(25)
    assert result["total"] == 0, house.rooms(result)


def test_a_faint_echo_of_the_real_person_is_not_a_second_person(house):
    """Echo suppression: a far board catching a flickery lock of the SAME body
    must not become a second person."""
    house.clear_all()
    house.tick(6)
    house.sense("table", present=True, breathing=14.5, heart=68.0)
    for i in range(24):
        # The far board locks only intermittently — a faint echo.
        if i % 4 == 0:
            house.sense("living", present=True, breathing=15.0, heart=63.0, score=1.6)
        else:
            house.sense("living", present=True, score=1.4)
        result = house.tick(1)
    assert result["total"] == 1, house.rooms(result)


def test_a_pet_is_not_counted_as_a_person(house):
    """Pet-rate vitals are tagged and excluded from the people count."""
    house.clear_all()
    house.tick(6)
    house.state.per_person_vitals["living"] = {
        "ts": house.clock.now, "count": 1,
        "people": [{"breathing_bpm": 34.0, "heart_bpm": 140.0}],
    }
    house.sense("living", present=True, breathing=34.0, heart=140.0)
    result = house.tick(20)
    assert result["total"] == 0, house.rooms(result)


# --- honesty of the readout -------------------------------------------------

def test_confidence_is_derived_not_hardcoded(house):
    """REGRESSION: confidence was pinned at 0.85 and the user caught it."""
    house.clear_all()
    house.tick(6)
    house.sense("table", present=True, breathing=14.5, heart=68.0)

    seen = set()
    for _ in range(14):
        result = house.tick(1)
        for room in result["rooms"]:
            if room["count"]:
                seen.add(room["confidence"])
    assert len(seen) > 1, f"confidence never varied: {seen}"
    assert all(0.0 < c <= 0.97 for c in seen)


def test_mock_nodes_are_labelled_all_the_way_out(virtual_clock):
    """Simulated sensors must be flagged is_mock so a demo person can never be
    mistaken for a real detection."""
    h = House(sensors=[spec("demo", "Demo room", 0.0, 0.0, source="mocksensor://0")])
    virtual_clock["clock"] = h.clock
    h.clear_all()
    h.tick(6)
    h.sense("demo", present=True, breathing=15.0, heart=70.0)
    result = h.tick(14)
    room = next(r for r in result["rooms"] if r["room"] == "Demo room")
    assert room["count"] == 1
    assert room["is_mock"] is True
    assert room["people"][0]["is_mock"] is True
    assert result["tracks"][0]["is_mock"] is True


def test_walking_room_to_room_keeps_one_stable_track_and_clears_the_old_room(house):
    """REGRESSION: track keys were room-scoped, so walking from one room to
    another minted a NEW track id while the frontend kept the old figure alive
    for 2.5 s — ghost people piling up on the sensors. One person walking must
    be ONE continuous track, and the room they left must clear immediately."""
    house.clear_all()
    house.tick(6)

    keys: set[str] = set()
    totals: set[int] = set()

    # Sitting in the dining room. The first ticks read 0 while the persistence
    # gate accumulates evidence (that is the anti-phantom design); once counted,
    # the number must be rock-steady.
    for i in range(16):
        house.sense("table", present=True, breathing=14.5, heart=68.0, score=2.8)
        result = house.tick(1)
        keys.update(t["key"] for t in result["tracks"])
        if i >= 8:
            totals.add(result["total"])
    assert house.rooms(result)["Dining room"] == 1

    # Gets up and settles in the kitchen; the table board goes quiet.
    for _ in range(24):
        house.sense("table")
        house.sense("kitchen", present=True, breathing=14.5, heart=68.0, score=2.8)
        result = house.tick(1)
        keys.update(t["key"] for t in result["tracks"])

    counts = house.rooms(result)
    assert counts["Kitchen"] == 1
    assert counts["Dining room"] == 0, "the room they left must clear, not ghost"
    assert len(keys) == 1, f"walking minted extra track ids: {keys}"
    assert totals == {1}, f"the house count wobbled while one person sat: {totals}"


def test_node_maturity_reports_real_sample_counts(house):
    house.clear_all()
    house.tick(10)
    maturity = house.fusion.node_maturity()
    assert set(maturity) == {"table", "kitchen", "living"}
    for entry in maturity.values():
        assert entry["samples"] == 10
        assert entry["needed"] == people_mod._MATURE_CLEAR
        assert entry["mature"] is False
    house.tick(people_mod._MATURE_CLEAR)
    assert all(e["mature"] for e in house.fusion.node_maturity().values())


# --- what the count becomes in the person stream ----------------------------
#
# FusionEngine turns the room counts into PersonObjects on /ws/stream. These
# pin the contract the frontend and the MCP agent consume: additive provenance
# fields, stable ids, and multi-person RTI staying OFF until opted into.

class _Hub:
    def __init__(self):
        self.sent = []

    async def broadcast(self, channel, msg):
        self.sent.append((channel, msg))


class _Floor:
    def __init__(self, idx=0, y_min=0.0):
        self.idx, self.y_min = idx, y_min


class _FusionCfg(Cfg):
    def __init__(self, sensors):
        super().__init__(sensors)
        self.floors = [_Floor()]


class _Store:
    def __init__(self, cfg):
        self._cfg = cfg

    def get(self):
        return self._cfg


class _FusionState:
    def __init__(self, tracks):
        self.latest_sensor_scene = {}
        self.latest_scene = {}
        self.room_people = {"tracks": tracks}
        self.rti_tracker = None
        self.gait_store = None


def _track(key="f0#0", room="Dining room", **over):
    base = {
        "key": key, "x": -1.1, "z": 1.5, "floor": 0, "room": room, "zone": room,
        "motion": "still", "breathing_bpm": 14.5, "heart_bpm": 68.0,
        "kind": "person", "activity": "sitting", "confidence": 0.83,
        "evidence": ["breathing", "vitals"], "is_estimate": True, "is_mock": False,
    }
    base.update(over)
    return base


def _engine(tracks, sensors=None):
    from backend.sensors.fusion import FusionEngine

    cfg = _FusionCfg(sensors or [spec("table", "Dining room", -1.1, 1.5)])
    return FusionEngine(_FusionState(tracks), _Store(cfg), _Hub())


async def _persons(engine):
    await engine.tick()
    assert engine.hub.sent, "fusion emitted nothing"
    return engine.hub.sent[-1][1].persons


async def test_emitted_wifi_person_carries_confidence_evidence_and_is_estimate():
    persons = await _persons(_engine([_track()]))
    assert len(persons) == 1
    p = persons[0]
    assert p.source == "wifi"
    assert p.is_estimate is True, "a WiFi person is inferred, never observed"
    assert p.is_mock is False
    assert p.evidence == ["breathing", "vitals"]
    assert p.confidence == 0.83
    # Existing fields must keep their meaning — the contract is additive only.
    assert p.zone == "Dining room"
    assert p.breathing_bpm == 14.5
    assert p.bbox == (0.0, 0.0, 0.0, 0.0)


async def test_mock_sourced_person_is_labelled_is_mock():
    persons = await _persons(_engine([_track(is_mock=True)]))
    assert persons[0].is_mock is True


async def test_track_ids_are_stable_across_processes():
    """REGRESSION: track_id used hash() of a string, which Python salts per
    process — every restart renamed everyone. crc32 is deterministic."""
    from backend.sensors.fusion import WIFI_TRACK_BASE, _stable_track_id

    first = (await _persons(_engine([_track()])))[0].track_id
    second = (await _persons(_engine([_track()])))[0].track_id
    assert first == second == _stable_track_id("f0#0")
    assert first >= WIFI_TRACK_BASE
    # A precomputed value: if this changes, ids have silently moved.
    assert _stable_track_id("f0#0") == WIFI_TRACK_BASE + (
        __import__("zlib").crc32(b"f0#0") % 100_000
    )
    assert _stable_track_id("f0#0") != _stable_track_id("f0#1")


async def test_two_counted_people_become_two_figures():
    persons = await _persons(_engine([
        _track("f0#0", "Dining room"),
        _track("f0#1", "Living room", x=-3.2, z=-6.4, heart_bpm=95.0),
    ]))
    assert len(persons) == 2
    assert len({p.track_id for p in persons}) == 2


async def test_a_pet_is_emitted_as_a_pet_and_never_as_an_identity():
    persons = await _persons(_engine([_track(kind="pet", breathing_bpm=34.0,
                                             heart_bpm=140.0)]))
    assert persons[0].kind == "pet"
    assert persons[0].name == "PET"
    assert persons[0].person_id is None


async def test_multi_person_rti_is_off_by_default(monkeypatch):
    """The opt-in gate. With the default runtime, RTI can never add a person —
    behaviour is byte-for-byte what it was before multi-person came back."""
    from backend.runtime import RuntimeConfig
    from backend.sensors.fusion import FusionEngine
    from backend.sensors.localize import PersonEstimate

    rt = RuntimeConfig()
    assert rt.wifi_rti_max_people == 1

    engine = _engine([_track()])
    ghost = PersonEstimate(
        x=9.0, z=9.0, floor=0, occupancy=1, node_ids=[], dominant_node="rti0",
        room="", zone="", motion="active", breathing_bpm=None, heart_bpm=None,
        confidence=0.9, kind="person", contributors=[], evidence=["rti"],
    )
    assert FusionEngine._rti_max_people(rt) == 1
    assert engine._rti_supplement([], [ghost], rt) == []


async def test_multi_person_rti_adds_only_confident_well_separated_people():
    from backend.runtime import RuntimeConfig
    from backend.sensors.localize import PersonEstimate

    rt = RuntimeConfig()
    rt.wifi_rti_max_people = 3
    engine = _engine([_track()])

    def est(x, z, conf):
        return PersonEstimate(
            x=x, z=z, floor=0, occupancy=1, node_ids=[], dominant_node="rti",
            room="", zone="", motion="active", breathing_bpm=None,
            heart_bpm=None, confidence=conf, kind="person", contributors=[],
            evidence=["rti", "link_drop"],
        )

    counted = [est(0.0, 0.0, 0.8)]
    added = engine._rti_supplement(counted, [
        est(0.5, 0.5, 0.9),    # too close to someone already counted
        est(8.0, 8.0, 0.3),    # too uncertain
        est(8.0, 0.0, 0.75),   # a genuine, separate, confident mover
    ], rt)
    assert [(e.x, e.z) for e in added] == [(8.0, 0.0)]


async def test_camera_confirmation_shows_up_in_the_evidence():
    engine = _engine([_track()])
    engine.state.latest_scene = {"persons": [{
        "zone": "Dining room", "person_id": "p1", "name": "Alec", "status": "known",
    }]}
    # The camera is actively watching that zone, so its own avatar represents the
    # person — the WiFi figure is suppressed to avoid double-drawing.
    await engine.tick()
    assert not engine.hub.sent

    # Once the camera loses them, WiFi carries the identity forward.
    engine.state.latest_scene = {"persons": []}
    persons = await _persons(engine)
    assert persons[0].name == "Alec"
    assert persons[0].source == "fused"
    assert "camera" in persons[0].evidence
    assert persons[0].is_estimate is True


# --- the self-calibration readout -------------------------------------------
#
# There is no manual calibration. CalibrationStatus reports progress on the
# automatic learning and, crucially, states in plain English what is still
# missing — that text is what the UI shows instead of a "Calibrate" button.

class _CalState:
    def __init__(self, house, tracker=None):
        self.people_fusion = house.fusion
        self.rti_tracker = tracker
        self.world_store = _Store(house.cfg)


def _calibration(house, tracker=None):
    from backend.sensors.calibration import CalibrationStatus

    return CalibrationStatus(_CalState(house, tracker), house.cfg).snapshot(
        now=house.clock.now
    )


def test_calibration_starts_at_zero_and_says_what_is_missing(house):
    snap = _calibration(house)
    assert snap["overall_pct"] == 0
    assert snap["ready"] is False
    assert snap["manual_calibration_required"] is False
    assert snap["blocking"], "an uncalibrated layer must say what it needs"
    assert any("never reported" in b for b in snap["blocking"])


def test_calibration_reaches_ready_from_ordinary_activity(house):
    """No step-out, no empty room, no button — just time."""
    house.clear_all()
    house.tick(people_mod._MATURE_CLEAR + 4)
    snap = _calibration(house)
    assert snap["overall_pct"] == 100
    assert snap["ready"] is True
    assert snap["blocking"] == []
    assert "Calibrated" in snap["eta_hint"]


def test_calibration_reports_partial_progress_with_an_eta(house):
    house.clear_all()
    house.tick(10)
    snap = _calibration(house)
    assert 0 < snap["overall_pct"] < 100
    assert all(n["baseline_samples"] == 10 for n in snap["per_node"])
    assert all(n["needed"] == people_mod._MATURE_CLEAR for n in snap["per_node"])
    assert any("more of ordinary room data" in b for b in snap["blocking"])
    assert "seconds" in snap["eta_hint"] or "minute" in snap["eta_hint"]


def test_calibration_names_a_board_that_has_gone_quiet(house):
    house.clear_all()
    house.tick(people_mod._MATURE_CLEAR + 4)
    # The kitchen board loses power; the others keep reporting.
    for _ in range(60):
        house.sense("table")
        house.sense("living")
        house.state.latest_sensor_scene.pop("kitchen", None)
        house.tick(1)

    snap = _calibration(house)
    assert snap["ready"] is False
    quiet = [b for b in snap["blocking"] if "Kitchen" in b]
    assert quiet and "not been heard from" in quiet[0], snap["blocking"]
    # A silent board contributes 0% rather than hiding behind the healthy ones.
    assert snap["overall_pct"] < 100
    kitchen = next(n for n in snap["per_node"] if n["room"] == "Kitchen")
    assert kitchen["reporting"] is False


def test_calibration_flags_boards_that_were_never_placed(virtual_clock):
    h = House(sensors=[spec("table", "Dining room", -1.1, 1.5),
                       spec("floating", "Spare room", 0.0, 0.0)])
    virtual_clock["clock"] = h.clock
    h.clear_all()
    h.tick(people_mod._MATURE_CLEAR + 4)
    snap = _calibration(h)
    assert any("Place Spare room" in b for b in snap["blocking"]), snap["blocking"]
    assert snap["rti"]["geometry_known"] is False
    assert snap["rti"]["geometry_source"] == "unplaced"


def test_calibration_reports_link_maturity_when_rti_is_on(house, monkeypatch):
    from backend.runtime import RuntimeConfig
    from backend.sensors import calibration as cal_mod

    rt = RuntimeConfig()
    rt.wifi_rti_enabled = True
    monkeypatch.setattr("backend.runtime.get_runtime", lambda: rt)

    house.clear_all()
    house.tick(people_mod._MATURE_CLEAR + 4)

    from tests.test_rti import RING_6, Mesh

    mesh = Mesh(RING_6)
    for _ in range(5):          # partially learned links
        mesh.solve()
    snap = _calibration(house, mesh.tracker)

    assert snap["rti"]["links_total"] == 15
    assert snap["rti"]["links_mature"] == 0
    assert snap["rti"]["multi_person_capable"] is True
    assert any("board-to-board links" in b for b in snap["blocking"]), snap["blocking"]
    assert all(link["needed"] > 0 for link in snap["per_link"])
    assert cal_mod._READY_PCT <= 100
