"""Threat score: proximity(40) + speed(30) + approach(30), modulated by status."""
from __future__ import annotations


STATUS_MULT = {
    "known": 0.2,
    "unknown": 1.0,
    "repeat_unknown": 1.3,
    "watchlist": 1.6,
}


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def threat_score(
    distance_m: float,
    speed_mps: float,
    approach_rate_mps: float,
    status: str = "unknown",
) -> float:
    prox = _clamp(40.0 * (1.0 - distance_m / 10.0), 0.0, 40.0)
    spd = _clamp(30.0 * (speed_mps / 3.0), 0.0, 30.0)
    apr = _clamp(30.0 * (approach_rate_mps / 2.0), 0.0, 30.0)
    base = prox + spd + apr
    mult = STATUS_MULT.get(status, 1.0)
    return min(100.0, base * mult)
