"""Pydantic models for WebSocket messages and shared DTOs.

These are mirrored in frontend/src/types/messages.ts. If you change one, change
the other.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


# --- Geometry ---

Vec3 = tuple[float, float, float]
Quat = tuple[float, float, float, float]
BBox = tuple[float, float, float, float]  # x1, y1, x2, y2 in pixels


class CameraAnchor(BaseModel):
    pos: Vec3
    rot_quat: Quat = (0.0, 0.0, 0.0, 1.0)
    fov_deg: float = 78.0
    zone: str = "Unknown"


class CameraInfo(BaseModel):
    camera_id: str
    anchor: CameraAnchor
    fov_deg: float = 78.0


# --- Person ---

PersonStatus = Literal["known", "unknown", "repeat_unknown", "watchlist"]


class Keypoint(BaseModel):
    x: float
    y: float
    conf: float = 1.0


class Clothing(BaseModel):
    top_color: str = "unknown"
    top_type: str = "unknown"
    bottom_color: str = "unknown"


class PersonObject(BaseModel):
    track_id: int
    person_id: str | None = None
    name: str = "UNKNOWN"
    status: PersonStatus = "unknown"
    bbox: BBox
    mask_rle: str | None = None  # COCO RLE encoded
    keypoints: list[Keypoint] = Field(default_factory=list)
    world_pos: Vec3 = (0.0, 0.0, 0.0)
    velocity: Vec3 = (0.0, 0.0, 0.0)
    speed: float = 0.0
    distance_m: float = 0.0
    approach_rate: float = 0.0
    threat: float = 0.0
    face_capture_url: str | None = None
    clothing: Clothing = Field(default_factory=Clothing)
    confidence: float = 0.0
    camera_id: str = ""
    # --- Phase 2 spatial fields (optional, defaulted; back-compat) ---
    zone: str = ""
    floor: int = 0
    height_estimate: float = 0.0
    keypoints_world: list[Vec3] = Field(default_factory=list)
    # --- WiFi-sensing fields (optional, defaulted; back-compat) ---
    # ``source`` distinguishes a camera-detected person from a WiFi-only
    # presence and a fused track, so the UI can label it honestly. The vitals
    # and ``id_confidence`` ride here so WiFi people render through the existing
    # person stream with no new plumbing.
    source: Literal["camera", "wifi", "fused"] = "camera"
    activity: str = ""               # "still" | "moving" | "present" | ...
    breathing_bpm: float | None = None
    heart_bpm: float | None = None
    id_confidence: float = 1.0       # 0..1 — how sure we are of the identity
    kind: str = "person"             # "person" | "pet" | "uncertain" (WiFi vitals)
    # --- Provenance (additive; cameras keep the defaults) ---------------------
    # Which signals support this person existing at all. WiFi-derived people
    # carry e.g. ["breathing", "motion", "rti", "link_drop", "vitals"] so the UI
    # and the MCP agent can see WHY something was reported, not just that it was.
    evidence: list[str] = Field(default_factory=list)
    # True when the position/existence is INFERRED (WiFi sensing) rather than
    # directly observed by a camera. Never fabricated data — an honest label.
    is_estimate: bool = False
    # True when this person came from a simulated/mock sensor, not real hardware.
    is_mock: bool = False


# --- WS messages ---


class FrameMsg(BaseModel):
    type: Literal["frame"] = "frame"
    ts: float
    camera_id: str
    frame_seq: int
    image_url: str | None = None
    persons: list[PersonObject] = Field(default_factory=list)
    camera: CameraInfo


EventLevel = Literal["info", "ok", "warn", "alert"]


class EventMsg(BaseModel):
    type: Literal["event"] = "event"
    ts: float
    level: EventLevel = "info"
    text: str
    person_id: str | None = None
    camera_id: str | None = None
    meta: dict | None = None


class IncidentMsg(BaseModel):
    """A detection worth waking someone over.

    Broadcast to the UI and, in parallel, handed to every MCP client parked on
    `wait_for_incident`. Everything needed to investigate is attached up front.
    """
    type: Literal["incident"] = "incident"
    id: str
    ts: float
    kind: str
    severity: Literal["info", "low", "medium", "high", "critical"] = "info"
    title: str
    detail: str = ""
    camera_id: str | None = None
    person_ids: list[str] = Field(default_factory=list)
    clip_id: str | None = None
    zone: str | None = None
    floor: int | None = None
    mode: str = "home"
    evidence: list[str] = Field(default_factory=list)
    status: str = "open"
    agent_notes: list[dict] = Field(default_factory=list)
    meta: dict = Field(default_factory=dict)


class ModeChangedMsg(BaseModel):
    type: Literal["mode_changed"] = "mode_changed"
    ts: float
    mode: str
    previous: str = ""
    source: str = "user"      # user | schedule | agent | api
    note: str = ""


class AgentActivityMsg(BaseModel):
    """One call the connected MCP agent made, so the UI can show its work."""
    type: Literal["agent_activity"] = "agent_activity"
    ts: float
    agent: str
    tool: str
    path: str = ""
    method: str = ""
    ok: bool = True
    status: int = 200
    duration_ms: float = 0.0
    detail: dict = Field(default_factory=dict)


class TranscriptMsg(BaseModel):
    """A locally transcribed utterance. Never leaves the machine."""
    type: Literal["transcript"] = "transcript"
    ts: float
    text: str
    confidence: float = 0.0
    duration_s: float = 0.0
    camera_id: str | None = None
    speaker_person_id: str | None = None
    names_detected: list[str] = Field(default_factory=list)


class HeatCell(BaseModel):
    gx: int
    gz: int
    count: int


class HeatmapUpdateMsg(BaseModel):
    type: Literal["heatmap_update"] = "heatmap_update"
    floor: int
    cells: list[HeatCell] = Field(default_factory=list)


SensorMotion = Literal["still", "active", "none"]


class SensorFrameMsg(BaseModel):
    """Per-node WiFi CSI reading after DSP — presence/motion/occupancy/vitals."""

    type: Literal["sensor_frame"] = "sensor_frame"
    ts: float
    node_id: str
    room: str = ""
    zone: str = ""
    floor: int = 0
    world_pos: Vec3 = (0.0, 0.0, 0.0)
    present: bool = False
    motion: SensorMotion = "none"
    occupancy: int = 0
    presence_score: float = 0.0
    breathing_bpm: float | None = None
    heart_bpm: float | None = None
    rssi: int = 0


class SensorStatusMsg(BaseModel):
    """Node liveness heartbeat — drives the online/offline dot + RSSI in the UI."""

    type: Literal["sensor_status"] = "sensor_status"
    node_id: str
    online: bool = False
    rssi: int = 0
    uptime_s: float = 0.0
    fw_version: str = ""
    last_seen: float = 0.0


class RoomPersonVitals(BaseModel):
    """One detected person's vitals + inferred activity, for the room readout."""

    breathing_bpm: float | None = None
    heart_bpm: float | None = None
    activity: str = ""          # "sitting" | "sleeping" | "moving" | "standing" | ...
    kind: str = "person"        # "person" | "pet" | "uncertain"
    # --- Provenance (additive) ---
    confidence: float = 0.0     # derived from lock + signal strength, never fixed
    evidence: list[str] = Field(default_factory=list)  # breathing | vitals | motion
    is_estimate: bool = True    # WiFi people are always inferred, never seen
    is_mock: bool = False       # came from a simulated node


