"""Heatmap + zone-visit + stats repository aggregates."""
import time

import pytest

from backend.persons.repository import PersonRepository


@pytest.fixture
async def repo(tmp_path):
    r = await PersonRepository.create(tmp_path / "t.db")
    yield r
    await r.close()


async def test_bump_and_read_heatmap(repo):
    await repo.bump_heatmap_cell(0, 2, 3)
    await repo.bump_heatmap_cell(0, 2, 3, amount=4)
    await repo.bump_heatmap_cell(1, 0, 0)
    f0 = await repo.heatmap_for_floor(0)
    assert {(c["gx"], c["gz"], c["count"]) for c in f0} == {(2, 3, 5)}
    f1 = await repo.heatmap_for_floor(1)
    assert f1 == [{"gx": 0, "gz": 0, "count": 1}]
    assert await repo.heatmap_for_floor(9) == []


async def test_batch_bump(repo):
    await repo.bump_heatmap_cells([(0, 1, 1, 2), (0, 1, 1, 3), (-1, 5, 5, 1)])
    f0 = await repo.heatmap_for_floor(0)
    assert f0 == [{"gx": 1, "gz": 1, "count": 5}]
    assert sorted(await repo.heatmap_floors()) == [-1, 0]


async def test_zone_visit_lifecycle_and_timeline(repo):
    now = time.time()
    await repo.start_zone_visit("p1", "kitchen", 0, "cam_mock_0", now)
    await repo.end_zone_visit("p1", "kitchen", now + 30, 30.0)
    await repo.start_zone_visit("p1", "hallway2", 1, "cam_mock_2", now + 40)
    tl = await repo.zone_timeline_for("p1")
    assert len(tl) == 2
    # Most recent first.
    assert tl[0]["zone"] == "hallway2"
    assert tl[1]["zone"] == "kitchen"
    assert abs(tl[1]["dwell_seconds"] - 30.0) < 1e-6
    hist = await repo.zone_history("kitchen", hours=1)
    assert len(hist) == 1 and hist[0]["person_id"] == "p1"


async def test_stats_aggregates(repo):
    await repo.log_event("info", "detection", "x")
    await repo.log_event("warn", "detection", "y")
    await repo.start_zone_visit("p1", "kitchen", 0, "cam0", time.time())
    await repo.end_zone_visit("p1", "kitchen", time.time() + 10, 10.0)
    s = await repo.stats_aggregates()
    assert s["events_today"] >= 2
    assert s["most_active_zone"] == "kitchen"
    assert len(s["hourly"]) == 24
    assert s["avg_dwell_seconds"] >= 10.0
    assert "unknown_rate" in s
