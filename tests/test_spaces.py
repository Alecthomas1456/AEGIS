"""SpacesManager lifecycle + preset quarantine + autozone."""
import struct
from pathlib import Path

import numpy as np

from backend.recon.autozone import autozone_from_splat, read_ply_xyz
from backend.spaces import SpacesManager, ensure_cameras
from backend.world import Floor, WorldConfig, Zone, default_mock_world


class _Settings:
    def __init__(self, root: Path, mode="live", sources=None):
        self.root = root
        self.aegis_mode = mode
        self.camera_source_list = sources if sources is not None else ["cv://0"]

    def abs_path(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else self.root / p


def _mgr(tmp_path, mode="live", sources=None) -> SpacesManager:
    m = SpacesManager(_Settings(tmp_path, mode, sources))
    m.bootstrap()
    return m


def test_live_bootstrap_needs_setup(tmp_path):
    m = _mgr(tmp_path, mode="live")
    assert m.active_id() is None
    assert m.needs_setup() is True
    assert m.list_spaces() == []


def test_mock_bootstrap_seeds_demo(tmp_path):
    m = _mgr(tmp_path, mode="mock", sources=["mock://0"])
    assert m.needs_setup() is False
    assert len(m.list_spaces()) == 1
    assert m.world_store.get().zones  # demo has zones


def test_preset_is_quarantined(tmp_path):
    (tmp_path / "data/splat").mkdir(parents=True)
    (tmp_path / "data/world_config.json").write_text("{}")
    (tmp_path / "data/splat/house_splat.ply").write_text("ply")
    _mgr(tmp_path, mode="live")
    assert not (tmp_path / "data/world_config.json").exists()
    assert (tmp_path / "data/_deleted_preset/house_splat.ply").exists()
    assert (tmp_path / "data/_deleted_preset/world_config.json").exists()


def test_create_activate_save_delete(tmp_path):
    m = _mgr(tmp_path, mode="live")
    a = m.create("Home A")
    m.activate(a.id)
    assert m.active_id() == a.id
    assert m.needs_setup() is False
    # camera backfilled from live source
    assert any(c.source == "cv://0" for c in m.world_store.get().cameras)

    cfg = m.world_store.get()
    cfg.floors = [Floor(idx=0, name="G")]
    cfg.zones = [Zone(id="k", floor=0, name="Kitchen", polygon=[[0, 0], [1, 0], [1, 1], [0, 1]])]
    m.save_world(a.id, cfg)
    assert m._load_meta(a.id).zones == 1

    b = m.create("Home B")
    m.activate(b.id)
    # deleting active falls back to the remaining space
    new_active = m.delete(b.id)
    assert new_active == a.id
    assert len(m.list_spaces()) == 1


def test_delete_last_space_resets_to_setup(tmp_path):
    m = _mgr(tmp_path, mode="live")
    a = m.create("Only")
    m.activate(a.id)
    assert m.delete(a.id) is None
    assert m.needs_setup() is True


def test_import_splat_autozones(tmp_path):
    m = _mgr(tmp_path, mode="live")
    a = m.create("Scan")
    m.activate(a.id)
    ply = _make_binary_ply(_box_points())
    meta = m.import_splat(a.id, ply)
    assert meta.has_splat
    assert meta.floors >= 1 and meta.zones >= 1
    assert m.active_splat_path() is not None


def test_reset_keeps_splat_when_asked(tmp_path):
    m = _mgr(tmp_path, mode="live")
    a = m.create("Scan")
    m.activate(a.id)
    m.import_splat(a.id, _make_binary_ply(_box_points()))
    m.reset(a.id, clear_splat=False)
    assert m.splat_path(a.id).exists()
    assert m._load_meta(a.id).zones == 0  # zones cleared


def test_ensure_cameras_skips_mock():
    cfg = WorldConfig()
    assert ensure_cameras(cfg, ["mock://0"]) is False
    assert ensure_cameras(cfg, ["cv://0"]) is True
    assert cfg.cameras[0].source == "cv://0"


# --- autozone / ply ---------------------------------------------------------


def _box_points(n=4000) -> np.ndarray:
    rng = np.random.default_rng(0)
    return rng.uniform([-3, 0, -3], [3, 2.6, 3], size=(n, 3)).astype(np.float32)


def _make_binary_ply(xyz: np.ndarray) -> bytes:
    header = (
        "ply\nformat binary_little_endian 1.0\n"
        f"element vertex {len(xyz)}\n"
        "property float x\nproperty float y\nproperty float z\n"
        "end_header\n"
    ).encode()
    body = b"".join(struct.pack("<fff", *p) for p in xyz)
    return header + body


def test_read_ply_and_autozone(tmp_path):
    p = tmp_path / "s.ply"
    p.write_bytes(_make_binary_ply(_box_points()))
    pts = read_ply_xyz(p)
    assert pts is not None and pts.shape[1] == 3
    cfg = autozone_from_splat(p)
    assert cfg is not None
    assert len(cfg.floors) == 1  # 2.6m extent -> single storey
    assert len(cfg.zones) == 1
