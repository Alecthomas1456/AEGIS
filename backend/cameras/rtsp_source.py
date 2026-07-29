"""RTSP camera source.

An IP camera on a flaky link stalls in exactly the way a macOS Continuity
Camera does — `cap.read()` blocks forever and takes the pipeline with it. This
mirrors the hardening already proven in `opencv_source`: a dedicated read
thread, a hard timeout, and a reconnect with backoff.
"""
from __future__ import annotations

import asyncio
import logging
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from typing import AsyncIterator

from .source import CameraSource, Frame

log = logging.getLogger("aegis.camera.rtsp")

# Network streams are slower to deliver than a local device, so this is more
# generous than the webcam's 4s — but it is still finite, which is the point.
_READ_TIMEOUT_S = 8.0
_OPEN_TIMEOUT_S = 15.0
_RECONNECT_BASE_S = 1.0
_RECONNECT_MAX_S = 30.0
_MAX_CONSECUTIVE_FAILURES = 30


class RTSPCameraSource(CameraSource):
    def __init__(self, source: str):
        # crc32, not hash(): Python salts str hashes per process, so hash()
        # gave this camera a different id on every restart.
        digest = zlib.crc32(source.encode("utf-8")) % 10000
        super().__init__(source, camera_id=f"cam_rtsp_{digest:04d}")
        self._cap = None
        self._seq = 0
        self._exec: ThreadPoolExecutor | None = None

    def _open(self):
        import cv2

        cap = cv2.VideoCapture(self.source, cv2.CAP_FFMPEG)
        if not cap.isOpened():
            raise RuntimeError(f"could not open RTSP stream {self.source}")
        # Live feeds must not buffer — a backlog means we show the past.
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _fresh_executor(self) -> ThreadPoolExecutor:
        old = self._exec
        self._exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aegis-rtsp")
        if old is not None:
            # Never wait: a wedged read thread may never return.
            old.shutdown(wait=False)
        return self._exec

    def _release(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception as e:  # noqa: BLE001 - release must never raise onward
                log.debug("%s: release failed: %s", self.camera_id, e)
            self._cap = None

    async def frames(self) -> AsyncIterator[Frame]:
        loop = asyncio.get_running_loop()
        ex = self._fresh_executor()
        backoff = _RECONNECT_BASE_S
        consecutive_fail = 0

        while True:
            # --- connect (or reconnect) -----------------------------------
            if self._cap is None:
                try:
                    self._cap = await asyncio.wait_for(
                        loop.run_in_executor(ex, self._open), timeout=_OPEN_TIMEOUT_S
                    )
                    log.info("%s: connected to %s", self.camera_id, _redact(self.source))
                    backoff = _RECONNECT_BASE_S
                    consecutive_fail = 0
                except asyncio.TimeoutError:
                    log.warning("%s: connect timed out after %.0fs; retrying in %.0fs",
                                self.camera_id, _OPEN_TIMEOUT_S, backoff)
                    ex = self._fresh_executor()
                except (RuntimeError, OSError) as e:
                    log.warning("%s: connect failed (%s); retrying in %.0fs",
                                self.camera_id, e, backoff)
                if self._cap is None:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, _RECONNECT_MAX_S)
                    continue

            # --- read -----------------------------------------------------
            try:
                ok, img = await asyncio.wait_for(
                    loop.run_in_executor(ex, self._cap.read), timeout=_READ_TIMEOUT_S
                )
            except asyncio.TimeoutError:
                log.warning("%s: frame read stalled — reconnecting", self.camera_id)
                self._release()
                ex = self._fresh_executor()   # abandon the wedged thread
                continue
            except asyncio.CancelledError:
                self._release()
                raise

            if not ok or img is None:
                consecutive_fail += 1
                if consecutive_fail >= _MAX_CONSECUTIVE_FAILURES:
                    log.warning("%s: %d bad frames in a row — reconnecting",
                                self.camera_id, consecutive_fail)
                    self._release()
                    consecutive_fail = 0
                await asyncio.sleep(0.05)
                continue

            consecutive_fail = 0
            yield Frame(camera_id=self.camera_id, seq=self._seq, ts=time.time(), image=img)
            self._seq += 1

    async def close(self) -> None:
        self._release()
        if self._exec is not None:
            self._exec.shutdown(wait=False)
            self._exec = None


def _redact(url: str) -> str:
    """Strip credentials before logging an RTSP URL."""
    if "@" not in url:
        return url
    scheme, _, rest = url.partition("://")
    _, _, host = rest.rpartition("@")
    return f"{scheme}://***@{host}"
