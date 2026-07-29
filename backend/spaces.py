"""Multiple user-built homes — "Spaces".

Each Space is a self-contained 3D home the user scanned, reconstructed, or
imported. This replaces the single hardcoded house preset.

    data/spaces/<id>/
        meta.json          # id, name, timestamps, source, status, counts
        world_config.json  # floors/zones/cameras/sensors (WorldConfig schema)
        splat.ply          # the Gaussian splat (absent until scanned/imported)
        model/             # optional GLB/GLTF mesh export (Polycam etc.)
        thumbnail.png      # optional preview image
    data/spaces/active.json   # {"active_space_id": "<id>"|null}

On first boot the old preset (``data/world_config.json`` describing the
owner's actual house + ``data/splat/house_splat.ply``) is quarantined into
``data/_deleted_preset/`` so the system starts clean and the first-run wizard
takes over. Quarantine (not destroy) keeps it reversible.

This module depends only on pydantic + stdlib + the world model so it can be
imported without cycles.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from .world import (
    CameraSpec,
    WorldConfig,
    WorldStore,
    camera_id_for_source,
    default_mock_world,
    save_world,
)

log = logging.getLogger("aegis.spaces")

SpaceSource = Literal["import", "video", "live", "demo", "empty"]
SpaceStatus = Literal["empty", "scanning", "ready"]


class SpaceMeta(BaseModel):
    """Lightweight descriptor for one Space (what the manager UI lists)."""

    id: str
    name: str
    created: float
    updated: float
    source: SpaceSource = "empty"
    status: SpaceStatus = "empty"
    has_splat: bool = False
    has_model: bool = False
    floors: int = 0
    zones: int = 0
    cameras: int = 0
    # Splat bounding info so the 3D viewer can auto-frame the model (its scale
    # and centre are arbitrary out of COLMAP/Brush).
    splat_center: Optional[list[float]] = None
    splat_radius: Optional[float] = None
    splat_up: Optional[list[float]] = None


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return s or "home"


def ensure_cameras(cfg: WorldConfig, sources: list[str]) -> bool:
    """Make sure every live camera source has a CameraSpec in this Space.

    A Space defines geometry; the live webcam/RTSP sources come from the env /
    Cameras tab and are shared across Spaces. So when a Space is created or
    activated we backfill a default spec for any source it doesn't know about,
    giving the calibration UI something to place. Returns True if changed."""
    have = {c.source for c in cfg.cameras}
    changed = False
    for src in sources:
        if src in have or src.startswith("mock://"):
            continue
        cfg.cameras.append(
            CameraSpec(
                cam_id=camera_id_for_source(src),
                source=src,
                world_position=[0.0, 1.5, 0.0],
                floor=cfg.floors[0].idx if cfg.floors else 0,
                zone="",
            )
        )
        changed = True
    return changed


class SpacesManager:
    """Owns the on-disk Spaces, the active-space pointer, and the shared
    WorldStore. Thread-safe; pipelines keep their existing WorldStore handle."""

    def __init__(self, settings):
        self.s = settings
        self.root = settings.abs_path("data/spaces")
        self.root.mkdir(parents=True, exist_ok=True)
        self._active_file = self.root / "active.json"
        # Stable paths the StaticFiles mount + model router point at; we swap
        # the symlink target when the active Space changes (no remount needed).
        self._model_link = settings.abs_path("data/active_space_model")
        self._empty_model = settings.abs_path("data/_empty_model")
        self._empty_model.mkdir(parents=True, exist_ok=True)
        self._scratch_world = self.root / "_scratch_world.json"
        self.world_store: Optional[WorldStore] = None
        self._lock = threading.RLock()

    # --- path helpers -------------------------------------------------------
    def space_dir(self, sid: str) -> Path:
        return self.root / sid

    def _meta_path(self, sid: str) -> Path:
        return self.space_dir(sid) / "meta.json"

    def _world_path(self, sid: str) -> Path:
        return self.space_dir(sid) / "world_config.json"

    def splat_path(self, sid: str) -> Path:
        return self.space_dir(sid) / "splat.ply"

    def model_dir(self, sid: str) -> Path:
        return self.space_dir(sid) / "model"

    def thumb_path(self, sid: str) -> Path:
        return self.space_dir(sid) / "thumbnail.png"

    @property
    def model_link(self) -> Path:
        return self._model_link

    # --- active-space pointer ----------------------------------------------
    def active_id(self) -> Optional[str]:
        try:
            sid = json.loads(self._active_file.read_text()).get("active_space_id")
            return sid if sid and self.space_dir(sid).is_dir() else None
        except Exception:  # noqa: BLE001
            return None

    def _set_active_id(self, sid: Optional[str]) -> None:
        _atomic_write(self._active_file, json.dumps({"active_space_id": sid}))

    def needs_setup(self) -> bool:
        """True when there's no usable active Space — the UI should open the
        first-run wizard rather than render an empty house."""
        return self.active_id() is None

    # --- meta ---------------------------------------------------------------
    def _load_world(self, sid: str) -> WorldConfig:
        p = self._world_path(sid)
        if p.exists():
            try:
                return WorldConfig.model_validate_json(p.read_text())
            except Exception as e:  # noqa: BLE001
                log.warning("space %s world_config invalid (%s)", sid, e)
        return WorldConfig()

    def _load_meta(self, sid: str) -> Optional[SpaceMeta]:
        p = self._meta_path(sid)
        if not p.exists():
            return None
        try:
            return SpaceMeta.model_validate_json(p.read_text())
        except Exception:  # noqa: BLE001
            return None

    def _save_meta(self, meta: SpaceMeta) -> None:
        _atomic_write(self._meta_path(meta.id), meta.model_dump_json(indent=2))

    def _refresh_meta(self, sid: str, **patch) -> SpaceMeta:
        """Recompute derived counts from the Space's files + apply patch."""
        meta = self._load_meta(sid) or SpaceMeta(
            id=sid, name=sid, created=time.time(), updated=time.time()
        )
        cfg = self._load_world(sid)
        meta.floors = len(cfg.floors)
        meta.zones = len(cfg.zones)
        meta.cameras = len(cfg.cameras)
        meta.has_splat = self.splat_path(sid).exists()
        meta.has_model = self.model_dir(sid).is_dir() and any(
            self.model_dir(sid).iterdir()
        )
        meta.status = "ready" if (meta.has_splat or meta.zones) else "empty"
        for k, v in patch.items():
            setattr(meta, k, v)
        meta.updated = time.time()
        self._save_meta(meta)
        return meta

    def list_spaces(self) -> list[SpaceMeta]:
        out: list[SpaceMeta] = []
        for d in sorted(self.root.iterdir()):
            if not d.is_dir() or d.name.startswith("_"):
                continue
            m = self._load_meta(d.name)
            if m is not None:
                out.append(m)
        out.sort(key=lambda m: m.created)
        return out

    def job_state(self, sid: str) -> Optional[dict]:
        """Read the persisted reconstruction job state for a Space (or None)."""
        p = self.space_dir(sid) / "job.json"
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text())
        except Exception:  # noqa: BLE001
            return None

    def list_spaces_public(self) -> list[dict]:
        """Spaces metadata enriched with live reconstruction job state + flags,
        for the UI list / WS broadcast."""
        out = []
        for m in self.list_spaces():
            d = m.model_dump()
            d["job"] = self.job_state(m.id)
            d["has_outside"] = self.outside_path(m.id) is not None
            out.append(d)
        return out

    def outside_path(self, sid: str) -> Optional[Path]:
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            p = self.space_dir(sid) / f"outside{ext}"
            if p.exists():
                return p
        return None

    def active_outside_path(self) -> Optional[Path]:
        sid = self.active_id()
        return self.outside_path(sid) if sid else None

    def import_outside(self, sid: str, data: bytes, ext: str) -> SpaceMeta:
        with self._lock:
            if not self.space_dir(sid).is_dir():
                raise KeyError(sid)
            # remove any previous outside image (any extension)
            for e in (".jpg", ".jpeg", ".png", ".webp"):
                (self.space_dir(sid) / f"outside{e}").unlink(missing_ok=True)
            ext = ext if ext.startswith(".") else f".{ext}"
            _atomic_write(self.space_dir(sid) / f"outside{ext}", data, binary=True)
            return self._refresh_meta(sid)

    # --- lifecycle ----------------------------------------------------------
    def create(
        self,
        name: str,
        source: SpaceSource = "empty",
        cfg: Optional[WorldConfig] = None,
    ) -> SpaceMeta:
        with self._lock:
            sid = f"{_slugify(name)}-{uuid.uuid4().hex[:6]}"
            d = self.space_dir(sid)
            d.mkdir(parents=True, exist_ok=True)
            self.model_dir(sid).mkdir(parents=True, exist_ok=True)
            cfg = cfg or WorldConfig()
            ensure_cameras(cfg, self.s.camera_source_list)
            save_world(cfg, self._world_path(sid))
            now = time.time()
            meta = SpaceMeta(
                id=sid, name=name.strip() or sid, created=now, updated=now,
                source=source,
            )
            self._save_meta(meta)
            meta = self._refresh_meta(sid)
            log.info("space created: %s (%s)", sid, source)
            return meta

    def rename(self, sid: str, name: str) -> SpaceMeta:
        with self._lock:
            if not self.space_dir(sid).is_dir():
                raise KeyError(sid)
            return self._refresh_meta(sid, name=name.strip() or sid)

    def activate(self, sid: str) -> WorldConfig:
        with self._lock:
            if not self.space_dir(sid).is_dir():
                raise KeyError(sid)
            cfg = self._load_world(sid)
            if ensure_cameras(cfg, self.s.camera_source_list):
                save_world(cfg, self._world_path(sid))
            if self.world_store is None:
                self.world_store = WorldStore(cfg, self._world_path(sid))
            else:
                self.world_store.repoint(cfg, self._world_path(sid))
            self._set_active_id(sid)
            self._relink_model(sid)
            self._refresh_meta(sid)
            log.info("space activated: %s", sid)
            return cfg

    def delete(self, sid: str) -> Optional[str]:
        """Remove a Space. If it was active, fall back to another Space (or no
        active space => first-run wizard). Returns the new active id (or None)."""
        with self._lock:
            was_active = self.active_id() == sid
            d = self.space_dir(sid)
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
                log.info("space deleted: %s", sid)
            if not was_active:
                return self.active_id()
            remaining = self.list_spaces()
            if remaining:
                self.activate(remaining[0].id)
                return remaining[0].id
            # No spaces left: empty world + needs_setup.
            self._set_active_id(None)
            empty = WorldConfig()
            if self.world_store is not None:
                self.world_store.repoint(empty, self._scratch_world)
            self._relink_model(None)
            return None

    def reset(self, sid: str, clear_splat: bool = True) -> SpaceMeta:
        """Clear a Space's floors/zones (and optionally its splat + mesh) while
        keeping the Space itself and its cameras."""
        with self._lock:
            if not self.space_dir(sid).is_dir():
                raise KeyError(sid)
            if clear_splat:
                self.splat_path(sid).unlink(missing_ok=True)
                md = self.model_dir(sid)
                if md.is_dir():
                    shutil.rmtree(md, ignore_errors=True)
                md.mkdir(parents=True, exist_ok=True)
            cfg = self._load_world(sid)
            cfg.floors = []
            cfg.zones = []
            ensure_cameras(cfg, self.s.camera_source_list)
            save_world(cfg, self._world_path(sid))
            if self.active_id() == sid and self.world_store is not None:
                self.world_store.repoint(cfg, self._world_path(sid))
                self._relink_model(sid)
            return self._refresh_meta(sid)

    def save_world(self, sid: str, cfg: WorldConfig) -> SpaceMeta:
        """Persist edited floors/zones/cameras for a Space (zone editor)."""
        with self._lock:
            if not self.space_dir(sid).is_dir():
                raise KeyError(sid)
            save_world(cfg, self._world_path(sid))
            if self.active_id() == sid and self.world_store is not None:
                self.world_store.repoint(cfg, self._world_path(sid))
            return self._refresh_meta(sid)

    def _compute_splat_bounds(self, sid: str) -> dict:
        """Centre + radius of the splat so the viewer can frame it (COLMAP/Brush
        output is at an arbitrary scale/offset). Best-effort; numpy only."""
        try:
            import numpy as np

            from .recon.autozone import read_ply_xyz

            pts = read_ply_xyz(self.splat_path(sid), max_points=60000)
            if pts is None or len(pts) < 10:
                return {}
            lo = np.percentile(pts, 1, axis=0)
            hi = np.percentile(pts, 99, axis=0)
            center = ((lo + hi) / 2.0)
            radius = float(np.linalg.norm(hi - lo) / 2.0)
            return {
                "splat_center": [float(c) for c in center],
                "splat_radius": max(0.5, radius),
            }
        except Exception:  # noqa: BLE001
            return {}

    def import_splat(self, sid: str, data: bytes, source: SpaceSource = "import") -> SpaceMeta:
        with self._lock:
            if not self.space_dir(sid).is_dir():
                raise KeyError(sid)
            _atomic_write(self.splat_path(sid), data, binary=True)
            bounds = self._compute_splat_bounds(sid)
            # Auto-segment floors/zones from the new splat so the user starts
            # with a draft layout instead of a blank floorplan. Only when the
            # Space has no geometry yet (don't clobber hand-drawn zones).
            cfg = self._load_world(sid)
            if not cfg.floors and not cfg.zones:
                try:
                    from .recon.autozone import autozone_from_splat

                    draft = autozone_from_splat(self.splat_path(sid))
                    if draft is not None:
                        cfg.floors = draft.floors
                        cfg.zones = draft.zones
                        ensure_cameras(cfg, self.s.camera_source_list)
                        save_world(cfg, self._world_path(sid))
                        if self.active_id() == sid and self.world_store is not None:
                            self.world_store.repoint(cfg, self._world_path(sid))
                except Exception as e:  # noqa: BLE001
                    log.debug("autozone skipped: %s", e)
            return self._refresh_meta(sid, source=source, **bounds)

    # --- active resolvers (for serving) ------------------------------------
    def active_splat_path(self) -> Optional[Path]:
        sid = self.active_id()
        if not sid:
            return None
        p = self.splat_path(sid)
        return p if p.exists() else None

    def active_world(self) -> WorldConfig:
        sid = self.active_id()
        return self._load_world(sid) if sid else WorldConfig()

    # --- model symlink ------------------------------------------------------
    def _relink_model(self, sid: Optional[str]) -> None:
        """Point the stable ``data/active_space_model`` symlink at the active
        Space's model dir (or an empty dir). Keeps the /model StaticFiles mount
        and the model router serving the right Space with no remount."""
        target = self.model_dir(sid) if sid else self._empty_model
        target.mkdir(parents=True, exist_ok=True)
        link = self._model_link
        try:
            if link.is_symlink():
                link.unlink()
            elif link.is_dir() and not link.is_symlink():
                shutil.rmtree(link, ignore_errors=True)
            elif link.exists():
                link.unlink()
            link.symlink_to(target, target_is_directory=True)
        except OSError as e:
            log.warning("model relink failed (%s) — copying instead", e)
            try:
                if link.exists():
                    shutil.rmtree(link, ignore_errors=True)
                shutil.copytree(target, link)
            except Exception:  # noqa: BLE001
                link.mkdir(parents=True, exist_ok=True)

    # --- boot ---------------------------------------------------------------
    def bootstrap(self) -> WorldStore:
        """One-time preset cleanup + load the active Space (or empty world)."""
        self._quarantine_old_preset()
        sid = self.active_id()
        if sid:
            cfg = self._load_world(sid)
            if ensure_cameras(cfg, self.s.camera_source_list):
                save_world(cfg, self._world_path(sid))
            self.world_store = WorldStore(cfg, self._world_path(sid))
            self._relink_model(sid)
            self._refresh_meta(sid)
        else:
            # No active Space. In mock mode seed a generic demo so the synthetic
            # cameras have something to show; in live mode start empty and let
            # the first-run wizard drive setup.
            self.world_store = WorldStore(WorldConfig(), self._scratch_world)
            self._relink_model(None)
            if self.s.aegis_mode == "mock" and not self.list_spaces():
                demo = self.create("Demo Space", source="demo", cfg=default_mock_world())
                self.activate(demo.id)
        log.info(
            "spaces ready: %d space(s), active=%s, needs_setup=%s",
            len(self.list_spaces()), self.active_id(), self.needs_setup(),
        )
        return self.world_store

    def _quarantine_old_preset(self) -> None:
        marker = self.root / ".preset_removed"
        if marker.exists():
            return
        quarantine = self.s.abs_path("data/_deleted_preset")
        moved: list[str] = []
        for rel in ("data/world_config.json", "data/splat/house_splat.ply"):
            p = self.s.abs_path(rel)
            if p.exists():
                quarantine.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.move(str(p), str(quarantine / p.name))
                    moved.append(p.name)
                except Exception as e:  # noqa: BLE001
                    log.warning("could not quarantine %s: %s", p, e)
        marker.write_text(json.dumps({"removed": moved, "ts": time.time()}))
        if moved:
            log.info(
                "old house preset quarantined to %s (%s) — start fresh via the "
                "Spaces wizard", quarantine, ", ".join(moved),
            )


def _atomic_write(path: Path, data, binary: bool = False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "wb" if binary else "w"
    import tempfile

    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, mode) as f:
            f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
