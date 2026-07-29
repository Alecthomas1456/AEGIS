"""Security modes and the policy that turns a detection into an incident.

A detection on its own means nothing. "A person is in the living room" is
unremarkable at 7pm in `home` mode and is the single most important fact in the
house at 3am in `sleep` mode. Severity therefore lives here, keyed on the active
mode, rather than being hardcoded at each detection site.

`ScheduleLearner` watches when modes actually change and can *suggest* a
routine. It only ever suggests until the user opts into `auto_mode_enabled`,
and it refuses to suggest anything at all from thin data.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal

log = logging.getLogger("aegis.modes")

Mode = Literal["disarmed", "home", "away", "sleep", "vacation"]
Severity = Literal["info", "low", "medium", "high", "critical"]

MODES: tuple[Mode, ...] = ("disarmed", "home", "away", "sleep", "vacation")

_SEVERITY_ORDER: dict[Severity, int] = {
    "info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4,
}


def severity_at_least(value: Severity, floor: Severity) -> bool:
    return _SEVERITY_ORDER[value] >= _SEVERITY_ORDER[floor]


def bump(value: Severity, steps: int = 1) -> Severity:
    order = list(_SEVERITY_ORDER)
    idx = min(len(order) - 1, max(0, _SEVERITY_ORDER[value] + steps))
    return order[idx]  # type: ignore[return-value]


@dataclass(frozen=True)
class ModePolicy:
    """How one mode treats the world."""

    mode: Mode
    label: str
    description: str
    # Baseline severity per incident kind. Anything absent defaults to "info".
    base: dict[str, Severity]
    # Minimum severity that reaches the user as a notification.
    notify_floor: Severity
    # An unrecognised face indoors is escalated by this many steps.
    unknown_escalation: int = 0
    # Any person at all indoors is treated as an intrusion (nobody should be home).
    empty_house: bool = False
    # Record audio for transcription while this mode is active.
    record_audio: bool = True
    # Keep motion clips for longer (seconds), 0 = use the global default.
    clip_retention_override_days: int = 0

    def severity_for(self, kind: str, *, known_person: bool = False,
                     indoors: bool = True, face_covered: bool = False,
                     armed_zone: bool = False) -> Severity:
        """Decide how serious a detection is under this mode."""
        sev: Severity = self.base.get(kind, "info")

        if self.mode == "disarmed":
            # Life-safety still reports; everything else is logged quietly.
            return sev if kind in ("fall", "weapon", "audio_alarm") else "info"

        if known_person and kind in ("unknown_person", "person_detected", "occupancy_anomaly"):
            # Family being home is not an event.
            return "info"

        if self.empty_house and indoors and kind in ("person_detected", "unknown_person"):
            sev = bump(sev, 2)

        if not known_person and self.unknown_escalation:
            sev = bump(sev, self.unknown_escalation)

        if face_covered:
            # Deliberately concealing your face on someone else's property is
            # the strongest single behavioural signal we have.
            sev = bump(sev, 1)

        if armed_zone:
            sev = bump(sev, 1)

        return sev

    def should_notify(self, severity: Severity) -> bool:
        return severity_at_least(severity, self.notify_floor)


_POLICIES: dict[Mode, ModePolicy] = {
    "disarmed": ModePolicy(
        mode="disarmed",
        label="Disarmed",
        description="Recording and recognising, but nothing raises an alarm.",
        base={"fall": "high", "weapon": "critical", "audio_alarm": "high"},
        notify_floor="high",
        record_audio=False,
    ),
    "home": ModePolicy(
        mode="home",
        label="Home",
        description="You're in. Strangers indoors and perimeter activity matter.",
        base={
            "person_detected": "info",
            "unknown_person": "medium",
            "masked_person": "high",
            "watchlist": "high",
            "loitering": "medium",
            "perimeter": "low",
            "forced_entry": "critical",
            "weapon": "critical",
            "fall": "high",
            "occupancy_anomaly": "low",
            "vehicle": "info",
            "audio_alarm": "medium",
        },
        notify_floor="medium",
        unknown_escalation=0,
    ),
    "away": ModePolicy(
        mode="away",
        label="Away",
        description="Nobody should be inside. Any person indoors is an intrusion.",
        base={
            "person_detected": "medium",
            "unknown_person": "high",
            "masked_person": "critical",
            "watchlist": "critical",
            "loitering": "medium",
            "perimeter": "medium",
            "forced_entry": "critical",
            "weapon": "critical",
            "fall": "high",
            "occupancy_anomaly": "medium",
            "vehicle": "low",
            "audio_alarm": "high",
        },
        notify_floor="medium",
        unknown_escalation=1,
        empty_house=True,
    ),
    "sleep": ModePolicy(
        mode="sleep",
        label="Sleep",
        description="Household asleep. Strangers indoors wake you; family does not.",
        base={
            "person_detected": "info",
            "unknown_person": "high",
            "masked_person": "critical",
            "watchlist": "critical",
            "loitering": "high",
            "perimeter": "medium",
            "forced_entry": "critical",
            "weapon": "critical",
            "fall": "critical",
            "occupancy_anomaly": "medium",
            "vehicle": "low",
            "audio_alarm": "critical",
        },
        notify_floor="high",
        unknown_escalation=1,
    ),
    "vacation": ModePolicy(
        mode="vacation",
        label="Vacation",
        description="Away, for days. Everything is escalated and kept for longer.",
        base={
            "person_detected": "high",
            "unknown_person": "critical",
            "masked_person": "critical",
            "watchlist": "critical",
            "loitering": "high",
            "perimeter": "high",
            "forced_entry": "critical",
            "weapon": "critical",
            "fall": "high",
            "occupancy_anomaly": "high",
            "vehicle": "medium",
            "audio_alarm": "critical",
        },
        notify_floor="low",
        unknown_escalation=1,
        empty_house=True,
        clip_retention_override_days=60,
    ),
}


def policy_for(mode: str) -> ModePolicy:
    return _POLICIES.get(mode, _POLICIES["home"])  # type: ignore[arg-type]


def all_policies() -> list[dict]:
    return [
        {
            "mode": p.mode,
            "label": p.label,
            "description": p.description,
            "notify_floor": p.notify_floor,
            "empty_house": p.empty_house,
            "records_audio": p.record_audio,
        }
        for p in _POLICIES.values()
    ]


# --------------------------------------------------------------------------
# Schedule learning
# --------------------------------------------------------------------------

_MIN_DAYS = 14          # never suggest from less than two weeks of history
_MIN_SAMPLES = 6        # ...and at least this many observations of the transition
_HOUR_TOLERANCE = 1.5   # transitions within this many hours cluster together


@dataclass
class _Transition:
    ts: float
    mode: Mode
    source: str


@dataclass
class ScheduleSuggestion:
    mode: Mode
    weekday_kind: str          # "weekday" | "weekend" | "daily"
    hour: int
    minute: int
    samples: int
    confidence: float
    text: str

    def to_dict(self) -> dict:
        return {
            "mode": self.mode,
            "weekday_kind": self.weekday_kind,
            "hour": self.hour,
            "minute": self.minute,
            "samples": self.samples,
            "confidence": round(self.confidence, 3),
            "text": self.text,
        }


class ScheduleLearner:
    """Learns when the household actually changes mode.

    Deliberately conservative: with fewer than `_MIN_DAYS` of history or
    `_MIN_SAMPLES` observations of a given transition it returns nothing and
    says why, rather than inventing a routine from three data points.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._transitions: list[_Transition] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text())
            self._transitions = [
                _Transition(ts=float(t["ts"]), mode=t["mode"], source=t.get("source", "user"))
                for t in raw.get("transitions", [])
            ]
        except (OSError, ValueError, KeyError) as e:
            log.warning("schedule history unreadable (%s) — starting fresh", e)
            self._transitions = []

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({
                "transitions": [
                    {"ts": t.ts, "mode": t.mode, "source": t.source}
                    for t in self._transitions[-4000:]
                ]
            }, indent=2))
        except OSError as e:
            log.warning("could not persist schedule history: %s", e)

    def record(self, mode: Mode, source: str = "user") -> None:
        self._transitions.append(_Transition(ts=time.time(), mode=mode, source=source))
        self.save()

    @property
    def days_observed(self) -> float:
        if len(self._transitions) < 2:
            return 0.0
        return (self._transitions[-1].ts - self._transitions[0].ts) / 86400.0

    def suggestions(self) -> tuple[list[ScheduleSuggestion], list[str]]:
        """Return (suggestions, blocking_reasons)."""
        blocking: list[str] = []
        days = self.days_observed
        if days < _MIN_DAYS:
            blocking.append(
                f"needs about {_MIN_DAYS} days of history to spot a routine "
                f"({days:.0f} so far)"
            )
            return [], blocking

        # Bucket user-initiated transitions by (mode, weekday-kind).
        buckets: dict[tuple[Mode, str], list[float]] = {}
        for t in self._transitions:
            if t.source != "user":
                continue
            lt = time.localtime(t.ts)
            kind = "weekend" if lt.tm_wday >= 5 else "weekday"
            hour_frac = lt.tm_hour + lt.tm_min / 60.0
            buckets.setdefault((t.mode, kind), []).append(hour_frac)

        out: list[ScheduleSuggestion] = []
        for (mode, kind), hours in sorted(buckets.items()):
            if len(hours) < _MIN_SAMPLES:
                continue
            cluster = _tightest_cluster(hours, _HOUR_TOLERANCE)
            if cluster is None:
                continue
            centre, members = cluster
            if len(members) < _MIN_SAMPLES:
                continue
            confidence = len(members) / len(hours)
            if confidence < 0.6:
                continue
            hh = int(centre)
            mm = int(round((centre - hh) * 60))
            if mm == 60:
                hh, mm = (hh + 1) % 24, 0
            out.append(ScheduleSuggestion(
                mode=mode,
                weekday_kind=kind,
                hour=hh,
                minute=mm,
                samples=len(members),
                confidence=confidence,
                text=(f"You normally switch to {policy_for(mode).label} around "
                      f"{hh:02d}:{mm:02d} on a {kind}."),
            ))

        if not out:
            blocking.append("no consistent pattern yet — mode changes are still irregular")
        return out, blocking


