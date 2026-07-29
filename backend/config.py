"""Settings loaded from .env via pydantic-settings."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class CameraAnchor(dict):
    """Loose dict subclass so JSON in .env stays simple."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    aegis_mode: Literal["mock", "live"] = "mock"
    # auto: live -> Real(torch) -> Lite(mediapipe) -> mock ; mock -> mock.
    # Force one explicitly with VISION_BACKEND=lite|real|mock.
    vision_backend: Literal["auto", "real", "lite", "mock"] = "auto"

    # API keys
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Cameras
    camera_sources: str = "mock://0,mock://1,mock://2,mock://3"
    camera_anchors: str = "{}"

    # Paths
    world_config_path: str = "data/world_config.json"
    world_splat_path: str = "data/splat/house_splat.ply"
    # Directory holding a photogrammetry mesh export (Polycam GLTF/GLB +
    # its .bin/textures). Served statically at /model/ so relative asset
    # URIs inside the .gltf resolve.
    world_model_dir: str = "data/model"
    known_persons_dir: str = "data/known_persons"
    watchlist_dir: str = "data/watchlist"
    captures_dir: str = "data/captures"
    evidence_dir: str = "data/evidence"
    db_path: str = "data/aegis.db"

    # Server
    host: str = "127.0.0.1"
    port: int = 8000

    # Perf
    ws_frame_hz: float = 10.0
    heavy_frame_skip: int = 3
    incident_poll_seconds: float = 15.0

    @field_validator("camera_sources")
    @classmethod
    def _strip_sources(cls, v: str) -> str:
        return v.strip()

    @property
    def camera_source_list(self) -> list[str]:
        return [s.strip() for s in self.camera_sources.split(",") if s.strip()]

    @property
    def camera_anchor_map(self) -> dict[str, dict[str, Any]]:
        try:
            return json.loads(self.camera_anchors) if self.camera_anchors else {}
        except json.JSONDecodeError:
            return {}

    def anchor_for(self, source: str) -> dict[str, Any]:
        anchors = self.camera_anchor_map
        return anchors.get(
            source,
            {"pos": [0, 1.5, 0], "rot_quat": [0, 0, 0, 1], "fov_deg": 78, "zone": "Unknown"},
        )

    def abs_path(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else ROOT / p


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
