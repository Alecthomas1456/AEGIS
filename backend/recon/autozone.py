"""Auto floor/zone detection from a Gaussian-splat point cloud.

Given a freshly scanned/imported ``splat.ply`` we read the point positions and
derive a *draft* layout — floor height bands + a footprint zone per floor — so
the user starts the zone editor with something sensible instead of a blank
plan. It is deliberately conservative: a good starting point the user refines,
not ground truth.

Assumes Y-up (the convention the rest of AEGIS's world model uses). If a scan
comes in Z-up the bands will look wrong and the user re-draws — cheap to fix in
the editor, and we expose the detected axis extents so the UI can hint.

numpy-only; no torch / GPU.
"""
from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Optional

import numpy as np

from ..world import Floor, WorldConfig, Zone

log = logging.getLogger("aegis.recon.autozone")

# PLY scalar type -> numpy dtype.
_PLY_TYPES = {
    "char": "i1", "int8": "i1", "uchar": "u1", "uint8": "u1",
    "short": "i2", "int16": "i2", "ushort": "u2", "uint16": "u2",
    "int": "i4", "int32": "i4", "uint": "u4", "uint32": "u4",
    "float": "f4", "float32": "f4", "double": "f8", "float64": "f8",
}

_CEILING_M = 2.8         # assumed storey height for floor bands
_MIN_STOREY_EXTENT = 3.6  # below this vertical extent -> single floor


def read_ply_xyz(path: Path, max_points: int = 200_000) -> Optional[np.ndarray]:
    """Read vertex XYZ from an ascii or little-endian binary PLY. Returns an
    (N,3) float32 array (subsampled to ``max_points``) or None on failure."""
    path = Path(path)
    try:
        with open(path, "rb") as f:
            if f.readline().strip() != b"ply":
                return None
            fmt = None
            elements: list[tuple[str, int]] = []
            props: dict[str, list[tuple[str, str]]] = {}
            cur: Optional[str] = None
            while True:
                line = f.readline()
                if not line:
                    return None
                tok = line.split()
                if not tok:
                    continue
                key = tok[0]
                if key == b"format":
                    fmt = tok[1].decode()
                elif key == b"element":
                    cur = tok[1].decode()
                    elements.append((cur, int(tok[2])))
                    props[cur] = []
                elif key == b"property" and cur is not None:
                    if tok[1] == b"list":
                        props[cur].append(("__list__", tok[-1].decode()))
                    else:
                        props[cur].append((tok[-1].decode(), tok[1].decode()))
                elif key == b"end_header":
                    break

            vcount = next((n for name, n in elements if name == "vertex"), 0)
            vprops = props.get("vertex", [])
            if vcount == 0 or any(p[0] == "__list__" for p in vprops):
                return None
            names = [p[0] for p in vprops]
            if not {"x", "y", "z"} <= set(names):
                return None

            if fmt == "ascii":
                xyz = np.empty((vcount, 3), dtype=np.float32)
                ix, iy, iz = names.index("x"), names.index("y"), names.index("z")
                for i in range(vcount):
                    parts = f.readline().split()
                    if len(parts) <= max(ix, iy, iz):
                        xyz = xyz[:i]
                        break
                    xyz[i] = (float(parts[ix]), float(parts[iy]), float(parts[iz]))
            elif fmt == "binary_little_endian":
                dt = np.dtype([(n, _PLY_TYPES[t]) for n, t in vprops])
                raw = np.frombuffer(f.read(vcount * dt.itemsize), dtype=dt)
                xyz = np.stack(
                    [raw["x"], raw["y"], raw["z"]], axis=-1
                ).astype(np.float32)
            else:
                return None  # big-endian splats are vanishingly rare
    except (OSError, ValueError, KeyError, struct.error) as e:
        log.debug("ply read failed: %s", e)
        return None

    xyz = xyz[np.isfinite(xyz).all(axis=1)]
    if xyz.shape[0] == 0:
        return None
    if xyz.shape[0] > max_points:
        idx = np.random.default_rng(0).choice(xyz.shape[0], max_points, replace=False)
        xyz = xyz[idx]
    return xyz


def _footprint_polygon(xz: np.ndarray) -> list[list[float]]:
    """A rectangle covering the 2..98 percentile XZ extent (robust to outlier
    splats floating outside the building)."""
    x = xz[:, 0]
    z = xz[:, 1]
    x0, x1 = np.percentile(x, 2), np.percentile(x, 98)
    z0, z1 = np.percentile(z, 2), np.percentile(z, 98)
    # pad 5%
    px, pz = (x1 - x0) * 0.05 + 0.1, (z1 - z0) * 0.05 + 0.1
    x0, x1, z0, z1 = x0 - px, x1 + px, z0 - pz, z1 + pz
    return [[float(x0), float(z0)], [float(x1), float(z0)],
            [float(x1), float(z1)], [float(x0), float(z1)]]


def autozone_from_splat(path: Path, max_points: int = 200_000) -> Optional[WorldConfig]:
    """Derive a draft WorldConfig (floors + one footprint zone per floor) from a
    splat .ply. Returns None if the file can't be read."""
    pts = read_ply_xyz(path, max_points=max_points)
    if pts is None or pts.shape[0] < 50:
        return None

    y = pts[:, 1]
    ylo, yhi = float(np.percentile(y, 1)), float(np.percentile(y, 99))
    extent = max(yhi - ylo, 0.1)
    n_floors = 1 if extent < _MIN_STOREY_EXTENT else max(1, round(extent / _CEILING_M))
    n_floors = min(n_floors, 5)  # sanity cap

    band = extent / n_floors
    floors: list[Floor] = []
    zones: list[Zone] = []
    for i in range(n_floors):
        lo = ylo + i * band
        hi = ylo + (i + 1) * band + (0.2 if i == n_floors - 1 else 0.0)
        floors.append(Floor(idx=i, name=_floor_name(i, n_floors), y_min=lo, y_max=hi))
        mask = (y >= lo) & (y < hi)
        if mask.sum() < 20:
            continue
        zones.append(
            Zone(
                id=f"floor{i}_area",
                floor=i,
                name=f"{_floor_name(i, n_floors)} Area",
                polygon=_footprint_polygon(pts[mask][:, [0, 2]]),
            )
        )
    log.info(
        "autozone: %d pts, Y∈[%.2f,%.2f] -> %d floor(s)",
        pts.shape[0], ylo, yhi, n_floors,
    )
    return WorldConfig(floors=floors, zones=zones)


def _floor_name(i: int, n: int) -> str:
    if n == 1:
        return "Ground"
    names = ["Ground", "Floor 2", "Floor 3", "Floor 4", "Floor 5"]
    return names[i] if i < len(names) else f"Floor {i + 1}"
