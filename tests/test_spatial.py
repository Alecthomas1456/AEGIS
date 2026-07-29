"""Zones, floors, dwell, loitering."""
from backend.spatial import (
    DwellTracker,
    LoiteringDetector,
    PerimeterWatcher,
    ProximityDetector,
    floor_for,
    point_in_polygon,
    zone_for,
)
from backend.world import default_mock_world


SQUARE = [[0, 0], [4, 0], [4, 4], [0, 4]]
# Concave "C" shape.
CONCAVE = [[0, 0], [4, 0], [4, 1], [1, 1], [1, 3], [4, 3], [4, 4], [0, 4]]


def test_point_in_polygon_square():
    assert point_in_polygon((2, 2), SQUARE)
    assert not point_in_polygon((5, 2), SQUARE)
    assert not point_in_polygon((-1, -1), SQUARE)


def test_point_in_polygon_concave():
    assert point_in_polygon((0.5, 2), CONCAVE)  # inside the left bar
    assert not point_in_polygon((2.5, 2), CONCAVE)  # inside the notch -> outside


def test_floor_for_picks_band():
    w = default_mock_world()
    assert floor_for((0, 1.0, 0), w) == 0
    assert floor_for((0, 4.0, 0), w) == 1
    assert floor_for((0, -2.0, 0), w) == -1


def test_zone_for_mock_kitchen():
    w = default_mock_world()
    z = zone_for((0.0, 1.0, 3.0), w)
    assert z is not None and z.id == "kitchen"


def test_dwell_tracker_accumulates_and_transitions():
    dt = DwellTracker()
    assert dt.update("p1", "kitchen", 0, 100.0) is None  # first sighting
    assert dt.update("p1", "kitchen", 0, 110.0) is None  # same zone
    assert abs(dt.dwell_seconds("p1", "kitchen", 115.0) - 15.0) < 1e-6
    trans = dt.update("p1", "hallway2", 1, 120.0)
    assert trans is not None
    assert trans.from_zone == "kitchen"
    assert trans.to_zone == "hallway2"
    assert abs(trans.dwell_seconds - 20.0) < 1e-6


def test_loitering_fires_after_threshold_once():
    ld = LoiteringDetector(threshold_s=60.0)
    assert not ld.check("p1", "unknown", "kitchen", 30.0)
    assert ld.check("p1", "unknown", "kitchen", 61.0)
    assert not ld.check("p1", "unknown", "kitchen", 80.0)  # only once
    # Known persons never trip loitering.
    assert not ld.check("p2", "known", "kitchen", 999.0)


def test_proximity_groups_crowd():
    pd = ProximityDetector(radius=1.5, min_group=3)
    pos = {
        "a": (0.0, 0.0, 0.0),
        "b": (0.5, 0.0, 0.0),
        "c": (1.0, 0.0, 0.0),
        "far": (50.0, 0.0, 0.0),
    }
    groups = pd.groups(pos)
    assert len(groups) == 1
    assert set(groups[0]) == {"a", "b", "c"}


def test_perimeter_only_exterior_nonknown():
    w = default_mock_world()
    yard = next(z for z in w.zones if z.id == "back_yard")
    kitchen = next(z for z in w.zones if z.id == "kitchen")
    pw = PerimeterWatcher(cooldown_s=0.0)
    # daytime hours are inactive; use the watch window (after 21 / before 6).
    import time as _t

    night = _t.mktime(_t.struct_time((2026, 5, 19, 23, 0, 0, 0, 0, -1)))
    assert pw.check("p1", "unknown", yard, night)
    assert not pw.check("p1", "known", yard, night)
    assert not pw.check("p1", "unknown", kitchen, night)  # interior zone
