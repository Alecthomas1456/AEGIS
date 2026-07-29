"""The incident bus — persistence, dedup, mode-driven severity, and the
long-poll wake-up path an MCP agent parks on."""
from __future__ import annotations

import asyncio

import pytest

from backend.incidents import IncidentBus
from backend.modes import ModeManager, ScheduleLearner
from backend.persons.repository import PersonRepository


class FakeHub:
    def __init__(self):
        self.sent: list[dict] = []

    async def broadcast(self, channel, msg):
        self.sent.append({"channel": channel, "msg": msg})


class FakeGate:
    def __init__(self):
        self.fired: list[tuple] = []

    async def fire(self, text, photo=None, *, kind="alert", severity="medium"):
        self.fired.append((text, photo, kind, severity))


@pytest.fixture()
async def bus(tmp_path):
    repo = await PersonRepository.create(tmp_path / "test.db")
    modes = ModeManager(path=tmp_path / "mode.json",
                        learner=ScheduleLearner(tmp_path / "hist.json"))
    b = IncidentBus(repo, hub=FakeHub(), gate=FakeGate(), mode_manager=modes)
    yield b
    await repo.close()


@pytest.mark.asyncio
async def test_raise_persists_and_broadcasts(bus):
    inc = await bus.raise_incident(
        "unknown_person", title="Someone at the door", camera_id="cam_front",
    )
    assert inc is not None
    assert inc.id.startswith("inc_")

    stored = await bus.get(inc.id)
    assert stored is not None
    assert stored.title == "Someone at the door"
    assert stored.status == "open"

    assert bus.hub.sent, "incident was not broadcast"
    assert bus.hub.sent[0]["msg"]["type"] == "incident"


@pytest.mark.asyncio
async def test_severity_comes_from_the_active_mode(bus):
    a = await bus.raise_incident("unknown_person", title="stranger",
                                 camera_id="cam_a")
    bus.modes.set("sleep")
    # Different camera so the dedupe window does not swallow it.
    b = await bus.raise_incident("unknown_person", title="stranger",
                                 camera_id="cam_b")
    assert a is not None and b is not None
    from backend.modes import severity_at_least
    assert severity_at_least(b.severity, a.severity)
    assert b.severity != a.severity
    assert b.mode == "sleep"


@pytest.mark.asyncio
async def test_explicit_severity_overrides_policy(bus):
    inc = await bus.raise_incident("manual", title="test", severity="critical")
    assert inc is not None and inc.severity == "critical"


@pytest.mark.asyncio
async def test_repeat_detection_is_deduplicated(bus):
    """A person standing in frame must not produce one incident per tick."""
    first = await bus.raise_incident("unknown_person", title="stranger",
                                     camera_id="cam_front", person_ids=["p1"])
    second = await bus.raise_incident("unknown_person", title="stranger",
                                      camera_id="cam_front", person_ids=["p1"])
    assert first is not None
    assert second is None, "duplicate incident was not folded into the first"

    # ...but it is recorded as a recurrence on the original.
    stored = await bus.get(first.id)
    assert any("recurred" in n["text"] for n in stored.agent_notes)

    assert len(await bus.list(limit=50)) == 1


@pytest.mark.asyncio
async def test_distinct_events_are_not_deduplicated(bus):
    """Two different things happening are two incidents.

    Regression: the dedupe key ignored the title, so an agent raising a
    follow-up incident had it silently swallowed by an unrelated earlier one
    of the same kind — and no waiter was woken for it.
    """
    a = await bus.raise_incident("manual", title="Back gate left open")
    b = await bus.raise_incident("manual", title="Vehicle idling on the street")
    assert a is not None
    assert b is not None and b.id != a.id


@pytest.mark.asyncio
async def test_a_second_distinct_incident_still_wakes_a_waiter(bus):
    await bus.raise_incident("manual", title="First thing")
    waiter = asyncio.create_task(bus.wait(timeout=5.0))
    await asyncio.sleep(0.05)
    raised = await bus.raise_incident("manual", title="Second, different thing")
    got = await asyncio.wait_for(waiter, timeout=2.0)
    assert [i.id for i in got] == [raised.id]


@pytest.mark.asyncio
async def test_different_camera_is_not_a_duplicate(bus):
    a = await bus.raise_incident("unknown_person", title="s", camera_id="cam_a")
    b = await bus.raise_incident("unknown_person", title="s", camera_id="cam_b")
    assert a is not None and b is not None


