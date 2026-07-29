"""Synthetic camera that draws a 'person' rectangle bobbing around the frame.

Lets us exercise the whole pipeline + UI without any real hardware.
"""
from __future__ import annotations

import asyncio
import math
import time
from typing import AsyncIterator

import numpy as np

from .source import CameraSource, Frame


class MockCameraSource(CameraSource):
    WIDTH = 640
    HEIGHT = 480
    FPS = 15.0

    # Per-room background tints so the four mock feeds read as distinct
    # spaces (Kitchen / Front Door / Floor-2 Hallway / Back Yard).
    ROOM_TINTS = [
        (60, 40, 20),   # warm kitchen
        (30, 40, 70),   # cool entryway
        (50, 30, 55),   # upstairs hallway
        (20, 60, 35),   # exterior / yard
    ]

    def __init__(self, source: str):
        super().__init__(source, camera_id=source.replace("mock://", "cam_mock_"))
        self._seq = 0
        try:
            self._idx = int(source.replace("mock://", ""))
        except ValueError:
            self._idx = abs(hash(source)) % 4
        # Phase offset + scale per source so multiple mock cams look different
        self._phase = (self._idx * 0.27 + 0.13) % 1.0
        self._scale = 0.85 + 0.12 * (self._idx % 3)
        self._tint = self.ROOM_TINTS[self._idx % len(self.ROOM_TINTS)]

    async def frames(self) -> AsyncIterator[Frame]:
        period = 1.0 / self.FPS
        next_t = time.monotonic()
        while True:
            frame_img = self._render()
            yield Frame(
                camera_id=self.camera_id,
                seq=self._seq,
                ts=time.time(),
                image=frame_img,
            )
            self._seq += 1
            next_t += period
            sleep = next_t - time.monotonic()
            if sleep > 0:
                await asyncio.sleep(sleep)
            else:
                next_t = time.monotonic()

    def _render(self) -> np.ndarray:
        # Background: per-room tinted gradient
        img = np.zeros((self.HEIGHT, self.WIDTH, 3), dtype=np.uint8)
        grad = np.linspace(16, 60, self.HEIGHT, dtype=np.uint16)
        tb, tg, tr = self._tint
        img[:, :, 0] = (grad + tb).clip(0, 255).astype(np.uint8)[:, None]
        img[:, :, 1] = (grad // 2 + tg).clip(0, 255).astype(np.uint8)[:, None]
        img[:, :, 2] = (grad // 3 + tr).clip(0, 255).astype(np.uint8)[:, None]

        # "Person" rectangle moving in figure-8 (scale varies per room)
        t = time.monotonic() + self._phase * 6.0
        cx = int(self.WIDTH / 2 + math.sin(t * 0.7) * self.WIDTH * 0.3)
        cy = int(self.HEIGHT / 2 + math.sin(t * 1.4) * self.HEIGHT * 0.2)
        w, h = int(80 * self._scale), int(200 * self._scale)
        x1, y1 = max(0, cx - w // 2), max(0, cy - h // 2)
        x2, y2 = min(self.WIDTH, cx + w // 2), min(self.HEIGHT, cy + h // 2)
        # Body
        img[y1:y2, x1:x2] = (140, 180, 100)
        # Head
        hy1, hy2 = max(0, y1 - 40), y1
        hx1, hx2 = max(0, cx - 20), min(self.WIDTH, cx + 20)
        img[hy1:hy2, hx1:hx2] = (180, 160, 200)

        # Scanline so it looks futuristic in the UI
        img[::8, :] = (img[::8, :].astype(np.int16) + 12).clip(0, 255).astype(np.uint8)
        return img
