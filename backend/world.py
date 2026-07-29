"""Canonical world model: floors, zones, cameras.

``data/world_config.json`` is the single source of truth. On first boot with
no file we migrate from the existing ``CAMERA_ANCHORS`` env JSON (live) or
synthesize the 4-camera / 2-floor + exterior demo (mock). Saves are atomic.

This module deliberately depends only on pydantic + stdlib so it can be
imported anywhere without cycles.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

log = logging.getLogger("aegis.world")


class Floor(BaseModel):
    idx: int
    name: str
    y_min: float = 0.0
    y_max: float = 2.8


class Zone(BaseModel):
    id: str
    floor: int
    name: str
    polygon: list[list[float]] = Field(default_factory=list)  # [[x,z], ...]
    is_exterior: bool = False
    watch_after_hour: Optional[int] = None  # 0-23, None = always-quiet


class CameraSpec(BaseModel):
    cam_id: str
    source: str
    name: str = ""                    # friendly label e.g. "Front Door"
    placement: str = "inside"         # "inside" | "outside" → controls which tab it shows on
    world_position: list[float] = Field(default_factory=lambda: [0.0, 1.5, 0.0])
    world_rotation_euler_deg: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    fov_h: float = 78.0
    resolution: list[int] = Field(default_factory=lambda: [640, 480])
    floor: int = 0
    zone: str = ""

    def to_anchor(self) -> dict:
        """Project to the loose ``anchor`` dict the pipeline/geometry expect."""
        return {
            "pos": list(self.world_position),
            "rot_quat": list(_euler_deg_to_quat(*self.world_rotation_euler_deg)),
            "fov_deg": self.fov_h,
            "zone": self.zone,
            "cam_id": self.cam_id,
            "floor": self.floor,
        }


class SensorSpec(BaseModel):
    """A WiFi CSI sensing node (ESP32-S3) placed in the house.

    Mirrors CameraSpec's role for the vision layer: a fixed point in the world
    with a room/zone/floor, persisted in world_config.json. ``role`` and
    ``kind`` let a node be a plain presence sensor, a mesh anchor (TX), or an
    mmWave vitals node. ``paired_camera`` is the camera used to camera-assist
    gait enrollment (Phase 3)."""

    node_id: str
    source: str                       # mocksensor://0, csiws://<id>, mmwave://<id>
    name: str = ""                    # friendly label e.g. "Hallway"
    kind: str = "csi"                 # "csi" | "mmwave"
    world_position: list[float] = Field(default_factory=lambda: [0.0, 1.0, 0.0])
    floor: int = 0
    zone: str = ""
    room: str = ""                    # human room label (free text)
    role: str = "presence"            # "presence" | "anchor" | "vitals"
    coverage_radius: float = 4.0      # meters, for the 3D coverage disc
    rssi: int = 0
    paired_camera: str = ""           # cam_id for camera-assisted gait enroll
    online: bool = False
    # RuView firmware nodes stream UDP packets tagged with a numeric node id
    # (u8). This maps an incoming RuView packet to this AEGIS sensor.
    ruview_node_id: int = 0
    firmware: str = "aegis"           # "aegis" (our .ino) | "ruview" (prebuilt)


class WorldConfig(BaseModel):
    floors: list[Floor] = Field(default_factory=list)
    zones: list[Zone] = Field(default_factory=list)
    cameras: list[CameraSpec] = Field(default_factory=list)
    sensors: list[SensorSpec] = Field(default_factory=list)

    def camera_for_source(self, source: str) -> Optional[CameraSpec]:
        for c in self.cameras:
            if c.source == source:
                return c
        return None

    def sensor_for_source(self, source: str) -> Optional[SensorSpec]:
        for s in self.sensors:
            if s.source == source:
                return s
        return None


def camera_id_for_source(source: str) -> str:
    """Derive the canonical cam_id, matching the CameraSource subclasses so
    world-config IDs line up with the camera_id frames are published under."""
    if source.startswith("mock://"):
        return source.replace("mock://", "cam_mock_")
    if source.startswith("cv://"):
        return f"cam_cv_{source.removeprefix('cv://')}"
    if source.startswith("file://"):
        return f"cam_file_{source.removeprefix('file://')}"
    if source.startswith("ext://"):
        return f"cam_ext_{source.removeprefix('ext://')}"
    if source.startswith("rtsp://"):
        # Matches RTSPCameraSource's zero-padded convention.
        return f"cam_rtsp_{abs(hash(source)) % 10000:04d}"
    return source.replace("://", "_")


def sensor_id_for_source(source: str) -> str:
    """Canonical node_id from a sensor source URI (matches the *Source classes)."""
    if source.startswith("mocksensor://"):
        return source.replace("mocksensor://", "sensor_mock_")
    if source.startswith("csiws://"):
        return source.removeprefix("csiws://")
    if source.startswith("mmwave://"):
        return source.removeprefix("mmwave://")
    return source.replace("://", "_")


def _euler_deg_to_quat(rx: float, ry: float, rz: float):
    import math

    cx, sx = math.cos(math.radians(rx) / 2), math.sin(math.radians(rx) / 2)
    cy, sy = math.cos(math.radians(ry) / 2), math.sin(math.radians(ry) / 2)
    cz, sz = math.cos(math.radians(rz) / 2), math.sin(math.radians(rz) / 2)
    # XYZ intrinsic
    w = cx * cy * cz + sx * sy * sz
    x = sx * cy * cz - cx * sy * sz
    y = cx * sy * cz + sx * cy * sz
    z = cx * cy * sz - sx * sy * cz
    return (x, y, z, w)


# --- Canonical mock world ---------------------------------------------------


def default_mock_world() -> WorldConfig:
    """Four cameras across two floors + exterior, with demo zones.

    Camera heights are chosen so the synthetic figure-8 mock person lands
    inside the matching zone polygon and the correct floor band (the legacy
    pinhole has no pitch, so world-Y tracks the camera height).
    """
    floors = [
        Floor(idx=0, name="Ground", y_min=0.0, y_max=2.8),
        Floor(idx=1, name="Upper", y_min=3.0, y_max=5.8),
        Floor(idx=-1, name="Exterior", y_min=-5.0, y_max=50.0),
    ]
    zones = [
        Zone(
            id="kitchen", floor=0, name="Kitchen",
            polygon=[[-3, 1], [3, 1], [3, 5], [-3, 5]],
        ),
        Zone(
            id="front_door", floor=0, name="Front Door",
            polygon=[[3.5, 1], [8.5, 1], [8.5, 5], [3.5, 5]],
        ),
        Zone(
            id="hallway2", floor=1, name="Floor-2 Hallway",
            polygon=[[-3, 9], [3, 9], [3, 13], [-3, 13]],
        ),
        # Camera-blind room: no camera covers it, so WiFi presence is the only
        # way to know someone is in here — this is what makes the demo show a
        # WiFi-only presence blob in the 3D house.
        Zone(
            id="bedroom", floor=1, name="Bedroom",
            polygon=[[3.5, 9], [8.5, 9], [8.5, 13], [3.5, 13]],
            watch_after_hour=1,
        ),
        Zone(
            id="back_yard", floor=-1, name="Back Yard",
            polygon=[[-4, -9], [4, -9], [4, -3], [-4, -3]],
            is_exterior=True, watch_after_hour=21,
        ),
    ]
    cameras = [
        CameraSpec(
            cam_id="cam_mock_0", source="mock://0",
            world_position=[0.0, 1.2, 0.0], world_rotation_euler_deg=[0, 0, 0],
            fov_h=78, resolution=[640, 480], floor=0, zone="kitchen",
        ),
        CameraSpec(
            cam_id="cam_mock_1", source="mock://1",
            world_position=[6.0, 1.2, 0.0], world_rotation_euler_deg=[0, 0, 0],
            fov_h=78, resolution=[640, 480], floor=0, zone="front_door",
        ),
        CameraSpec(
            cam_id="cam_mock_2", source="mock://2",
            world_position=[0.0, 4.2, 8.0], world_rotation_euler_deg=[0, 0, 0],
            fov_h=78, resolution=[640, 480], floor=1, zone="hallway2",
        ),
        CameraSpec(
            cam_id="cam_mock_3", source="mock://3",
            world_position=[0.0, -1.0, -8.0], world_rotation_euler_deg=[0, 0, 0],
            fov_h=78, resolution=[640, 480], floor=-1, zone="back_yard",
        ),
    ]
    # Three demo WiFi nodes (the 3-pack the user bought). Two sit in rooms a
    # camera also covers (so fusion/handoff has something to cooperate with);
    # the third sits in the camera-blind Bedroom so its presence shows up as a
    # WiFi-only blob in the 3D house with no hardware attached.
    sensors = [
        SensorSpec(
            node_id="sensor_mock_0", source="mocksensor://0", name="Kitchen",
            world_position=[0.0, 1.0, 3.0], floor=0, zone="kitchen",
            room="Kitchen", role="anchor",
        ),
        SensorSpec(
            node_id="sensor_mock_1", source="mocksensor://1", name="Upstairs Hall",
            world_position=[0.0, 4.0, 11.0], floor=1, zone="hallway2",
            room="Upstairs Hallway", role="presence",
        ),
        SensorSpec(
            node_id="sensor_mock_2", source="mocksensor://2", name="Bedroom",
            world_position=[6.0, 4.0, 11.0], floor=1, zone="bedroom",
            room="Bedroom", role="presence",
        ),
    ]
    return WorldConfig(floors=floors, zones=zones, cameras=cameras, sensors=sensors)


# --- Env migration ----------------------------------------------------------


def _migrate_from_env(settings) -> WorldConfig:
    """Build a WorldConfig from CAMERA_SOURCES + CAMERA_ANCHORS env JSON.

    Falls back to the rich demo world for any mock sources / when no anchors
    are configured, so the new tabs always have something to show.
    """
    sources = settings.camera_source_list
    anchors = settings.camera_anchor_map
    all_mock = all(s.startswith("mock://") for s in sources) if sources else True

    if all_mock and not anchors:
        cfg = default_mock_world()
        # Trim/extend the demo to exactly the configured mock sources.
        by_src = {c.source: c for c in cfg.cameras}
        cams = []
        for s in sources:
            if s in by_src:
                cams.append(by_src[s])
            else:
                cams.append(
                    CameraSpec(
                        cam_id=s.replace("mock://", "cam_mock_"), source=s,
                        world_position=[0.0, 1.2, 0.0], floor=0, zone="kitchen",
                    )
                )
        if cams:
            cfg.cameras = cams
        return cfg

    cfg = default_mock_world()
    cams: list[CameraSpec] = []
    for s in sources:
        a = anchors.get(s, {})
        pos = list(a.get("pos", [0.0, 1.5, 0.0]))
        cams.append(
            CameraSpec(
                cam_id=camera_id_for_source(s),
                source=s,
                world_position=pos,
                world_rotation_euler_deg=[0, 0, 0],
                fov_h=float(a.get("fov_deg", 78)),
                resolution=[640, 480],
                floor=0,
                zone=str(a.get("zone", "")),
            )
        )
    if cams:
        cfg.cameras = cams
    return cfg


# --- Persistence ------------------------------------------------------------


def save_world(cfg: WorldConfig, path: Path) -> None:
    """Atomic write of the world config JSON."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(cfg.model_dump(), indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def load_world(settings) -> WorldConfig:
    """Load world config; migrate from env exactly once on first run."""
    path = settings.abs_path(settings.world_config_path)
    if path.exists():
        try:
            raw = json.loads(path.read_text())
            return WorldConfig.model_validate(raw)
        except Exception as e:  # noqa: BLE001
            log.warning("world_config.json invalid (%s) — regenerating", e)
    cfg = _migrate_from_env(settings)
    save_world(cfg, path)
    log.info("world config initialized at %s (%d cameras)", path, len(cfg.cameras))
    return cfg


