"""Camera source abstraction + factory."""
from __future__ import annotations

import abc
from dataclasses import dataclass
from typing import AsyncIterator

import numpy as np


@dataclass
class Frame:
    camera_id: str
    seq: int
    ts: float
    image: np.ndarray  # BGR uint8 HxWx3


class CameraSource(abc.ABC):
    def __init__(self, source: str, camera_id: str | None = None):
        self.source = source
        self.camera_id = camera_id or source

    @abc.abstractmethod
    async def frames(self) -> AsyncIterator[Frame]:
        """Yield frames forever. Implementations should sleep to throttle."""
        ...

    async def close(self) -> None:
        pass


def build_source(source: str) -> CameraSource:
    """Build a CameraSource from a URI string.

    Supported:
      mock://<id>   - synthetic procedural feed
      cv://<index>  - OpenCV webcam index
      rtsp://...    - RTSP URL via OpenCV
      file://path   - loop a video file
    """
    if source.startswith("mock://"):
        from .mock_source import MockCameraSource

        return MockCameraSource(source)
    if source.startswith("cv://"):
        from .opencv_source import OpenCVCameraSource

        return OpenCVCameraSource(source)
    if source.startswith("rtsp://"):
        from .rtsp_source import RTSPCameraSource

        return RTSPCameraSource(source)
    if source.startswith("file://"):
        from .opencv_source import OpenCVCameraSource

        return OpenCVCameraSource(source)
    raise ValueError(f"Unknown camera source scheme: {source}")
