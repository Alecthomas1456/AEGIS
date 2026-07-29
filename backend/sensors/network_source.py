"""Queue-backed sensor source for live ESP32-S3 nodes.

Phase 1: defined so ``csiws://`` / ``mmwave://`` specs can exist and a node can
appear in the UI; the queue simply stays empty until Phase 2 wires the
``/ws/sensor-ingest`` endpoint to ``push()`` real CSI records into it.

The node's firmware (prebuilt .bin, flashed via the onboarding wizard) opens a
WebSocket to the AEGIS backend and streams CSI/heartbeat records. The ingest
route looks up the matching NetworkSensorSource by node_id and calls push().
"""
from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator

from .source import SensorReading, SensorSource

log = logging.getLogger("aegis.sensors.network")

# How long readings() waits before looping, purely so a stuck queue can't hide a
# dead generator. Closing does NOT wait for this — see close().
_IDLE_POLL_S = 5.0


class NetworkSensorSource(SensorSource):
    def __init__(self, source: str):
        node_id = (
            source.replace("csiws://", "").replace("mmwave://", "")
            or source
        )
        super().__init__(source, node_id=node_id)
        self._queue: asyncio.Queue[SensorReading] = asyncio.Queue(maxsize=512)
        self._closed = False
        # Set by close(). readings() waits on this ALONGSIDE the queue, so a
        # close takes effect immediately instead of after the current 5 s poll —
        # previously `_closed` was only re-checked at the top of the loop, so
        # shutting a node down could hang a whole cycle.
        self._close_evt = asyncio.Event()

    def push(self, reading: SensorReading) -> None:
        """Feed a reading from the ingest endpoint (drop-old if backed up)."""
        try:
            self._queue.put_nowait(reading)
        except asyncio.QueueFull:
            try:
                self._queue.get_nowait()
                self._queue.put_nowait(reading)
            except (asyncio.QueueEmpty, asyncio.QueueFull) as e:
                # Racing producers on a full queue — we drop this reading. Worth
                # a warning: sustained drops mean the DSP can't keep up.
                log.warning(
                    "sensor %s ingest queue saturated, dropped a reading (%s)",
                    self.node_id, type(e).__name__,
                )

    async def readings(self) -> AsyncIterator[SensorReading]:
        closing = asyncio.ensure_future(self._close_evt.wait())
        try:
            while not self._closed:
                nxt = asyncio.ensure_future(self._queue.get())
                done, _pending = await asyncio.wait(
                    {nxt, closing},
                    timeout=_IDLE_POLL_S,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if nxt in done:
                    yield nxt.result()
                    continue
                # Not a reading: either we're closing or we idled out. Cancel the
                # pending get() so it can't swallow a reading nobody consumes.
                nxt.cancel()
                if closing in done:
                    return
                # No data for _IDLE_POLL_S — the pipeline treats this as offline
                # via its own last-seen tracking; just keep waiting.
        finally:
            closing.cancel()

    async def close(self) -> None:
        self._closed = True
        self._close_evt.set()
