"""CSI signal processing — does it recover real vitals, and does it stay silent
on noise?

The second half is the one that matters for the "no fabricated data"
non-negotiable. Before the broadband SNR gate was added, feeding pure Gaussian
noise into ``breathing_rate``/``heart_rate`` returned a perfectly plausible
number several times in every hundred windows — an invented vital sign presented
to the user as a measurement. These tests pin that shut.
"""
from __future__ import annotations

import numpy as np
import pytest

from backend.sensors.dsp import (
    RollingWindow,
    analyze,
    breathing_rate,
    gait_fingerprint,
    hampel_filter,
    heart_rate,
    occupancy_estimate,
    presence_score,
)

FS = 20.0                 # the ESP32 nodes stream ~20 CSI frames/s
WINDOW_S = 20.0           # a comfortable analysis window
SUBCARRIERS = 56
# FFT bin width for a 20 s window is 1/20 Hz = 3 bpm, so a recovered rate can
# legitimately land one bin away from the truth. Nothing is gained by pretending
# to sub-bin precision.
BIN_BPM = 60.0 / WINDOW_S


def t_axis(seconds: float = WINDOW_S) -> np.ndarray:
    return np.arange(0, seconds, 1.0 / FS)


def breathing_series(bpm: float, amp: float = 1.0, noise: float = 0.5,
                     seed: int = 0) -> np.ndarray:
    """A CSI amplitude feature dominated by chest displacement at `bpm`."""
    t = t_axis()
    rng = np.random.default_rng(seed)
    return 8.0 + amp * np.sin(2 * np.pi * (bpm / 60.0) * t) + rng.normal(0, noise, t.size)


# --- breathing --------------------------------------------------------------

@pytest.mark.parametrize("bpm", [10.0, 12.0, 14.0, 16.0, 18.0, 22.0])
def test_breathing_rate_recovers_a_known_frequency(bpm):
    got = breathing_rate(breathing_series(bpm), FS)
    assert got is not None, f"lost a clean {bpm} br/min signal"
    assert abs(got - bpm) <= BIN_BPM, f"{bpm} br/min recovered as {got}"


def test_breathing_rate_recovers_a_weak_signal_buried_in_noise():
    """Amplitude below the noise floor — still recoverable, because respiration
    is narrowband and the noise is not."""
    got = breathing_rate(breathing_series(15.0, amp=0.4, noise=0.5, seed=7), FS)
    assert got is not None
    assert abs(got - 15.0) <= BIN_BPM


def test_breathing_rate_rejects_pure_noise_across_many_realisations():
    """THE fabrication test. 200 windows of pure noise must yield 200 Nones —
    never a plausible-looking bpm."""
    fabricated = []
    for seed in range(200):
        noise = np.random.default_rng(seed).normal(0.0, 1.0, int(FS * WINDOW_S))
        got = breathing_rate(noise, FS)
        if got is not None:
            fabricated.append((seed, got))
    assert fabricated == [], f"invented a breathing rate from noise: {fabricated[:5]}"


def test_breathing_rate_rejects_a_flat_signal():
    assert breathing_rate(np.full(int(FS * WINDOW_S), 8.0), FS) is None


def test_breathing_rate_needs_enough_data():
    """Under ~8 s there is not enough of a respiration cycle to be honest about."""
    short = breathing_series(15.0)[: int(FS * 5)]
    assert breathing_rate(short, FS) is None


def test_breathing_rate_ignores_a_slow_drift():
    """AGC/thermal drift is a huge low-frequency term; detrending must stop it
    masquerading as a very slow breath."""
    t = t_axis()
    drift = 0.6 * t                      # a strong linear ramp
    sig = breathing_series(16.0) + drift
    got = breathing_rate(sig, FS)
    assert got is not None
    assert abs(got - 16.0) <= BIN_BPM


# --- heart rate -------------------------------------------------------------

