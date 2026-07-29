"""Runtime-tunable knobs, editable live from the Settings tab.

Kept separate from pydantic Settings (which is env/boot config). These can be
changed at runtime via /api/settings without a restart; the pipeline and
scheduler read them every loop.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger("aegis.runtime")


@dataclass
class RuntimeConfig:
    # Recognition
    face_match_threshold: float = 0.48   # cosine cutoff to call it the same person
    unknown_debounce: int = 4            # unmatched frames before minting a stranger
    face_embed_every_n: int = 8          # embed cadence per track (CPU budget)
    capture_retention_days: int = 0      # auto-delete captures older than N days (0 = keep)
    bin_retention_days: int = 30         # delete bin: purge soft-deleted after N days (0 = immediate)
    skip_known_captures: bool = False    # storage saver: don't keep daily captures for known people
    motion_record: bool = False          # save a clip when motion is detected
    motion_record_seconds: float = 6.0   # length of motion clips
    auto_delete_known_clips: bool = False  # soft-delete clips that only show recognised people
    anomaly_alerts: bool = True          # insight when a known person is here at an unusual time
    # Notifications
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    quiet_hours_start: int = 23      # 0..23 (e.g. 23 = 11pm). Set both equal to disable.
    quiet_hours_end: int = 7         # 0..23 (e.g. 7  = 7am)
    notify_perimeter: bool = True
    notify_loitering: bool = True
    notify_watchlist: bool = True
    notify_insight: bool = False     # rule-based insights default off (chatty)
    notify_incident: bool = True     # incidents raised by the detection layer
    notify_agent_notify: bool = True # messages the connected agent sends you
    notify_macos_banner: bool = True # local OS-level banner on the host
    # Agent / MCP. AEGIS runs no language model of its own — an external agent
    # connects over MCP and is woken by incidents.
    incident_webhook_url: str = ""       # optional POST target for every incident
    agent_notify_floor: str = "medium"   # info|low|medium|high|critical
    auto_mode_enabled: bool = False      # let the learned schedule switch modes
    require_auth_local: bool = True      # demand a passcode even from localhost
    # Audio intelligence (local transcription, never leaves the machine)
    audio_enabled: bool = False
    audio_model: str = "base.en"
    audio_retention_days: int = 14
    audio_name_learning: bool = True     # suggest names heard in speech
    # Alerts
    alerts_enabled: bool = True
    loiter_seconds: float = 60.0
    # WiFi sensing (ESP32-S3 CSI presence layer)
    sensors_enabled: bool = True          # master switch for the WiFi layer
    sensor_test_mode: bool = True         # run 3 simulated nodes (no hardware)
    csi_presence_threshold: float = 1.8   # variance ratio vs empty-room baseline
    csi_motion_threshold: float = 3.0     # above this = "active" (vs "still")
    breathing_enabled: bool = True        # coarse breathing from CSI
    vitals_enabled: bool = False          # heart rate (needs mmWave module)
    sensor_fusion_enabled: bool = True    # emit WiFi presence into the 3D house
    occupancy_anomaly_alerts: bool = True # flag presence in normally-empty rooms
    notify_occupancy_anomaly: bool = True
    notify_fall: bool = True
    notify_vitals: bool = False
    # WiFi-alone gait identification. OFF by default: a single SISO node's gait
    # signature is a weak biometric, so we COLLECT enrollment data whenever a
    # camera confirms someone, but only let WiFi name a person on its own (low
    # confidence, never for critical alerts) once you opt in here.
    wifi_gait_id_enabled: bool = False
    # Radio-tomographic localization from board-to-board link RSSI (the edited
    # RuView firmware streams it). When the boards are hearing each other and the
    # empty-room baseline is learned, this triangulates position from the links a
    # body disturbs. Off until ≥2 boards run the link-mode firmware + are placed.
    wifi_rti_enabled: bool = False
    # How many people the RTI image is allowed to report at once. DEFAULT 1 —
    # 3 boards physically cannot separate two bodies, and reporting a second
    # blob from a 3-link image is what produced phantom people historically.
    # Raise this ONLY with ≥4-6 boards spread around the room (see
    # rti_tracker.MULTI_PERSON_MIN_LINKS); the tracker refuses to multi-target
    # below that link count regardless of this value.
    wifi_rti_max_people: int = 1
    # Household. Set during onboarding. `RuntimeConfig.update` only assigns to
    # fields that already exist, so without these declarations the values the
    # setup flow posts were silently dropped and the UI had to fall back to
    # browser-local storage.
    user_name: str = ""
    home_address: str = ""
    home_lat: float = 0.0
    home_lon: float = 0.0
    # The user has been through setup and left it. Separate from "a passcode
    # exists": every setup step is skippable, so completion is a decision the
    # user makes, not something inferred from what they configured.
    setup_completed: bool = False
    # Display
    night_mode_auto: bool = True

    def to_dict(self) -> dict:
        return asdict(self)

    def update(self, data: dict) -> None:
        for k, v in data.items():
            if hasattr(self, k) and v is not None:
                cur = getattr(self, k)
                try:
                    setattr(self, k, type(cur)(v))
                except (TypeError, ValueError):
                    pass


_runtime: RuntimeConfig | None = None
_path: Path | None = None


def init_runtime(path: Path) -> "RuntimeConfig":
    global _runtime, _path
    _path = Path(path)
    cfg = RuntimeConfig()
    if _path.exists():
        try:
            cfg.update(json.loads(_path.read_text()))
        except Exception as e:  # noqa: BLE001
            log.warning("runtime config load failed (%s)", e)
    _runtime = cfg
    # Persist immediately so the on-disk schema always reflects the current
    # set of fields (any newly-added defaults become visible to the user).
    save_runtime()
    return cfg


def get_runtime() -> RuntimeConfig:
    global _runtime
    if _runtime is None:
        _runtime = RuntimeConfig()
    return _runtime


def save_runtime() -> None:
    if _path is None or _runtime is None:
        return
    try:
        _path.parent.mkdir(parents=True, exist_ok=True)
        _path.write_text(json.dumps(_runtime.to_dict(), indent=2))
    except Exception as e:  # noqa: BLE001
        log.warning("runtime config save failed (%s)", e)
