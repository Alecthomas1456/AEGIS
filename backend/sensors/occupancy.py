"""Phase A — behavioral baseline learning + occupancy-anomaly detection.

AEGIS watches which ZONES are occupied over time and learns what's normal for
your home — per zone, bucketed by (weekday vs weekend, hour-of-day). Once it has
enough history, presence in a zone that's almost always empty at that time (e.g.
the garage at 3am) scores as an anomaly and raises a gated alert.

Design choices that make this robust for a real home:
  • OCCUPANCY-based, not identity-based — it learns "this zone has activity at
    these times", which naturally absorbs MULTIPLE people AND pets. A dog that's
    always in the living room in the evening becomes part of "normal"; a body in
    a normally-empty room at a dead hour stands out.
  • COARSE time buckets (weekday/weekend × 24h = 48 per zone) so the model
    matures in days, not months, and generalises instead of overfitting.
  • MATURITY-GATED — never cries wolf while still learning a zone/bucket.
  • Beta-smoothed probabilities so a single observation can't read as 0% or 100%.

Persisted as plain JSON (data/occupancy_baseline.json) so it survives restarts
with no DB migration.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from threading import Lock

log = logging.getLogger("aegis.sensors.occupancy")

# A bucket needs at least this many observations before we trust its
# probability enough to flag an anomaly against it.
_MIN_BUCKET_OBS = 12
# And the zone overall needs a baseline this size, so a brand-new zone stays in
# "learning" mode rather than alarming on everything. Set high (~hours of data
# at the 20 s sample rate) so it never cries "unusual presence" while it's still
# learning your normal routine — only flags once it genuinely knows the pattern.
_MIN_ZONE_OBS = 900
# Occupied-probability at/under this (for a mature bucket) = "normally empty".
_RARE_P = 0.12
# Beta prior (gentle) so tiny samples don't read as absolute 0/1.
_PRIOR_A = 1.0
_PRIOR_B = 3.0  # bias toward "empty" since most zone-times are empty


def _daytype(t: float) -> int:
    """0 = weekday, 1 = weekend (Sat/Sun) in local time."""
    wd = time.localtime(t).tm_wday  # Mon=0 .. Sun=6
    return 1 if wd >= 5 else 0


def _hour(t: float) -> int:
    return time.localtime(t).tm_hour


class OccupancyBaseline:
    """Per-zone occupancy frequency model, bucketed by (daytype, hour)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = Lock()
        # zone -> {"<daytype>:<hour>": [occupied_count, total_count]}
        self._data: dict[str, dict[str, list[int]]] = {}
        self._zone_total: dict[str, int] = {}
        self._dirty = 0
        self._load()

    # --- persistence -------------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text())
            self._data = raw.get("zones", {})
            self._zone_total = raw.get("zone_total", {})
            log.info("occupancy baseline loaded: %d zones", len(self._data))
        except FileNotFoundError:
            # First run — nothing learned yet. Not an error.
            log.debug("no occupancy baseline at %s yet", self.path)
        except Exception as e:  # noqa: BLE001
            log.warning("occupancy baseline load failed: %s", e)

    def save(self) -> None:
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(
                    json.dumps({"zones": self._data, "zone_total": self._zone_total})
                )
                tmp.replace(self.path)
                self._dirty = 0
            except Exception as e:  # noqa: BLE001
                log.warning("occupancy baseline save failed: %s", e)

    # --- learning ----------------------------------------------------------
    def observe(self, zone: str, occupied: bool, t: float | None = None) -> None:
        """Record one sample of whether ``zone`` was occupied right now."""
        if not zone:
            return
        t = t or time.time()
        key = f"{_daytype(t)}:{_hour(t)}"
        with self._lock:
            z = self._data.setdefault(zone, {})
            cell = z.setdefault(key, [0, 0])
            cell[1] += 1
            if occupied:
                cell[0] += 1
            self._zone_total[zone] = self._zone_total.get(zone, 0) + 1
            self._dirty += 1

    # --- scoring -----------------------------------------------------------
    def probability(self, zone: str, t: float | None = None) -> float:
        """Beta-smoothed probability that ``zone`` is occupied at this time."""
        t = t or time.time()
        key = f"{_daytype(t)}:{_hour(t)}"
        cell = self._data.get(zone, {}).get(key, [0, 0])
        occ, tot = cell
        return (occ + _PRIOR_A) / (tot + _PRIOR_A + _PRIOR_B)

    def bucket_obs(self, zone: str, t: float | None = None) -> int:
        t = t or time.time()
        key = f"{_daytype(t)}:{_hour(t)}"
        return self._data.get(zone, {}).get(key, [0, 0])[1]

    def zone_total(self, zone: str) -> int:
        return self._zone_total.get(zone, 0)

    def is_mature(self, zone: str, t: float | None = None) -> bool:
        """Have we learned this zone+time well enough to judge an anomaly?"""
        return (
            self.zone_total(zone) >= _MIN_ZONE_OBS
            and self.bucket_obs(zone, t) >= _MIN_BUCKET_OBS
        )

    def anomaly(self, zone: str, t: float | None = None) -> tuple[bool, float, float]:
        """If ``zone`` is occupied NOW, is that anomalous for this time?

        Returns (is_anomaly, score 0..1, learned_probability). Only flags when
        the zone/bucket is mature and historically rarely occupied then.
        """
        t = t or time.time()
        if not self.is_mature(zone, t):
            return False, 0.0, self.probability(zone, t)
        p = self.probability(zone, t)
        if p <= _RARE_P:
            # The rarer it normally is, the higher the anomaly score.
            score = min(1.0, (_RARE_P - p) / _RARE_P + 0.15)
            return True, round(score, 2), round(p, 3)
        return False, 0.0, round(p, 3)

    def snapshot(self) -> dict:
        """Compact view for the API / brain tool."""
        out = {}
        for zone, total in self._zone_total.items():
            out[zone] = {
                "total_obs": total,
                "mature": total >= _MIN_ZONE_OBS,
                "now_probability": round(self.probability(zone), 3),
            }
        return out
