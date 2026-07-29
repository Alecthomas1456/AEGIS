"""A generic head mesh, generated in code, plus a minimal glTF/GLB writer.

Why this exists
---------------
Fitting a person's measured facial landmarks needs *something* to fit. The
usual answer is a 3D morphable model (Basel / FLAME), but every one of those
requires registration and carries a licence that makes shipping a public repo
a problem. So AEGIS generates its own template instead: an ellipsoid-derived
head, shaped by a handful of explicit anthropometric parameters and local
feature bumps. Nothing is downloaded, nothing is licensed, and every number
that decides the shape is visible in :data:`DEFAULT_PARAMS` below.

What it is, precisely
---------------------
It is a **generic** head. It is the *same* head for everybody until it is
fitted. On its own it says nothing whatsoever about any individual — that is
the whole point of keeping it separate from :mod:`backend.intel.face3d`, which
does the fitting and owns the provenance accounting.

Geometry
--------
A regular latitude/longitude grid, which buys three things:

* UVs are exact and analytic (``u`` from longitude, ``v`` from latitude), so
  texture baking is a bilinear lookup rather than a rasteriser.
* The vertex array reshapes to ``(n_lat+1, n_lon+1, 3)``, so grid-space
  operations are plain numpy.
* Triangulation is trivial and watertight apart from the two poles.

Units are **eye-to-mouth distances**, origin at the eye midpoint, +X to the
image right, +Y up, +Z forward — identical to the frame
:func:`backend.intel.face3d.triangulate_landmarks` returns, so a fit is a
small correction rather than a coordinate-system fight.
"""
from __future__ import annotations

import json
import logging
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

log = logging.getLogger("aegis.intel.head_template")

#: Bump when the generated geometry changes, so cached models rebuild.
TEMPLATE_VERSION = "1"

#: The five landmarks InsightFace gives us, in its order.
ANCHOR_NAMES: tuple[str, ...] = (
    "left_eye", "right_eye", "nose", "mouth_left", "mouth_right",
)

#: Where each anchor is *intended* to sit, in eye-to-mouth units. These pick
#: the grid cell (see :func:`_anchor_indices`); the anchor's reported position
#: is whatever the shaped surface actually has there, which is what gets used.
#:
#: Derived from ordinary adult proportions: interpupillary distance ~63 mm
#: against an eye-to-mouth distance of ~69 mm gives 0.913, hence ±0.457.
ANCHOR_TARGETS: dict[str, tuple[float, float, float]] = {
    "left_eye": (-0.457, 0.00, 0.36),
    "right_eye": (0.457, 0.00, 0.36),
    "nose": (0.000, -0.55, 0.62),
    "mouth_left": (-0.300, -1.00, 0.28),
    "mouth_right": (0.300, -1.00, 0.28),
}

#: Every region label a vertex can carry. Ordered coarse-to-fine for reading.
REGIONS: tuple[str, ...] = (
    "eye_left", "eye_right", "nose", "mouth", "brow", "cheek_left",
    "cheek_right", "jaw", "forehead", "temple_left", "temple_right",
    "cranium", "back", "neck",
)

#: Plain-English names, for the UI legend and for spoken answers.
REGION_LABELS: dict[str, str] = {
    "eye_left": "left eye area",
    "eye_right": "right eye area",
    "nose": "nose",
    "mouth": "mouth",
    "brow": "brow",
    "cheek_left": "left cheek",
    "cheek_right": "right cheek",
    "jaw": "jaw and chin",
    "forehead": "forehead",
    "temple_left": "left temple and ear",
    "temple_right": "right temple and ear",
    "cranium": "skull top",
    "back": "back of head",
    "neck": "neck",
}

#: Regions a triangulated landmark can genuinely constrain. Everything else
#: is generic no matter how many angles we hold.
LANDMARK_REGIONS: tuple[str, ...] = ("eye_left", "eye_right", "nose", "mouth")

#: Regions the landmark fit reaches into but does not pin down.
ADJACENT_REGIONS: tuple[str, ...] = ("brow", "cheek_left", "cheek_right", "jaw")

