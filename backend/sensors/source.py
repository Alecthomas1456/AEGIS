"""WiFi CSI sensor source abstraction + factory.

Mirrors ``backend/cameras/source.py``: a ``SensorSource`` yields a stream of
``SensorReading``s forever, throttling itself. A ``PerSensorPipeline`` consumes
that stream, runs DSP, and broadcasts presence/motion/breathing.

The hardware reality this is built around: a single ESP32-S3 is a 1x1 SISO
radio (~56 CSI subcarriers). That reliably yields *presence*, *motion*
(still/active), a *coarse 1-3 person count*, and a *breathing-band* estimate.
Reliable heart rate needs an add-on mmWave module; true skeletal pose stays
camera-driven. The DSP and schemas are honest about this — see ``dsp.py``.
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

import numpy as np


@dataclass
class SensorReading:
    """One CSI (or vitals) record from a node.

    ``csi_amp`` is per-subcarrier amplitude (the workhorse for presence/motion/
    breathing). ``csi_phase`` is optional (sanitised phase, used later for
    coarse localisation in a multi-node mesh). ``vitals`` carries values from
    an optional mmWave module (heart/breathing) when present — kept separate so
    vitals stay clearly hardware-gated.
    """

    node_id: str
    seq: int
    ts: float
    rssi: int = 0
    csi_amp: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float32))
    csi_phase: Optional[np.ndarray] = None
    vitals: Optional[dict] = None  # {"heart_bpm": float, "breathing_bpm": float}
    # Optional simulation/feature hints (used by the mock + mmWave paths):
    #   motion_energy — how much broadband motion right now (drives the new
    #     sustained-motion / persistence gate; real RuView nodes carry this too).
    #   persons — per-person vitals list for same-room multi-person simulation,
    #     written straight into state.per_person_vitals.
    motion_energy: Optional[float] = None
    persons: Optional[list] = None
    # Ground-truth simulation payload. When set (forced mock scenarios), the
    # pipeline writes the scene directly from it instead of running the DSP — so
    # 'sit'/'walk'/'two'/etc. are DETERMINISTIC and need no empty warm-up. The
    # 'auto' scenario leaves this None and exercises the real DSP path.
    sim: Optional[dict] = None


class SensorSource(abc.ABC):
    def __init__(self, source: str, node_id: str | None = None):
        self.source = source
        self.node_id = node_id or source

    @abc.abstractmethod
    async def readings(self) -> AsyncIterator[SensorReading]:
        """Yield readings forever. Implementations should sleep to throttle."""
        ...

    async def close(self) -> None:
        pass


def build_sensor_source(source: str) -> SensorSource:
    """Build a SensorSource from a URI string.

    Supported:
      mocksensor://<id>   - synthetic CSI (presence/motion/breathing), no hardware
      csiws://<node_id>   - live ESP32-S3 CSI streamed in over WebSocket (Phase 2)
      mmwave://<node_id>  - optional mmWave vitals node (Phase 4)
    """
    if source.startswith("mocksensor://"):
        from .mock_source import MockSensorSource

        return MockSensorSource(source)
    if source.startswith("csiws://"):
        from .network_source import NetworkSensorSource

        return NetworkSensorSource(source)
    if source.startswith("mmwave://"):
        # Phase 4: real mmWave ingest. Until then, route through the network
        # source (queue-backed) so the node still appears + can be fed.
        from .network_source import NetworkSensorSource

        return NetworkSensorSource(source)
    raise ValueError(f"Unknown sensor source scheme: {source}")