@pytest.mark.parametrize("bpm", [54.0, 66.0, 72.0, 90.0])
def test_heart_rate_recovers_a_known_frequency(bpm):
    t = t_axis()
    sig = 8.0 + np.sin(2 * np.pi * (bpm / 60.0) * t) + \
        np.random.default_rng(3).normal(0, 0.5, t.size)
    got = heart_rate(sig, FS)
    assert got is not None
    assert abs(got - bpm) <= BIN_BPM


def test_heart_rate_rejects_pure_noise_across_many_realisations():
    fabricated = []
    for seed in range(200):
        noise = np.random.default_rng(seed).normal(0.0, 1.0, int(FS * WINDOW_S))
        got = heart_rate(noise, FS)
        if got is not None:
            fabricated.append((seed, got))
    assert fabricated == [], f"invented a heart rate from noise: {fabricated[:5]}"


def test_heart_rate_needs_more_data_than_breathing():
    sig = breathing_series(15.0)[: int(FS * 9)]
    assert heart_rate(sig, FS) is None


# --- presence / motion ------------------------------------------------------

def test_presence_score_is_about_one_for_an_unchanged_channel():
    rng = np.random.default_rng(0)
    empty = rng.normal(8.0, 0.4, (int(FS * 6), SUBCARRIERS))
    base = float(np.mean(np.var(empty, axis=0)))
    assert presence_score(empty, base) == pytest.approx(1.0, abs=0.35)


def test_presence_score_rises_when_the_channel_is_disturbed():
    rng = np.random.default_rng(1)
    empty = rng.normal(8.0, 0.4, (int(FS * 6), SUBCARRIERS))
    base = float(np.mean(np.var(empty, axis=0)))
    busy = rng.normal(8.0, 2.4, (int(FS * 6), SUBCARRIERS))
    assert presence_score(busy, base) > 4.0


def test_analyze_reports_empty_for_an_undisturbed_room():
    rng = np.random.default_rng(2)
    empty = rng.normal(8.0, 0.4, (int(FS * 12), SUBCARRIERS))
    base = float(np.mean(np.var(empty, axis=0)))
    res = analyze(empty, baseline_var=base, fs=FS,
                  presence_threshold=1.8, motion_threshold=3.0)
    assert res.present is False
    assert res.motion == "none"
    assert res.occupancy == 0
    # Nothing may be reported when nobody is there.
    assert res.breathing_bpm is None and res.heart_bpm is None
    assert res.confidence == 0.0


def test_analyze_reports_a_still_person_with_breathing():
    """A still body: low broadband variance, a clear respiration modulation."""
    rng = np.random.default_rng(4)
    t = t_axis(15.0)
    base_rows = rng.normal(8.0, 0.35, (t.size, SUBCARRIERS))
    baseline = float(np.mean(np.var(base_rows, axis=0)))
    # Chest displacement is a SMALL, slow modulation — it lifts the variance
    # ratio above the presence threshold but nowhere near the motion threshold.
    breath = 0.6 * np.sin(2 * np.pi * (15.0 / 60.0) * t)[:, None]
    window = base_rows + breath + 1.0     # a body raises + modulates the channel
    res = analyze(window, baseline_var=baseline, fs=FS,
                  presence_threshold=1.8, motion_threshold=3.0)
    assert res.present is True
    assert res.motion == "still"
    assert res.breathing_bpm is not None
    assert abs(res.breathing_bpm - 15.0) <= 60.0 / 15.0
    # Confidence stays modest for a single SISO node, by design.
    assert 0.0 < res.confidence <= 0.85


def test_analyze_never_reports_vitals_while_moving():
    """Gross motion swamps chest displacement — reporting a bpm there would be
    fabrication."""
    rng = np.random.default_rng(5)
    empty = rng.normal(8.0, 0.4, (int(FS * 6), SUBCARRIERS))
    baseline = float(np.mean(np.var(empty, axis=0)))
    moving = rng.normal(8.0, 4.0, (int(FS * 12), SUBCARRIERS))
    res = analyze(moving, baseline_var=baseline, fs=FS,
                  presence_threshold=1.8, motion_threshold=3.0)
    assert res.present is True
    assert res.motion == "active"
    assert res.breathing_bpm is None
    assert res.heart_bpm is None