DEFAULT_PARAMS: dict[str, float] = {
    # Base ellipsoid, in eye-to-mouth units. Head width ~150 mm, depth
    # ~195 mm, height ~230 mm against a 69 mm eye-to-mouth distance.
    "rx": 1.08,
    "ry": 1.68,
    "rz": 1.36,
    "cy": -0.05,
    "cz": -0.84,
    # Jaw narrowing below the eye line.
    "jaw_taper": 0.40,
    "jaw_taper_power": 1.6,
    "jaw_depth_taper": 0.34,
    # Facial plane. A bare ellipsoid puts the mouth ~0.25 behind the eyes,
    # which reads as a snout; a real face is close to flat from brow to lip
    # and only recedes at the chin. These pull the front of the head toward
    # z = z0 + zy*y + zyy*y^2 (a gentle, slightly concave plane).
    "face_flatten": 0.85,
    "face_z0": 0.50,
    "face_zy": 0.05,
    "face_zyy": -0.06,
    "face_band_top": 1.00,
    "face_band_bottom": -1.75,
    # Neck stump below this latitude (radians).
    "neck_lat": -0.96,
    "neck_radius": 0.55,
    "neck_z": -0.55,
}

#: (centre, sigma, displacement) triples applied to the base ellipsoid. Each
#: is an isotropic Gaussian in 3D distance from ``centre``, displacing along
#: ``displacement``. Mirrored entries are generated automatically.
_FEATURES: tuple[tuple[tuple[float, float, float], float,
                       tuple[float, float, float]], ...] = (
    # nose bridge, then the tip
    ((0.00, -0.08, 0.46), 0.24, (0.0, 0.0, 0.095)),
    ((0.00, -0.55, 0.50), 0.19, (0.0, 0.0, 0.270)),
    # brow ridge
    ((0.00, 0.20, 0.44), 0.34, (0.0, 0.0, 0.050)),
    # eye sockets (mirrored)
    ((-0.46, 0.02, 0.40), 0.17, (0.0, 0.0, -0.070)),
    # mouth dip
    ((0.00, -0.95, 0.30), 0.24, (0.0, 0.0, -0.035)),
    # chin
    ((0.00, -1.40, 0.18), 0.28, (0.0, 0.02, 0.105)),
    # cheek fullness (mirrored)
    ((-0.74, -0.42, 0.22), 0.30, (-0.05, 0.0, 0.030)),
    # occiput flattening
    ((0.00, 0.30, -2.20), 0.60, (0.0, 0.0, -0.055)),
    # temples (mirrored)
    ((-1.04, 0.36, -0.30), 0.34, (0.05, 0.0, 0.0)),
    # ears (mirrored)
    ((-1.02, -0.26, -0.86), 0.20, (-0.10, 0.0, 0.0)),
)

#: Which of the above are mirrored across the midline.
_MIRRORED = (3, 6, 8, 9)


@dataclass(frozen=True)
class HeadTemplate:
    """A generated generic head. Immutable; build once, fit copies."""

    vertices: np.ndarray            # (V, 3) float64
    faces: np.ndarray               # (F, 3) int32
    uv: np.ndarray                  # (V, 2) float32
    normals: np.ndarray             # (V, 3) float64
    regions: tuple[str, ...]        # length V
    anchors: dict[str, int]         # anchor name -> vertex index
    n_lat: int
    n_lon: int
    params: dict[str, float] = field(default_factory=dict)
    version: str = TEMPLATE_VERSION

    @property
    def vertex_count(self) -> int:
        return int(self.vertices.shape[0])

    @property
    def triangle_count(self) -> int:
        return int(self.faces.shape[0])

    def anchor_points(self) -> np.ndarray:
        """(5, 3) anchor positions in :data:`ANCHOR_NAMES` order."""
        return np.array(
            [self.vertices[self.anchors[n]] for n in ANCHOR_NAMES], dtype=np.float64
        )

    def grid(self, values: np.ndarray) -> np.ndarray:
        """Reshape a per-vertex array to ``(n_lat+1, n_lon+1, ...)``."""
        return np.asarray(values).reshape(self.n_lat + 1, self.n_lon + 1, -1)

    def region_index(self) -> np.ndarray:
        """(V,) int array of indices into :data:`REGIONS`."""
        lookup = {name: i for i, name in enumerate(REGIONS)}
        return np.array([lookup[r] for r in self.regions], dtype=np.int32)

    def describe(self) -> dict:
        """Measured dimensions of the *generic* head, for sanity checks."""
        v = self.vertices
        return {
            "version": self.version,
            "vertices": self.vertex_count,
            "triangles": self.triangle_count,
            "grid": [self.n_lat, self.n_lon],
            "units": "eye-to-mouth distances (eye midpoint at origin, +Y up, +Z forward)",
            "width": round(float(np.ptp(v[:, 0])), 3),
            "height": round(float(np.ptp(v[:, 1])), 3),
            "depth": round(float(np.ptp(v[:, 2])), 3),
            "anchors": {
                n: [round(float(c), 3) for c in self.vertices[i]]
                for n, i in self.anchors.items()
            },
        }


