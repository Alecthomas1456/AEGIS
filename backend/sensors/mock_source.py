"""Synthetic CSI source — exercises the whole sensor pipeline + UI with no
hardware, exactly how ``mock://`` cameras do for the vision path.

Two modes, settable at runtime via ``set_scenario`` so you can simulate
everything and verify the fusion/count logic end-to-end:

  • ``auto`` (default) — a lively occupancy cycle: each node empties and fills
    over ~40s, phase-offset per node, with a walk-in (active) → sit (breathing)
    → walk-out so the house feels alive and exercises both motion + breathing.
  • forced scenarios — pin a node to a state to test one thing deterministically:
      empty      nobody (baseline)
      sit        one still person, steady breathing  → counts as 1, "sitting"
      walk       one person, sustained motion, no lock → counts as 1, "moving"
      two        two people, distinct heartbeats       → counts as 2 (same room)
      transient  brief blips (cup pickup / nudge)      → must NOT count (0)

The synthetic CSI is rendered so the real DSP produces the right presence/motion/
breathing, and the reading also carries ``motion_energy`` + per-person ``persons``
so the new sustained-motion gate and multi-person count are driven honestly.
"""
from __future__ import annotations

import asyncio
import math
import time
import zlib
from typing import AsyncIterator

import numpy as np

from .source import SensorReading, SensorSource

SUBCARRIERS = 56
PACKET_HZ = 20.0

SCENARIOS = ("auto", "empty", "sit", "walk", "two", "transient")


class MockSensorSource(SensorSource):
    def __init__(self, source: str):
        node_id = source.replace("mocksensor://", "sensor_mock_")
        super().__init__(source, node_id=node_id)
        self._seq = 0
        try:
            self._idx = int(source.replace("mocksensor://", ""))
        except ValueError:
            # crc32, not hash(): the mock's rng seed / breathing rate must be
            # reproducible across runs, and hash() is salted per process.
            self._idx = zlib.crc32(source.encode("utf-8")) % 4
        self._phase = (self._idx * 0.37) % 1.0
        self._rng = np.random.default_rng(1000 + self._idx)
        self._breath_hz = (12.0 + (self._idx * 2.3) % 6.0) / 60.0
        self._floor = 8.0 + (self._idx % 3)
        self.scenario = "auto"

    def set_scenario(self, scenario: str) -> None:
        if scenario in SCENARIOS:
            self.scenario = scenario

    def _auto_cycle(self, t: float) -> tuple[bool, bool]:
        period = 40.0
        u = ((t / period) + self._phase) % 1.0
        present = u < 0.6
        active = present and (u < 0.07 or u > 0.55)
        return present, active

    def _state_for(self, t: float):
        """Return (present, active, persons, motion_energy) for the scenario.

        ``persons`` is a per-person vitals list (only for 'two'); None means a
        single occupant handled by the breathing DSP."""
        s = self.scenario
        if s == "empty":
            return False, False, None, 0.0
        if s == "sit":
            return True, False, None, 0.0
        if s == "walk":
            return True, True, None, 0.7
        if s == "two":
            persons = [
                {"breathing_bpm": 13.0, "heart_bpm": 68.0},
                {"breathing_bpm": 17.0, "heart_bpm": 92.0},
            ]
            return True, False, persons, 0.0
        if s == "transient":
            # Mostly empty; a ~1.5s active blip every ~12s (cup pickup / nudge).
            u = t % 12.0
            blip = u < 1.5
            return blip, blip, None, (0.7 if blip else 0.0)
        # auto
        present, active = self._auto_cycle(t)
        return present, active, None, (0.6 if active else 0.0)

    def _render(self, present: bool, active: bool, t: float) -> np.ndarray:
        base = self._floor + self._rng.normal(0.0, 0.6, SUBCARRIERS)
        if not present:
            return base.astype(np.float32)
        band = np.zeros(SUBCARRIERS)
        lo = (self._idx * 7) % (SUBCARRIERS - 20)
        band[lo:lo + 20] = 1.0
        if active:
            motion = self._rng.normal(0.0, 6.0, SUBCARRIERS) * (0.4 + band)
            return (base + motion + 6.0 * band).astype(np.float32)
        breath = 1.5 * math.sin(2 * math.pi * self._breath_hz * t)
        jitter = self._rng.normal(0.0, 0.6, SUBCARRIERS)
        return (base + 2.0 * band + breath * band + jitter).astype(np.float32)

    async def readings(self) -> AsyncIterator[SensorReading]:
        period = 1.0 / PACKET_HZ
        next_t = time.monotonic()
        while True:
            t = time.time()
            present, active, persons, motion_energy = self._state_for(t)
            # Forced scenarios → deterministic ground-truth (no DSP warm-up). The
            # breathing number for a still single occupant comes from this node's
            # stable rate so the card shows a believable br/min.
            sim = None
            if self.scenario != "auto":
                breath = round(self._breath_hz * 60.0, 1) if (present and not active) else None
                sim = {
                    "present": present,
                    "motion": "active" if active else ("still" if present else "none"),
                    "breathing_bpm": breath,
                    "heart_bpm": None,
                    "persons": persons,
                    "motion_energy": motion_energy,
                }
            yield SensorReading(
                node_id=self.node_id,
                seq=self._seq,
                ts=t,
                rssi=int(-52 - self._idx * 3 - (4 if present else 0)
                         + self._rng.integers(-2, 3)),
                csi_amp=self._render(present, active, t),
                motion_energy=motion_energy,
                persons=persons,
                sim=sim,
            )
            self._seq += 1
            next_t += period
            sleep = next_t - time.monotonic()
            if sleep > 0:
                await asyncio.sleep(sleep)
            else:
                next_t = time.monotonic()