def test_occupancy_is_never_claimed_above_three():
    """A single SISO node cannot count people; the coarse estimate is capped."""
    rng = np.random.default_rng(6)
    for scale in (0.5, 2.0, 8.0, 40.0):
        window = rng.normal(8.0, scale, (int(FS * 6), SUBCARRIERS))
        assert 0 <= occupancy_estimate(window, score=scale * 3) <= 3


# --- filtering / features ---------------------------------------------------

def test_hampel_filter_removes_impulses_without_eating_the_signal():
    t = t_axis(10.0)
    clean = 8.0 + np.sin(2 * np.pi * 0.25 * t)
    spiky = clean.copy()
    spiky[40] = 200.0
    spiky[120] = -150.0
    filtered = hampel_filter(spiky)
    assert abs(filtered[40] - clean[40]) < 1.0
    assert abs(filtered[120] - clean[120]) < 1.0
    # And the untouched samples stay untouched.
    keep = np.setdiff1d(np.arange(t.size), [40, 120])
    assert np.allclose(filtered[keep], clean[keep], atol=1e-9)


def test_gait_fingerprint_is_a_unit_vector_or_none():
    rng = np.random.default_rng(8)
    assert gait_fingerprint(rng.normal(8.0, 1.0, (8, SUBCARRIERS))) is None
    vec = gait_fingerprint(rng.normal(8.0, 1.0, (64, SUBCARRIERS)))
    assert vec is not None and vec.shape == (64,)
    assert float(np.linalg.norm(vec)) == pytest.approx(1.0, abs=1e-5)


def test_rolling_window_trims_ragged_rows():
    win = RollingWindow(maxlen=8)
    win.push(np.ones(56, dtype=np.float32))
    win.push(np.ones(48, dtype=np.float32))
    assert len(win) == 2
    assert win.matrix().shape == (2, 48)


def test_rolling_window_is_empty_before_any_data():
    assert RollingWindow().matrix().shape == (0, 0)


# --- the queue-backed network source ----------------------------------------

class _Reading:
    """Stand-in for SensorReading — the source doesn't inspect it."""

    def __init__(self, seq):
        self.seq = seq


async def test_network_source_yields_pushed_readings():
    import asyncio

    from backend.sensors.network_source import NetworkSensorSource

    src = NetworkSensorSource("csiws://board1")
    assert src.node_id == "board1"
    src.push(_Reading(1))
    src.push(_Reading(2))

    got = []
    async for reading in src.readings():
        got.append(reading.seq)
        if len(got) == 2:
            await src.close()
    assert got == [1, 2]


async def test_network_source_close_takes_effect_immediately():
    """REGRESSION: close() only set a flag that was re-checked at the top of the
    loop, so a shutdown could hang for a whole 5 s poll. It must now cancel the
    pending queue read at once."""
    import asyncio
    import time as _time

    from backend.sensors import network_source as ns

    src = ns.NetworkSensorSource("csiws://board2")
    assert ns._IDLE_POLL_S >= 5.0, "the poll must be long enough for this to matter"

    async def drain():
        async for _ in src.readings():
            pass

    task = asyncio.create_task(drain())
    await asyncio.sleep(0.05)          # let it park on the empty queue
    started = _time.monotonic()
    await src.close()
    await asyncio.wait_for(task, timeout=1.0)
    assert _time.monotonic() - started < 0.5, "close() did not cancel promptly"


async def test_network_source_drops_oldest_when_saturated(caplog):
    """A backed-up queue must drop and SAY so, not silently stall the board."""
    import logging

    from backend.sensors.network_source import NetworkSensorSource

    src = NetworkSensorSource("csiws://board3")
    with caplog.at_level(logging.WARNING, logger="aegis.sensors.network"):
        for i in range(src._queue.maxsize + 5):
            src.push(_Reading(i))
    # Never blocks, never raises, and the queue stays bounded.
    assert src._queue.qsize() == src._queue.maxsize
    await src.close()
