"""OpenCV-backed camera. Used for cv://<index> and file://<path>."""
from __future__ import annotations

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import AsyncIterator

from .source import CameraSource, Frame

log = logging.getLogger("aegis.camera")

# If a single frame grab doesn't return within this long, the webcam has
# stalled (a very common macOS Continuity Camera failure mode where the iPhone
# drops off). We give up on that read and reconnect instead of awaiting it
# forever — which used to hang the whole pipeline ("camera froze").
_READ_TIMEOUT_S = 4.0


class OpenCVCameraSource(CameraSource):
    def __init__(self, source: str):
        if source.startswith("cv://"):
            self._cv_src: int | str = int(source.removeprefix("cv://"))
            cam_id = f"cam_cv_{self._cv_src}"
            self._is_file = False
        elif source.startswith("file://"):
            self._cv_src = source.removeprefix("file://")
            cam_id = f"cam_file_{self._cv_src}"
            self._is_file = True
        else:
            raise ValueError(f"Unsupported source: {source}")
        super().__init__(source, camera_id=cam_id)
        self._cap = None
        self._seq = 0
        # A DEDICATED single-thread executor for blocking cv2 reads. If a read
        # wedges, the thread is stuck — so we throw the whole executor away and
        # make a fresh one rather than starving the shared default pool.
        self._exec: ThreadPoolExecutor | None = None

    def _open(self):
        import cv2

        cap = cv2.VideoCapture(self._cv_src)
        if not cap.isOpened():
            raise RuntimeError(f"Could not open camera {self._cv_src}")
        return cap

    def _fresh_executor(self) -> ThreadPoolExecutor:
        old = self._exec
        self._exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="aegis-cam")
        if old is not None:
            # Don't wait — a wedged read thread may never return.
            old.shutdown(wait=False)
        return self._exec

    async def frames(self) -> AsyncIterator[Frame]:
        loop = asyncio.get_running_loop()
        ex = self._fresh_executor()
        cap = await loop.run_in_executor(ex, self._open)
        self._cap = cap
        consecutive_fail = 0
        try:
            while True:
                try:
                    ok, img = await asyncio.wait_for(
                        loop.run_in_executor(ex, cap.read), timeout=_READ_TIMEOUT_S
                    )
                except asyncio.TimeoutError:
                    log.warning(
                        "%s: frame grab timed out — reconnecting camera",
                        self.camera_id,
                    )
                    ok, img = False, None
                    # The read thread is wedged; abandon it + reopen the device.
                    try:
                        cap.release()
                    except Exception:  # noqa: BLE001
                        pass
                    ex = self._fresh_executor()
                    try:
                        cap = await loop.run_in_executor(ex, self._open)
                        self._cap = cap
                    except Exception as e:  # noqa: BLE001
                        log.warning("%s: reopen failed (%s)", self.camera_id, e)
                        await asyncio.sleep(0.5)
                    continue

                if not ok:
                    if self._is_file:
                        import cv2

                        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        await asyncio.sleep(0.05)
                        continue
                    # Live webcam returned a bad frame. A few in a row → reopen.
                    consecutive_fail += 1
                    if consecutive_fail >= 30:
                        log.warning("%s: many bad frames — reconnecting", self.camera_id)
                        try:
                            cap.release()
                        except Exception:  # noqa: BLE001
                            pass
                        ex = self._fresh_executor()
                        try:
                            cap = await loop.run_in_executor(ex, self._open)
                            self._cap = cap
                        except Exception:  # noqa: BLE001
                            await asyncio.sleep(0.5)
                        consecutive_fail = 0
                    await asyncio.sleep(0.1)
                    continue
                consecutive_fail = 0
                yield Frame(
                    camera_id=self.camera_id,
                    seq=self._seq,
                    ts=time.time(),
                    image=img,
                )
                self._seq += 1
        finally:
            if self._cap is not None:
                try:
                    self._cap.release()
                except Exception:  # noqa: BLE001
                    pass
                self._cap = None
            if self._exec is not None:
                self._exec.shutdown(wait=False)
                self._exec = None

    async def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        if self._exec is not None:
            self._exec.shutdown(wait=False)
            self._exec = None