class WorldStore:
    """Thread/async-safe mutable holder shared by pipelines + routers."""

    def __init__(self, cfg: WorldConfig, path: Path):
        self._cfg = cfg
        self._path = Path(path)
        self._lock = threading.Lock()

    def get(self) -> WorldConfig:
        with self._lock:
            return self._cfg

    def set(self, cfg: WorldConfig) -> WorldConfig:
        with self._lock:
            self._cfg = cfg
            save_world(cfg, self._path)
            return self._cfg

    def repoint(self, cfg: WorldConfig, path: Path) -> WorldConfig:
        """Swap the backing config + file path atomically.

        Used when the active Space changes: pipelines read ``get()`` every
        frame, so repointing here switches the live world (zones/cameras) under
        them with no restart. Persists the new config to its file."""
        with self._lock:
            self._cfg = cfg
            self._path = Path(path)
            save_world(cfg, self._path)
            return self._cfg

    @property
    def path(self) -> Path:
        with self._lock:
            return self._path

    def update_sensor(self, node_id: str, patch: dict) -> WorldConfig:
        """Apply a partial update to a sensor spec + persist."""
        with self._lock:
            for s in self._cfg.sensors:
                if s.node_id == node_id:
                    for key in (
                        "name", "room", "zone", "floor", "role", "kind",
                        "coverage_radius", "paired_camera", "world_position",
                    ):
                        if key in patch and patch[key] is not None:
                            setattr(s, key, patch[key])
            save_world(self._cfg, self._path)
            return self._cfg

    def update_camera(self, cam_id: str, anchor: dict) -> WorldConfig:
        with self._lock:
            for c in self._cfg.cameras:
                if c.cam_id == cam_id:
                    if "pos" in anchor:
                        c.world_position = list(anchor["pos"])
                    if "fov_deg" in anchor:
                        c.fov_h = float(anchor["fov_deg"])
                    if anchor.get("zone"):
                        c.zone = anchor["zone"]
                    if "rot_euler_deg" in anchor:
                        c.world_rotation_euler_deg = list(anchor["rot_euler_deg"])
            save_world(self._cfg, self._path)
            return self._cfg