def _tightest_cluster(values: Iterable[float], tolerance: float) -> tuple[float, list[float]] | None:
    """Largest group of values within `tolerance` of each other, and its centre."""
    vals = sorted(values)
    if not vals:
        return None
    best: list[float] = []
    for i, anchor in enumerate(vals):
        group = [v for v in vals[i:] if v - anchor <= tolerance]
        if len(group) > len(best):
            best = group
    if not best:
        return None
    return sum(best) / len(best), best


# --------------------------------------------------------------------------
# Live mode state
# --------------------------------------------------------------------------

@dataclass
class ModeManager:
    """Holds the active mode and notifies listeners on change."""

    path: Path
    learner: ScheduleLearner
    _mode: Mode = "home"
    _since: float = field(default_factory=time.time)
    _listeners: list = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text())
                m = raw.get("mode")
                if m in MODES:
                    self._mode = m
                    self._since = float(raw.get("since", time.time()))
            except (OSError, ValueError) as e:
                log.warning("mode state unreadable (%s) — defaulting to home", e)

    @property
    def mode(self) -> Mode:
        return self._mode

    @property
    def policy(self) -> ModePolicy:
        return policy_for(self._mode)

    @property
    def since(self) -> float:
        return self._since

    def subscribe(self, fn) -> None:
        self._listeners.append(fn)

    def set(self, mode: str, *, source: str = "user", note: str = "") -> ModePolicy:
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}; expected one of {', '.join(MODES)}")
        if mode == self._mode:
            return self.policy
        prev = self._mode
        self._mode = mode  # type: ignore[assignment]
        self._since = time.time()
        self._persist()
        self.learner.record(self._mode, source=source)
        log.info("security mode %s → %s (%s)%s", prev, mode, source,
                 f": {note}" if note else "")
        for fn in list(self._listeners):
            try:
                fn(prev, self._mode, source, note)
            except Exception as e:  # noqa: BLE001 - a bad listener must not block a mode change
                log.warning("mode listener failed: %s", e, exc_info=True)
        return self.policy

    def _persist(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"mode": self._mode, "since": self._since}))
        except OSError as e:
            log.warning("could not persist mode: %s", e)

    def snapshot(self) -> dict:
        suggestions, blocking = self.learner.suggestions()
        return {
            "mode": self._mode,
            "label": self.policy.label,
            "description": self.policy.description,
            "since": self._since,
            "policy": {
                "notify_floor": self.policy.notify_floor,
                "empty_house": self.policy.empty_house,
                "records_audio": self.policy.record_audio,
                "unknown_escalation": self.policy.unknown_escalation,
            },
            "available": all_policies(),
            "schedule": {
                "days_observed": round(self.learner.days_observed, 1),
                "suggestions": [s.to_dict() for s in suggestions],
                "blocking": blocking,
            },
        }
