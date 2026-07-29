"""World config round-trip + one-time env migration."""
import json
from pathlib import Path

from backend.world import (
    WorldConfig,
    default_mock_world,
    load_world,
    save_world,
)


class _Settings:
    """Minimal stand-in exposing only what load_world touches."""

    def __init__(self, path: Path, sources, anchors):
        self.world_config_path = str(path)
        self._sources = sources
        self._anchors = anchors

    @property
    def camera_source_list(self):
        return self._sources

    @property
    def camera_anchor_map(self):
        return self._anchors

    def abs_path(self, rel: str) -> Path:
        return Path(rel)


def test_world_config_json_roundtrip():
    cfg = default_mock_world()
    raw = json.dumps(cfg.model_dump())
    back = WorldConfig.model_validate(json.loads(raw))
    assert [c.cam_id for c in back.cameras] == [c.cam_id for c in cfg.cameras]
    assert [z.id for z in back.zones] == [z.id for z in cfg.zones]
    assert [f.idx for f in back.floors] == [f.idx for f in cfg.floors]


def test_save_world_atomic(tmp_path):
    p = tmp_path / "world.json"
    save_world(default_mock_world(), p)
    assert p.exists()
    data = json.loads(p.read_text())
    assert "cameras" in data and len(data["cameras"]) == 4
    # No leftover temp files.
    assert not list(tmp_path.glob("*.tmp"))


def test_env_migration_happens_exactly_once(tmp_path):
    p = tmp_path / "world.json"
    s = _Settings(p, ["mock://0", "mock://1", "mock://2", "mock://3"], {})

    assert not p.exists()
    cfg1 = load_world(s)
    assert p.exists()
    assert len(cfg1.cameras) == 4

    # Hand-edit the persisted file; a second load must read it back, NOT
    # re-migrate from env (which would clobber this change).
    edited = json.loads(p.read_text())
    edited["cameras"][0]["zone"] = "EDITED_ZONE"
    p.write_text(json.dumps(edited))

    cfg2 = load_world(s)
    assert cfg2.cameras[0].zone == "EDITED_ZONE"


def test_migration_from_env_anchors(tmp_path):
    p = tmp_path / "world.json"
    s = _Settings(
        p,
        ["rtsp://door"],
        {"rtsp://door": {"pos": [3, 2, 1], "fov_deg": 90, "zone": "Door"}},
    )
    cfg = load_world(s)
    assert len(cfg.cameras) == 1
    cam = cfg.cameras[0]
    assert cam.world_position == [3.0, 2.0, 1.0]
    assert cam.fov_h == 90
    assert cam.zone == "Door"
