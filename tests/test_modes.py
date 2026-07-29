"""Security-mode policy and schedule learning."""
from __future__ import annotations

import time

import pytest

from backend.modes import (
    MODES,
    ModeManager,
    ScheduleLearner,
    bump,
    policy_for,
    severity_at_least,
)


def test_every_mode_has_a_policy():
    for m in MODES:
        p = policy_for(m)
        assert p.mode == m
        assert p.label and p.description


def test_unknown_mode_falls_back_to_home():
    assert policy_for("nonsense").mode == "home"


def test_severity_ordering():
    assert severity_at_least("high", "medium")
    assert severity_at_least("medium", "medium")
    assert not severity_at_least("low", "medium")


def test_bump_saturates_at_critical():
    assert bump("critical", 3) == "critical"
    assert bump("info", -5) == "info"
    assert bump("low") == "medium"


# ------------------------------------------------------- the actual policy


def test_stranger_indoors_is_worse_asleep_than_awake():
    home = policy_for("home").severity_for("unknown_person", known_person=False)
    sleep = policy_for("sleep").severity_for("unknown_person", known_person=False)
    assert severity_at_least(sleep, "high")
    assert not severity_at_least(home, "high")


def test_family_at_home_is_not_an_event():
    for mode in ("home", "sleep"):
        sev = policy_for(mode).severity_for("unknown_person", known_person=True)
        assert sev == "info", f"{mode} escalated a known person"


def test_away_treats_any_person_indoors_as_intrusion():
    sev = policy_for("away").severity_for("person_detected", known_person=False,
                                          indoors=True)
    assert severity_at_least(sev, "high")


def test_away_does_not_escalate_someone_outside():
    inside = policy_for("away").severity_for("person_detected", indoors=True)
    outside = policy_for("away").severity_for("person_detected", indoors=False)
    assert severity_at_least(inside, outside)
    assert inside != outside


def test_covered_face_escalates():
    plain = policy_for("home").severity_for("unknown_person")
    covered = policy_for("home").severity_for("unknown_person", face_covered=True)
    assert severity_at_least(covered, plain) and covered != plain


def test_disarmed_still_reports_life_safety():
    p = policy_for("disarmed")
    assert severity_at_least(p.severity_for("fall"), "high")
    assert severity_at_least(p.severity_for("weapon"), "high")
    # ...but stays quiet about everything else.
    assert p.severity_for("unknown_person") == "info"
    assert p.severity_for("loitering") == "info"


def test_notify_floor_gates_notifications():
    sleep = policy_for("sleep")
    assert sleep.should_notify("critical")
    assert not sleep.should_notify("low")
    # Vacation is deliberately noisy — you are not there to check yourself.
    assert policy_for("vacation").should_notify("low")


# ------------------------------------------------------------- the manager


@pytest.fixture()
def manager(tmp_path):
    return ModeManager(path=tmp_path / "mode.json",
                       learner=ScheduleLearner(tmp_path / "history.json"))


def test_defaults_to_home(manager):
    assert manager.mode == "home"


def test_set_mode_persists_and_notifies(manager, tmp_path):
    seen = []
    manager.subscribe(lambda *a: seen.append(a))
    manager.set("away", source="user")

    assert manager.mode == "away"
    assert seen == [("home", "away", "user", "")]

    reloaded = ModeManager(path=tmp_path / "mode.json",
                           learner=ScheduleLearner(tmp_path / "history.json"))
    assert reloaded.mode == "away"


def test_setting_the_same_mode_is_a_no_op(manager):
    seen = []
    manager.subscribe(lambda *a: seen.append(a))
    manager.set("home")
    assert seen == []


def test_invalid_mode_rejected(manager):
    with pytest.raises(ValueError):
        manager.set("paranoid")


def test_a_broken_listener_cannot_block_a_mode_change(manager):
    def explode(*_a):
        raise RuntimeError("listener is broken")

    manager.subscribe(explode)
    manager.set("sleep")
    assert manager.mode == "sleep"


# ------------------------------------------------------- schedule learning


def test_no_suggestions_without_enough_history(tmp_path):
    learner = ScheduleLearner(tmp_path / "h.json")
    for _ in range(20):
        learner.record("sleep")
    suggestions, blocking = learner.suggestions()
    assert suggestions == []
    assert blocking and "days" in blocking[0]


def test_learns_a_consistent_bedtime(tmp_path):
    """Three weeks of switching to Sleep at ~23:05 should be noticed."""
    learner = ScheduleLearner(tmp_path / "h.json")
    now = time.time()
    for day in range(21):
        # Walk back day by day, landing each at roughly 23:05 local time.
        base = now - (20 - day) * 86400
        lt = time.localtime(base)
        stamp = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 23, 5, 0,
                             lt.tm_wday, lt.tm_yday, lt.tm_isdst))
        learner._transitions.append(_mk(stamp))
    suggestions, _ = learner.suggestions()
    sleep_suggestions = [s for s in suggestions if s.mode == "sleep"]
    assert sleep_suggestions, "expected a bedtime suggestion"
    s = sleep_suggestions[0]
    assert s.hour == 23
    assert s.confidence >= 0.6
    assert s.samples >= 6


def test_irregular_history_produces_no_suggestion(tmp_path):
    learner = ScheduleLearner(tmp_path / "h.json")
    now = time.time()
    for day in range(21):
        base = now - (20 - day) * 86400
        lt = time.localtime(base)
        # Scatter the hour all over the clock — no routine to find.
        hour = (day * 7) % 24
        stamp = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, 0, 0,
                             lt.tm_wday, lt.tm_yday, lt.tm_isdst))
        learner._transitions.append(_mk(stamp))
    suggestions, blocking = learner.suggestions()
    assert [s for s in suggestions if s.mode == "sleep"] == []
    assert blocking


def _mk(ts: float):
    from backend.modes import _Transition

    return _Transition(ts=ts, mode="sleep", source="user")