@pytest.mark.asyncio
async def test_unknown_kind_is_recorded_not_dropped(bus):
    inc = await bus.raise_incident("alien_invasion", title="?")
    assert inc is not None and inc.kind == "manual"


@pytest.mark.asyncio
async def test_status_transitions(bus):
    inc = await bus.raise_incident("manual", title="test")
    assert inc is not None

    await bus.set_status(inc.id, "acknowledged", by="alec")
    assert (await bus.get(inc.id)).status == "acknowledged"
    # Acknowledged still counts as open — it is being worked, not finished.
    assert len(await bus.list(status="open")) == 1

    await bus.set_status(inc.id, "resolved")
    assert len(await bus.list(status="open")) == 0

    with pytest.raises(ValueError):
        await bus.set_status(inc.id, "banana")


@pytest.mark.asyncio
async def test_notes_and_evidence_accumulate(bus):
    inc = await bus.raise_incident("manual", title="test")
    await bus.add_note(inc.id, "hermes", "reviewed 12 frames; it is the postman")
    await bus.attach_evidence(inc.id, ["captures/a.jpg", "captures/b.jpg"])
    await bus.attach_evidence(inc.id, ["captures/a.jpg"])  # idempotent

    stored = await bus.get(inc.id)
    assert any(n["author"] == "hermes" for n in stored.agent_notes)
    assert stored.evidence == ["captures/a.jpg", "captures/b.jpg"]


@pytest.mark.asyncio
async def test_filtering(bus):
    await bus.raise_incident("manual", title="a", severity="low")
    await bus.raise_incident("fall", title="b", severity="critical")

    assert len(await bus.list(kind="fall")) == 1
    assert len(await bus.list(min_severity="high")) == 1
    assert len(await bus.list(min_severity="info")) == 2


# ------------------------------------------------------- the wake-up path


@pytest.mark.asyncio
async def test_wait_returns_immediately_on_backlog(bus):
    inc = await bus.raise_incident("manual", title="already happened")
    got = await bus.wait(since=inc.ts - 10, timeout=1.0)
    assert [i.id for i in got] == [inc.id]


@pytest.mark.asyncio
async def test_wait_blocks_then_wakes_on_a_new_incident(bus):
    """This is the 3am path: an agent is parked, and an incident wakes it."""
    waiter = asyncio.create_task(bus.wait(timeout=5.0))
    await asyncio.sleep(0.05)
    assert bus.waiter_count == 1

    raised = await bus.raise_incident("masked_person", title="covered face")
    got = await asyncio.wait_for(waiter, timeout=2.0)

    assert [i.id for i in got] == [raised.id]
    assert bus.waiter_count == 0


@pytest.mark.asyncio
async def test_wait_times_out_quietly(bus):
    got = await bus.wait(timeout=1.0)
    assert got == []
    assert bus.waiter_count == 0


@pytest.mark.asyncio
async def test_wait_respects_a_severity_floor(bus):
    waiter = asyncio.create_task(bus.wait(timeout=2.0, min_severity="high"))
    await asyncio.sleep(0.05)
    await bus.raise_incident("manual", title="trivial", severity="info")
    got = await asyncio.wait_for(waiter, timeout=3.0)
    assert got == [], "a low-severity incident should not wake a high-severity waiter"


@pytest.mark.asyncio
async def test_many_waiters_all_wake(bus):
    waiters = [asyncio.create_task(bus.wait(timeout=5.0)) for _ in range(4)]
    await asyncio.sleep(0.05)
    assert bus.waiter_count == 4

    await bus.raise_incident("manual", title="broadcast to all")
    results = await asyncio.wait_for(asyncio.gather(*waiters), timeout=3.0)
    assert all(len(r) == 1 for r in results)


@pytest.mark.asyncio
async def test_notification_respects_the_mode_floor(bus):
    bus.modes.set("sleep")           # notify_floor = high
    await bus.raise_incident("manual", title="quiet", severity="low")
    assert bus.gate.fired == []

    await bus.raise_incident("weapon", title="loud", severity="critical")
    assert len(bus.gate.fired) == 1
    # High/critical must be sent at a severity the gate lets past quiet hours.
    assert bus.gate.fired[0][3] == "high"