class RoomCount(BaseModel):
    room: str
    floor: int = 0
    count: int = 0              # confirmed people in this room (0 = present/motion only)
    present: bool = False
    motion: SensorMotion = "none"
    approx: bool = False        # True when count >= 2 (best-effort on this hardware)
    confidence: float = 0.0
    people: list[RoomPersonVitals] = Field(default_factory=list)
    # --- Provenance (additive) ---
    is_estimate: bool = True    # room counts are inferred from RF, not observed
    is_mock: bool = False       # every board backing this room is simulated


class RoomCountMsg(BaseModel):
    """Authoritative per-room / whole-house people count + vitals from the WiFi
    sensing layer. The primary 'how many people, where, doing what' readout."""

    type: Literal["room_counts"] = "room_counts"
    ts: float
    total: int = 0
    approx: bool = False
    floors: dict[str, int] = Field(default_factory=dict)  # floor idx (str) -> count
    rooms: list[RoomCount] = Field(default_factory=list)
    # House-model learning so the House view can show it learning/adapting.
    learning_state: str = "ready"     # waiting | learning | adapting | ready
    learned_pct: int = 100


class OnboardingProgressMsg(BaseModel):
    """Live flash/provision progress streamed to the onboarding wizard."""

    type: Literal["onboarding_progress"] = "onboarding_progress"
    stage: str = ""           # prepare | compile | upload | done | error
    pct: int = 0
    msg: str = ""
    node_id: str = ""
    done: bool = False
    error: str = ""


class WorldConfigMsg(BaseModel):
    type: Literal["world_config"] = "world_config"
    config: dict


class SpacesMsg(BaseModel):
    """The list of user homes ("Spaces") + which one is active. Pushed so every
    client's Spaces manager + first-run gating stays in sync."""

    type: Literal["spaces"] = "spaces"
    spaces: list[dict] = Field(default_factory=list)
    active_id: str | None = None
    needs_setup: bool = False


class ReconstructProgressMsg(BaseModel):
    """Live progress of a video/photo -> 3D Gaussian-splat reconstruction job,
    streamed to the Space wizard so the user watches their home build."""

    type: Literal["reconstruct_progress"] = "reconstruct_progress"
    space_id: str = ""
    job_id: str = ""
    stage: str = ""          # queued | frames | sfm | train | finalize | done | error
    pct: int = 0
    msg: str = ""
    done: bool = False
    error: str = ""
    warning: str = ""        # non-fatal note, e.g. "partial scan"


# --- REST DTOs ---


class PersonProfile(BaseModel):
    id: str
    name: str
    status: PersonStatus
    visit_count: int
    first_seen: float
    last_seen: float
    flagged: bool
    is_family: bool = False
    screenshots: list[str] = Field(default_factory=list)
    notes: str = ""