# ===========================================================================
# generation
# ===========================================================================


def _features(params: dict[str, float]) -> list[tuple[np.ndarray, float, np.ndarray]]:
    out: list[tuple[np.ndarray, float, np.ndarray]] = []
    for i, (centre, sigma, disp) in enumerate(_FEATURES):
        out.append((np.array(centre, float), float(sigma), np.array(disp, float)))
        if i in _MIRRORED:
            c = np.array(centre, float) * np.array([-1.0, 1.0, 1.0])
            d = np.array(disp, float) * np.array([-1.0, 1.0, 1.0])
            out.append((c, float(sigma), d))
    return out


def build_head_template(
    n_lat: int = 40, n_lon: int = 60, **overrides: float
) -> HeadTemplate:
    """Generate the generic head.

    ``n_lat``/``n_lon`` set the grid resolution; the defaults give 2501
    vertices and 4800 triangles, which is enough to read as a head at the
    sizes the UI shows it and cheap enough to rebuild on every capture.
    """
    if n_lat < 6 or n_lon < 8:
        raise ValueError(f"grid too coarse: n_lat={n_lat}, n_lon={n_lon}")
    p = dict(DEFAULT_PARAMS)
    unknown = set(overrides) - set(p)
    if unknown:
        raise ValueError(f"unknown head parameters: {sorted(unknown)}")
    p.update(overrides)

    # -- base ellipsoid on a lat/lon grid -------------------------------
    lat = np.linspace(-np.pi / 2, np.pi / 2, n_lat + 1)      # -90 .. +90
    lon = np.linspace(-np.pi, np.pi, n_lon + 1)              # seam duplicated
    LAT, LON = np.meshgrid(lat, lon, indexing="ij")

    cos_lat, sin_lat = np.cos(LAT), np.sin(LAT)
    x = p["rx"] * cos_lat * np.sin(LON)
    y = p["cy"] + p["ry"] * sin_lat
    z = p["cz"] + p["rz"] * cos_lat * np.cos(LON)

    # -- jaw taper: narrow and shallow below the eye line ---------------
    t = np.clip(-y / 1.75, 0.0, 1.0) ** p["jaw_taper_power"]
    x *= 1.0 - p["jaw_taper"] * t
    back = z < p["cz"]
    z = np.where(back, p["cz"] + (z - p["cz"]) * (1.0 - p["jaw_depth_taper"] * t), z)

    # -- flatten the facial plane ---------------------------------------
    front_w = np.clip(np.cos(LON), 0.0, 1.0) ** 1.6
    band = (
        np.clip((p["face_band_top"] - y) / 0.5, 0.0, 1.0)
        * np.clip((y - p["face_band_bottom"]) / 0.5, 0.0, 1.0)
    )
    z_plane = p["face_z0"] + p["face_zy"] * y + p["face_zyy"] * y * y
    z = z + p["face_flatten"] * front_w * band * (z_plane - z)

    # -- neck stump: blend the bottom cap into a cylinder ---------------
    w_neck = np.clip((p["neck_lat"] - LAT) / 0.5, 0.0, 1.0)
    nx = p["neck_radius"] * np.sin(LON)
    nz = p["neck_z"] + p["neck_radius"] * np.cos(LON)
    x = x * (1.0 - w_neck) + nx * w_neck
    z = z * (1.0 - w_neck) + nz * w_neck

    base = np.stack([x, y, z], axis=-1).reshape(-1, 3)

    # -- local features --------------------------------------------------
    verts = base.copy()
    for centre, sigma, disp in _features(p):
        d2 = np.sum((base - centre) ** 2, axis=1)
        w = np.exp(-0.5 * d2 / (sigma * sigma))
        verts += w[:, None] * disp

    # Re-weld the longitude seam: the two duplicated columns must stay
    # bit-identical in position or the mesh cracks visibly.
    g = verts.reshape(n_lat + 1, n_lon + 1, 3)
    g[:, -1, :] = g[:, 0, :]
    # Collapse the poles onto their mean so the caps are single points.
    g[0, :, :] = g[0, :, :].mean(axis=0)
    g[-1, :, :] = g[-1, :, :].mean(axis=0)
    verts = g.reshape(-1, 3)

    # -- anchors, then normalise into the declared frame -----------------
    # Anchors are grid cells chosen analytically (see :func:`_anchor_indices`),
    # not nearest-vertex snaps: a nearest-vertex search to a point floating in
    # front of the face happily lands on the lip or the nostril when a
    # parameter moves, and then every downstream measurement shifts with it.
    anchors = _anchor_indices(n_lat, n_lon, p)
    # The generator works in approximate units; the module promises exact
    # ones (eye midpoint at the origin, eye-to-mouth = 1). Snap to that here
    # so "eye-to-mouth distances" is a fact rather than an intention.
    verts = _normalise(verts, anchors)

    # -- UVs -------------------------------------------------------------
    u = (LON + np.pi) / (2.0 * np.pi)
    v = 1.0 - (LAT + np.pi / 2.0) / np.pi
    uv = np.stack([u, v], axis=-1).reshape(-1, 2).astype(np.float32)

    faces = _grid_faces(n_lat, n_lon)
    normals = vertex_normals(verts, faces)
    regions = _assign_regions(verts, anchors)

    return HeadTemplate(
        vertices=verts, faces=faces, uv=uv, normals=normals,
        regions=regions, anchors=anchors, n_lat=n_lat, n_lon=n_lon, params=p,
    )


