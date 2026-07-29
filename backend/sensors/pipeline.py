"""Per-sensor async pipeline: read CSI → DSP → broadcast presence/status.

Mirrors ``vision/pipeline.py``'s PerCameraPipeline shape. One task per node.
A node has a fixed place in the world (it doesn't move), so presence is
attributed to the node's room/zone/floor from its ``SensorSpec``.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

import numpy as np

from ..runtime import get_runtime
from ..schemas import SensorFrameMsg, SensorStatusMsg
from ..websocket.hub import WebSocketHub
from ..world import WorldStore
from .dsp import RollingWindow, analyze
from .mock_source import PACKET_HZ
from .source import SensorSource

log = logging.getLogger("aegis.sensors.pipeline")

# How often we publish a SensorFrameMsg (the DSP window updates faster than we
# need to push to the UI). Status heartbeats are rarer still.
_EMIT_HZ = 4.0
_STATUS_EVERY_S = 5.0
_OFFLINE_AFTER_S = 8.0
# Presence smoothing. _SCORE_ALPHA = how fast the EMA tracks (higher = snappier).
# _PRESENCE_HOLD_S = once present, stay present until the score has been quiet
# this long (kills frame-to-frame flicker; a person doesn't pop in and out).
# _VITAL_HOLD_S = keep the last breathing/heart reading this long so the bpm
# number doesn't blink when the FFT misses a frame.
_SCORE_ALPHA = 0.35
_PRESENCE_HOLD_S = 4.0
_VITAL_HOLD_S = 6.0


class PerSensorPipeline:
    def __init__(
        self,
        source: SensorSource,
        hub: WebSocketHub,
        world_store: WorldStore,
        scene: dict,
        fw_version: str = "mock-1.0",
        ppv: dict | None = None,
    ):
        self.source = source
        self.hub = hub
        self.world_store = world_store
        self.scene = scene  # state.latest_sensor_scene, shared
        self.ppv = ppv      # state.per_person_vitals, shared (multi-person sim)
        self.fw_version = fw_version
        self.node_id = source.node_id
        self._window = RollingWindow(maxlen=int(PACKET_HZ * 12))  # ~12s
        # Adaptive empty-room baseline. The history must span MORE than one full
        # occupancy cycle, otherwise a window that happens to sit entirely
        # inside an occupied stretch corrupts the "empty" estimate (the room is
        # empty part of every cycle, so a long low-percentile always finds it).
        self._var_hist: deque[float] = deque(maxlen=int(PACKET_HZ * 120))
        self._baseline: float | None = None
        self._calibrate_request = False
        self._started = time.time()
        self._last_emit = 0.0
        self._last_status = 0.0
        self._last_rssi = 0
        self._online = False
        self._sample_fs = PACKET_HZ
        # Liveness: a real node can vanish (unplugged, power lost). We track the
        # last reading and a watchdog flips us offline + clears the room so the
        # UI never shows frozen "LIVE" data (the bug RuView shipped for months).
        self._last_reading_ts = 0.0
        # Temporal smoothing so presence/occupancy don't flicker frame-to-frame.
        # Raw CSI variance is jittery — a real person doesn't blink in and out of
        # existence — so we EMA the presence score and HOLD "present" for a few
        # seconds after the last confident detection (this is what makes RuView
        # feel rock-steady). Vitals get a short last-value hold for the same
        # reason: the bpm number shouldn't strobe when the FFT misses one frame.
        self._score_ema: float | None = None
        self._occ_ema: float = 0.0
        self._present_held = False
        self._last_present_ts = 0.0
        self._last_breath: float | None = None
        self._last_breath_ts = 0.0
        self._last_heart: float | None = None
        self._last_heart_ts = 0.0

    def request_calibration(self) -> None:
        """Capture the current window as the empty-room baseline (UI button)."""
        self._calibrate_request = True

    def _spec(self):
        cfg = self.world_store.get()
        for sp in cfg.sensors:
            if sp.node_id == self.node_id:
                return sp
        return None

    def _update_baseline(self, var: float) -> float:
        self._var_hist.append(var)
        if self._calibrate_request:
            self._baseline = max(var, 1e-6)
            self._calibrate_request = False
            log.info("sensor %s calibrated: baseline=%.3f", self.node_id, self._baseline)
            return self._baseline
        # CRITICAL: while someone is present, FREEZE the baseline. The empty-room
        # reference must never train upward to "absorb" a body in the room — that
        # was the bug that made an occupied room drift back to CLEAR after a
        # minute or two (the 5th-percentile of an occupied window is itself
        # elevated, so the old EMA crept up to meet the person).
        if self._present_held and self._baseline is not None:
            return self._baseline
        if len(self._var_hist) < int(PACKET_HZ * 5):
            # Warm-up: not enough data to know the empty floor yet. Anchor to the
            # current level (score≈1 → reads CLEAR, never a false "present").
            self._baseline = max(var, 1e-6)
        elif len(self._var_hist) < int(PACKET_HZ * 20):
            # Early: assume the setup window is mostly empty and use its MEDIAN
            # as the empty reference. Median (not a low percentile) keeps the
            # baseline near the true empty level, so the threshold sits well
            # above normal empty jitter instead of right on top of it.
            self._baseline = max(float(np.median(self._var_hist)), 1e-6)
        else:
            # Steady state, room currently CLEAR (we only get here when not
            # present — see the freeze above): gently track the empty level with
            # a slow SYMMETRIC EMA so the baseline settles on the empty MEAN.
            # (An asymmetric "down-fast" rule ratchets the baseline down onto the
            # noise floor and then everything reads present — don't do that.)
            base = self._baseline if self._baseline is not None else var
            self._baseline = max(0.99 * base + 0.01 * var, 1e-6)
        return self._baseline or 1e-6

    async def run(self) -> None:
        log.info("sensor pipeline start: %s", self.node_id)
        reader = asyncio.create_task(self._read_loop(), name=f"sensor-read-{self.node_id}")
        watchdog = asyncio.create_task(self._watchdog(), name=f"sensor-wd-{self.node_id}")
        try:
            await asyncio.gather(reader, watchdog)
        finally:
            reader.cancel()
            watchdog.cancel()

    async def _read_loop(self) -> None:
        async for r in self.source.readings():
            self._last_rssi = r.rssi
            self._last_reading_ts = time.time()
            self._window.push(r.csi_amp)
            if not self._online:
                self._online = True
                log.info("sensor %s online", self.node_id)
            # Use SERVER time as the canonical clock. The board's r.ts is
            # millis-since-boot (not epoch), which used to poison the "streaming"
            # freshness check (epoch_now - board_millis is always huge) and make
            # the UI sit on "warming up" forever. Server time keeps the scene
            # timestamp, the emit/status throttles and the freshness check honest.
            now = time.time()

            mat = self._window.matrix()
            if mat.shape[0] >= 4:
                cur_var = float(np.mean(np.var(mat, axis=0)))
                baseline = self._update_baseline(cur_var)
            else:
                baseline = self._baseline or 1e-6

            if now - self._last_emit >= 1.0 / _EMIT_HZ:
                self._last_emit = now
                await self._emit_frame(mat, baseline, now, r)
            if now - self._last_status >= _STATUS_EVERY_S:
                self._last_status = now
                await self._emit_status(now)

    async def _watchdog(self) -> None:
        """If readings stop for too long, mark the node offline and clear its
        room so presence/fusion go quiet instead of freezing on stale data."""
        while True:
            await asyncio.sleep(2.0)
            if not self._online:
                continue
            gap = time.time() - self._last_reading_ts
            if self._last_reading_ts > 0 and gap > _OFFLINE_AFTER_S:
                self._online = False
                self.scene.pop(self.node_id, None)
                log.warning("sensor %s offline (no data for %.0fs)", self.node_id, gap)
                await self.hub.broadcast(
                    "stream",
                    SensorStatusMsg(
                        node_id=self.node_id, online=False, rssi=self._last_rssi,
                        uptime_s=time.time() - self._started,
                        fw_version=self.fw_version, last_seen=self._last_reading_ts,
                    ),
                )

    async def _emit_sim(self, reading, now) -> None:
        """Write the scene straight from a forced-scenario ground truth, so the
        fusion/count/persistence logic + UI can be verified deterministically."""
        sim = reading.sim
        present = bool(sim.get("present"))
        motion = sim.get("motion", "none") if present else "none"
        persons = sim.get("persons")
        breath = sim.get("breathing_bpm") if present else None
        heart = sim.get("heart_bpm") if present else None
        me = float(sim.get("motion_energy", 0.0)) if present else 0.0
        occ = (len(persons) if persons else (1 if present else 0))
        score = 2.6 if present else 1.0
        spec = self._spec()
        room = (spec.room or spec.name or self.node_id) if spec else self.node_id
        zone = spec.zone if spec else ""
        floor = spec.floor if spec else 0
        world_pos = tuple(spec.world_position) if spec else (0.0, 1.0, 0.0)
        self._present_held = present
        self.scene[self.node_id] = {
            "node_id": self.node_id, "room": room, "zone": zone, "floor": floor,
            "world_pos": list(world_pos), "present": present, "motion": motion,
            "occupancy": occ, "presence_score": score, "motion_energy": me,
            "breathing_bpm": breath, "heart_bpm": heart, "rssi": self._last_rssi,
            "confidence": 0.9 if present else 0.0, "ts": now,
        }
        if self.ppv is not None:
            if present and persons:
                self.ppv[self.node_id] = {"ts": now, "count": len(persons),
                                          "people": list(persons)}
            else:
                self.ppv.pop(self.node_id, None)
        await self.hub.broadcast(
            "stream",
            SensorFrameMsg(
                ts=now, node_id=self.node_id, room=room, zone=zone, floor=floor,
                world_pos=world_pos, present=present, motion=motion,  # type: ignore[arg-type]
                occupancy=occ, presence_score=score, breathing_bpm=breath,
                heart_bpm=heart, rssi=self._last_rssi,
            ),
        )

    async def _emit_frame(self, mat, baseline, now, reading) -> None:
        # Deterministic simulation path: a forced mock scenario carries ground
        # truth, so write the scene straight from it (no DSP, no empty warm-up).
        if getattr(reading, "sim", None) is not None:
            await self._emit_sim(reading, now)
            return
        vitals = reading.vitals
        rt = get_runtime()
        if not getattr(rt, "sensors_enabled", True):
            # Sensors globally off: report empty so the UI/fusion go quiet.
            res_present, res_motion, res_occ = False, "none", 0
            score, breath, heart, conf = 1.0, None, None, 0.0
        else:
            res = analyze(
                mat,
                baseline_var=baseline,
                fs=self._sample_fs,
                presence_threshold=float(getattr(rt, "csi_presence_threshold", 1.8)),
                motion_threshold=float(getattr(rt, "csi_motion_threshold", 3.0)),
                breathing_enabled=bool(getattr(rt, "breathing_enabled", True)),
                vitals_enabled=True,  # approximate CSI heart rate (labeled ~ in UI)
            )
            res_present, res_motion, res_occ = res.present, res.motion, res.occupancy
            score, breath, conf = res.presence_score, res.breathing_bpm, res.confidence
            heart = res.heart_bpm

        # A real mmWave module (Phase 4) overrides the coarse CSI vitals.
        if vitals and bool(getattr(rt, "vitals_enabled", False)):
            if vitals.get("heart_bpm") is not None:
                heart = vitals.get("heart_bpm")
            if vitals.get("breathing_bpm") is not None:
                breath = vitals.get("breathing_bpm")

        # --- Temporal smoothing -------------------------------------------
        # EMA the raw presence score, then HOLD presence for a few seconds after
        # the last confident detection. This is the single biggest reason the UI
        # was strobing present↔clear: instantaneous CSI variance dips below
        # threshold constantly even with someone sitting right there.
        thr = float(getattr(rt, "csi_presence_threshold", 1.8))
        mthr = float(getattr(rt, "csi_motion_threshold", 3.0))
        self._score_ema = (
            score if self._score_ema is None
            else (1.0 - _SCORE_ALPHA) * self._score_ema + _SCORE_ALPHA * score
        )
        if self._score_ema >= thr:
            self._last_present_ts = now
        res_present = (now - self._last_present_ts) < _PRESENCE_HOLD_S
        # Tell the baseline updater to freeze while we believe someone is here.
        self._present_held = res_present
        if not res_present:
            res_motion, res_occ = "none", 0
        else:
            res_motion = "active" if self._score_ema >= mthr else "still"
            # Smooth the coarse occupancy so multiple people read as a steady
            # count instead of jumping 1↔2↔3 every frame.
            self._occ_ema = 0.7 * self._occ_ema + 0.3 * float(max(res_occ, 1))
            res_occ = max(1, int(round(self._occ_ema)))
        # Hold the last good vital briefly so the bpm doesn't blink to nothing.
        if breath is not None:
            self._last_breath, self._last_breath_ts = breath, now
        elif res_present and (now - self._last_breath_ts) < _VITAL_HOLD_S:
            breath = self._last_breath
        if heart is not None:
            self._last_heart, self._last_heart_ts = heart, now
        elif res_present and (now - self._last_heart_ts) < _VITAL_HOLD_S:
            heart = self._last_heart
        if not res_present:
            breath = heart = None
            conf = 0.0

        spec = self._spec()
        room = (spec.room or spec.name or self.node_id) if spec else self.node_id
        zone = spec.zone if spec else ""
        floor = spec.floor if spec else 0
        world_pos = tuple(spec.world_position) if spec else (0.0, 1.0, 0.0)

        # motion_energy drives the new sustained-motion / persistence gate. Use
        # the reading's value when provided (mock scenarios / mmWave), else derive
        # from the DSP motion state so walking is detectable on any DSP node.
        if getattr(reading, "motion_energy", None) is not None:
            motion_energy = float(reading.motion_energy) if res_present else 0.0
        else:
            motion_energy = (0.6 if res_motion == "active" else 0.0) if res_present else 0.0

        # Keep the shared scene dict current for the brain + fusion engine.
        self.scene[self.node_id] = {
            "node_id": self.node_id,
            "room": room,
            "zone": zone,
            "floor": floor,
            "world_pos": list(world_pos),
            "present": res_present,
            "motion": res_motion,
            "occupancy": res_occ,
            "presence_score": score,
            "motion_energy": motion_energy,
            "breathing_bpm": breath,
            "heart_bpm": heart,
            "rssi": self._last_rssi,
            "confidence": conf,
            "ts": now,
        }

        # Per-person vitals (same-room multi-person). The mock emits a persons
        # list for the 'two people' scenario; real RuView nodes feed this via the
        # 0xC5110008 UDP path. Cleared when nobody's present so a stale count
        # can't linger.
        if self.ppv is not None:
            persons = getattr(reading, "persons", None)
            if res_present and persons:
                self.ppv[self.node_id] = {
                    "ts": now, "count": len(persons), "people": list(persons),
                }
            else:
                self.ppv.pop(self.node_id, None)

        await self.hub.broadcast(
            "stream",
            SensorFrameMsg(
                ts=now,
                node_id=self.node_id,
                room=room,
                zone=zone,
                floor=floor,
                world_pos=world_pos,
                present=res_present,
                motion=res_motion,  # type: ignore[arg-type]
                occupancy=res_occ,
                presence_score=score,
                breathing_bpm=breath,
                heart_bpm=heart,
                rssi=self._last_rssi,
            ),
        )

    async def _emit_status(self, now) -> None:
        await self.hub.broadcast(
            "stream",
            SensorStatusMsg(
                node_id=self.node_id,
                online=True,
                rssi=self._last_rssi,
                uptime_s=now - self._started,
                fw_version=self.fw_version,
                last_seen=now,
            ),
        )