def _anchor_indices(n_lat: int, n_lon: int, p: dict[str, float]) -> dict[str, int]:
    """Grid index of each anchor, inverted analytically from the base ellipsoid.

    For a target ``(x, y)`` on the front of the head the latitude follows from
    ``y`` and the longitude from ``x`` once the jaw taper at that height is
    accounted for. The anchor is then a fixed grid cell, so it stays on the
    same part of the face when the shape parameters move.
    """
    out: dict[str, int] = {}
    stride = n_lon + 1
    for name in ANCHOR_NAMES:
        xt, yt, _zt = ANCHOR_TARGETS[name]
        lat = float(np.arcsin(np.clip((yt - p["cy"]) / p["ry"], -1.0, 1.0)))
        taper = 1.0 - p["jaw_taper"] * float(
            np.clip(-yt / 1.75, 0.0, 1.0) ** p["jaw_taper_power"]
        )
        radius = max(1e-6, p["rx"] * float(np.cos(lat)) * taper)
        lon = float(np.arcsin(np.clip(xt / radius, -1.0, 1.0)))
        i = int(round((lat + np.pi / 2.0) / np.pi * n_lat))
        j = int(round((lon + np.pi) / (2.0 * np.pi) * n_lon))
        i = int(np.clip(i, 1, n_lat - 1))       # never a pole
        j = int(np.clip(j, 0, n_lon - 1))       # never the duplicated seam
        idx = i * stride + j
        if idx in out.values():  # pragma: no cover - only on absurd grids
            raise ValueError(
                f"grid {n_lat}x{n_lon} is too coarse to separate the anchors"
            )
        out[name] = idx
    return out


def _normalise(verts: np.ndarray, anchors: dict[str, int]) -> np.ndarray:
    """Translate/scale so the eye midpoint is the origin and the vertical
    eye-to-mouth distance is exactly 1."""
    a = {n: verts[i] for n, i in anchors.items()}
    eye_mid = (a["left_eye"] + a["right_eye"]) / 2.0
    mouth_mid = (a["mouth_left"] + a["mouth_right"]) / 2.0
    span = abs(float(mouth_mid[1] - eye_mid[1]))
    if span < 1e-6:  # pragma: no cover - impossible for the shipped params
        raise ValueError("degenerate template: eyes and mouth are coplanar")
    return (verts - eye_mid) / span


def _grid_faces(n_lat: int, n_lon: int) -> np.ndarray:
    """Two triangles per grid cell, wound counter-clockwise seen from outside."""
    i, j = np.meshgrid(np.arange(n_lat), np.arange(n_lon), indexing="ij")
    stride = n_lon + 1
    a = (i * stride + j).ravel()
    b = (i * stride + j + 1).ravel()
    c = ((i + 1) * stride + j).ravel()
    d = ((i + 1) * stride + j + 1).ravel()
    tri = np.concatenate(
        [np.stack([a, c, b], axis=1), np.stack([b, c, d], axis=1)], axis=0
    )
    return tri.astype(np.int32)


def vertex_normals(verts: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Area-weighted vertex normals, unit length (zero-area faces ignored)."""
    v = np.asarray(verts, dtype=np.float64)
    f = np.asarray(faces, dtype=np.int64)
    fn = np.cross(v[f[:, 1]] - v[f[:, 0]], v[f[:, 2]] - v[f[:, 0]])
    out = np.zeros_like(v)
    for k in range(3):
        np.add.at(out, f[:, k], fn)
    n = np.linalg.norm(out, axis=1, keepdims=True)
    return np.divide(out, np.where(n < 1e-12, 1.0, n))


def _assign_regions(verts: np.ndarray, anchors: dict[str, int]) -> tuple[str, ...]:
    """Label every vertex. Priority order: facial features, then face
    quadrants, then the generic skull. Purely geometric, no data involved."""
    x, y, z = verts[:, 0], verts[:, 1], verts[:, 2]
    a = {n: verts[i] for n, i in anchors.items()}
    mouth_mid = (a["mouth_left"] + a["mouth_right"]) / 2.0

    def near(point: np.ndarray, radius: float) -> np.ndarray:
        return np.sum((verts - point) ** 2, axis=1) < radius * radius

    # Facing: how far round the head we are. The skull centre sits behind the
    # eye midpoint, so measure the azimuth about that centre rather than the
    # origin — otherwise the whole face reads as "front" including the chin.
    skull_z = float(np.median(z))
    front_abs = np.abs(np.arctan2(x, z - skull_z))   # 0 at the front, pi at the back

    out = np.full(verts.shape[0], "cranium", dtype=object)
    out[front_abs > np.deg2rad(115)] = "back"
    side = (front_abs >= np.deg2rad(68)) & (front_abs <= np.deg2rad(115))
    out[side & (x < 0)] = "temple_left"
    out[side & (x >= 0)] = "temple_right"

    face = front_abs < np.deg2rad(68)
    out[face & (y > 0.60)] = "forehead"
    out[face & (y > 0.10) & (y <= 0.60)] = "brow"
    out[face & (y <= 0.10) & (y > -0.60) & (x < 0)] = "cheek_left"
    out[face & (y <= 0.10) & (y > -0.60) & (x >= 0)] = "cheek_right"
    out[face & (y <= -0.60)] = "jaw"

    # The skull cap wins over the side/back split — above the brow line the
    # head is one continuous cranium, not "left temple" wrapping over the top.
    out[y > 1.05] = "cranium"
    # Neck last of the coarse pass — it wraps all the way round.
    out[y < -1.60] = "neck"

    # Fine features win.
    out[near(mouth_mid, 0.34) & (y < -0.55)] = "mouth"
    out[near(a["nose"], 0.30)] = "nose"
    out[near(a["left_eye"], 0.24)] = "eye_left"
    out[near(a["right_eye"], 0.24)] = "eye_right"

    return tuple(str(r) for r in out)


_TEMPLATE_CACHE: dict[tuple[int, int], HeadTemplate] = {}


def get_head_template(n_lat: int = 40, n_lon: int = 60) -> HeadTemplate:
    """Cached :func:`build_head_template` — generation is ~10 ms but this is
    called on every build and every request that reports geometry."""
    key = (int(n_lat), int(n_lon))
    tmpl = _TEMPLATE_CACHE.get(key)
    if tmpl is None:
        tmpl = build_head_template(n_lat, n_lon)
        _TEMPLATE_CACHE[key] = tmpl
    return tmpl


# ===========================================================================
# glTF / GLB export
# ===========================================================================
#
# A binary glTF file is a 12-byte header followed by chunks. We emit exactly
# two: the JSON scene description and one binary blob holding every accessor
# and the embedded PNG. That is the entire format we need — writing it
# ourselves (about 150 lines) avoids taking on a mesh library as a runtime
# dependency for one export path.

_GLB_MAGIC = 0x46546C67       # 'glTF'
_CHUNK_JSON = 0x4E4F534A      # 'JSON'
_CHUNK_BIN = 0x004E4942       # 'BIN\0'

_COMPONENT = {
    np.dtype(np.float32): 5126,
    np.dtype(np.uint32): 5125,
    np.dtype(np.uint16): 5123,
    np.dtype(np.uint8): 5121,
}
_TYPE = {1: "SCALAR", 2: "VEC2", 3: "VEC3", 4: "VEC4"}


class _BufferBuilder:
    def __init__(self) -> None:
        self.blob = bytearray()
        self.views: list[dict] = []
        self.accessors: list[dict] = []

    def _pad(self) -> None:
        while len(self.blob) % 4:
            self.blob.append(0)

    def add_view(self, data: bytes, target: int | None = None) -> int:
        self._pad()
        offset = len(self.blob)
        self.blob.extend(data)
        view: dict[str, Any] = {"buffer": 0, "byteOffset": offset,
                                "byteLength": len(data)}
        if target is not None:
            view["target"] = target
        self.views.append(view)
        return len(self.views) - 1

    def add_accessor(
        self, array: np.ndarray, *, target: int, normalized: bool = False
    ) -> int:
        arr = np.ascontiguousarray(array)
        if arr.ndim == 1:
            arr = arr.reshape(-1, 1)
        comp = _COMPONENT.get(arr.dtype)
        if comp is None:
            raise TypeError(f"unsupported accessor dtype {arr.dtype}")
        n_comp = int(arr.shape[1])
        if n_comp not in _TYPE:
            raise ValueError(f"unsupported component count {n_comp}")
        view = self.add_view(arr.tobytes(), target=target)
        acc: dict[str, Any] = {
            "bufferView": view,
            "componentType": comp,
            "count": int(arr.shape[0]),
            "type": _TYPE[n_comp],
        }
        if normalized:
            acc["normalized"] = True
        if comp == 5126:
            acc["min"] = [float(v) for v in arr.min(axis=0)]
            acc["max"] = [float(v) for v in arr.max(axis=0)]
        self.accessors.append(acc)
        return len(self.accessors) - 1


def glb_bytes(
    *,
    vertices: np.ndarray,
    faces: np.ndarray,
    uv: np.ndarray | None = None,
    normals: np.ndarray | None = None,
    provenance: np.ndarray | None = None,
    texture_png: bytes | None = None,
    name: str = "head",
    extras: dict | None = None,
) -> bytes:
    """Serialise one mesh as a self-contained binary glTF 2.0 file.

    ``provenance`` is written as the custom vertex attribute ``_PROVENANCE``
    (glTF requires application semantics to be underscore-prefixed). three.js
    exposes it as ``geometry.attributes._provenance``, which is what the
    viewer's measured / inferred / template tint reads.
    """
    v = np.ascontiguousarray(vertices, dtype=np.float32)
    if v.ndim != 2 or v.shape[1] != 3:
        raise ValueError(f"vertices must be (V,3), got {v.shape}")
    f = np.ascontiguousarray(faces, dtype=np.uint32).reshape(-1, 3)
    if f.size and int(f.max()) >= v.shape[0]:
        raise ValueError("face index out of range")

    buf = _BufferBuilder()
    ARRAY_BUFFER, ELEMENT_ARRAY_BUFFER = 34962, 34963
    attributes: dict[str, int] = {
        "POSITION": buf.add_accessor(v, target=ARRAY_BUFFER)
    }
    if normals is not None:
        n = np.ascontiguousarray(normals, dtype=np.float32).reshape(-1, 3)
        attributes["NORMAL"] = buf.add_accessor(n, target=ARRAY_BUFFER)
    if uv is not None:
        t = np.ascontiguousarray(uv, dtype=np.float32).reshape(-1, 2)
        attributes["TEXCOORD_0"] = buf.add_accessor(t, target=ARRAY_BUFFER)
    if provenance is not None:
        pr = np.ascontiguousarray(provenance, dtype=np.float32).reshape(-1)
        attributes["_PROVENANCE"] = buf.add_accessor(pr, target=ARRAY_BUFFER)
    idx = buf.add_accessor(f.reshape(-1), target=ELEMENT_ARRAY_BUFFER)

    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "AEGIS head_template"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": name}],
        "meshes": [{
            "name": name,
            "primitives": [{"attributes": attributes, "indices": idx,
                            "material": 0, "mode": 4}],
        }],
        "materials": [{
            "name": "face",
            "doubleSided": False,
            "pbrMetallicRoughness": {
                "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
                "metallicFactor": 0.0,
                "roughnessFactor": 0.85,
            },
        }],
    }
    if extras:
        gltf["asset"]["extras"] = extras
    if texture_png:
        img_view = buf.add_view(texture_png)
        gltf["images"] = [{"bufferView": img_view, "mimeType": "image/png"}]
        gltf["samplers"] = [{"magFilter": 9729, "minFilter": 9987,
                             "wrapS": 10497, "wrapT": 33071}]
        gltf["textures"] = [{"sampler": 0, "source": 0}]
        gltf["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}

    buf._pad()
    gltf["buffers"] = [{"byteLength": len(buf.blob)}]
    gltf["bufferViews"] = buf.views
    gltf["accessors"] = buf.accessors

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    json_bytes += b" " * ((4 - len(json_bytes) % 4) % 4)
    bin_bytes = bytes(buf.blob)

    total = 12 + 8 + len(json_bytes) + 8 + len(bin_bytes)
    out = bytearray()
    out += struct.pack("<III", _GLB_MAGIC, 2, total)
    out += struct.pack("<II", len(json_bytes), _CHUNK_JSON) + json_bytes
    out += struct.pack("<II", len(bin_bytes), _CHUNK_BIN) + bin_bytes
    return bytes(out)


def write_glb(path: Path | str, **kwargs: Any) -> int:
    """Write a GLB and return its size in bytes."""
    data = glb_bytes(**kwargs)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(p)
    return len(data)


def read_glb(path: Path | str) -> dict:
    """Parse a GLB back into ``{json, bin, vertex_count, triangle_count}``.

    Exists so the writer can be checked against itself in tests and by the
    verification script — an exporter nobody reads back is an exporter that
    silently emits garbage.
    """
    raw = Path(path).read_bytes() if not isinstance(path, (bytes, bytearray)) else bytes(path)
    if len(raw) < 20:
        raise ValueError("not a GLB: file is too short")
    magic, version, length = struct.unpack_from("<III", raw, 0)
    if magic != _GLB_MAGIC:
        raise ValueError(f"not a GLB: bad magic {magic:#x}")
    if version != 2:
        raise ValueError(f"unsupported glTF version {version}")
    if length != len(raw):
        raise ValueError(f"GLB header says {length} bytes, file has {len(raw)}")
    offset = 12
    doc: dict | None = None
    blob = b""
    while offset < len(raw):
        clen, ctype = struct.unpack_from("<II", raw, offset)
        chunk = raw[offset + 8: offset + 8 + clen]
        if ctype == _CHUNK_JSON:
            doc = json.loads(chunk.decode("utf-8"))
        elif ctype == _CHUNK_BIN:
            blob = chunk
        offset += 8 + clen + ((4 - clen % 4) % 4)
    if doc is None:
        raise ValueError("GLB has no JSON chunk")
    prim = doc["meshes"][0]["primitives"][0]
    pos = doc["accessors"][prim["attributes"]["POSITION"]]
    tri = doc["accessors"][prim["indices"]]
    return {
        "json": doc,
        "bin": blob,
        "vertex_count": int(pos["count"]),
        "triangle_count": int(tri["count"]) // 3,
        "attributes": sorted(prim["attributes"]),
        "has_texture": bool(doc.get("images")),
        "bytes": len(raw),
    }


def glb_positions(parsed: dict) -> np.ndarray:
    """Pull POSITION back out of a :func:`read_glb` result, for verification."""
    doc, blob = parsed["json"], parsed["bin"]
    acc = doc["accessors"][doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"]]
    view = doc["bufferViews"][acc["bufferView"]]
    start = int(view.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
    count = int(acc["count"])
    return np.frombuffer(blob, dtype=np.float32, count=count * 3,
                         offset=start).reshape(count, 3).copy()


def region_provenance_codes(
    regions: Iterable[str], classes: dict[str, str]
) -> np.ndarray:
    """Map per-vertex region labels to the numeric codes the GLB carries.

    0 = template, 1 = inferred, 2 = measured. Anything unclassified falls to
    template, because "we did not decide" must never render as "measured".
    """
    code = {"template": 0.0, "inferred": 1.0, "measured": 2.0}
    return np.array(
        [code.get(classes.get(r, "template"), 0.0) for r in regions], dtype=np.float32
    )


def summarise_regions(
    regions: Sequence[str], classes: dict[str, str]
) -> dict[str, list[str]]:
    """Group region labels by provenance class, for the API payload."""
    out: dict[str, list[str]] = {"measured": [], "inferred": [], "template": []}
    seen = set(regions)
    for region in REGIONS:
        if region not in seen:
            continue
        out.setdefault(classes.get(region, "template"), []).append(region)
    return out
