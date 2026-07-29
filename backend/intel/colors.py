"""Curated colour vocabulary + CIELAB nearest-name resolution.

Shared by ``attributes.py`` (clothing) and ``vehicles.py`` (paint) so a shirt
and a car are named by exactly the same rule.

Why Lab and not HSV/RGB: CIELAB is perceptually near-uniform, so Euclidean
distance in it corresponds roughly to "how different do these look to a
person". Naming by nearest neighbour in RGB puts navy next to black and dark
brown next to maroon; in Lab it doesn't.

The reference values are OpenCV-convention Lab (L 0..255, a/b 0..255 with a
128 offset) computed once from each swatch's sRGB triplet at import time, so
there is a single source of truth (the hex) and no hand-typed Lab constants
to drift.

Pure CPU, no I/O — safe to call from a thread executor.
"""
from __future__ import annotations

from typing import Iterable

import numpy as np

# The curated table from the spec. Hexes are mid-tone, saturated-but-real
# garment colours picked so each name owns a distinct region of Lab.
SWATCHES: dict[str, str] = {
    "black": "#1A1A1C",
    "grey": "#8A8F94",
    "white": "#F2F3F4",
    "navy": "#1F2E52",
    "blue": "#2F6FD0",
    "green": "#2E7D4F",
    "red": "#C0392B",
    "orange": "#E07B24",
    "yellow": "#E8C531",
    "brown": "#6B4A2F",
    "tan": "#C2A276",
    "purple": "#6B4C9A",
    "pink": "#E48AA8",
}

# Rough sRGB envelope of human skin across tones, used to exclude skin pixels
# from a clothing cluster (a bare arm inside the torso band is not a shirt).
# Derived from the common HSV skin gate (H 0-25 or 160-180, S 0.18-0.68,
# V > 0.30) — same rule used for the face-covering skin ratio, kept in one
# place so the two can't disagree.
SKIN_HSV_RANGES: tuple[tuple[tuple[int, int, int], tuple[int, int, int]], ...] = (
    ((0, 46, 60), (25, 175, 255)),
    ((160, 46, 60), (179, 175, 255)),
)


def _hex_to_bgr(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return b, g, r


def _bgr_to_lab(bgr: tuple[int, int, int]) -> np.ndarray:
    import cv2

    px = np.array([[list(bgr)]], dtype=np.uint8)
    lab = cv2.cvtColor(px, cv2.COLOR_BGR2LAB)[0, 0]
    return lab.astype(np.float32)


def _build_reference() -> tuple[list[str], np.ndarray]:
    names = list(SWATCHES.keys())
    labs = np.stack([_bgr_to_lab(_hex_to_bgr(SWATCHES[n])) for n in names])
    return names, labs


_NAMES: list[str] | None = None
_LABS: np.ndarray | None = None


def reference_table() -> tuple[list[str], np.ndarray]:
    """(names, Nx3 Lab array). Built lazily so importing this module doesn't
    require cv2 to already be importable."""
    global _NAMES, _LABS
    if _NAMES is None or _LABS is None:
        _NAMES, _LABS = _build_reference()
    return _NAMES, _LABS


def lab_to_hex(lab: Iterable[float]) -> str:
    """Convert an OpenCV-convention Lab triplet back to an sRGB hex string."""
    import cv2

    arr = np.array([[list(lab)]], dtype=np.uint8)
    b, g, r = (int(v) for v in cv2.cvtColor(arr, cv2.COLOR_LAB2BGR)[0, 0])
    return f"#{r:02X}{g:02X}{b:02X}"


def name_for_lab(lab: Iterable[float]) -> tuple[str, float]:
    """Nearest curated colour name for an OpenCV Lab triplet.

    Returns ``(name, distance)``. Distance is plain Euclidean in OpenCV Lab
    units; roughly, <25 is a confident match, >60 means the colour sits
    between two names (e.g. a teal between blue and green).

    Lightness dominates the achromatic decisions, which is what we want: a
    very dark navy and black are separated mostly by L and a small b shift,
    and the reference swatches encode exactly that.
    """
    names, labs = reference_table()
    v = np.asarray(list(lab), dtype=np.float32)
    d = np.linalg.norm(labs - v[None, :], axis=1)
    i = int(np.argmin(d))
    return names[i], float(d[i])


def describe_lab(lab: Iterable[float]) -> dict:
    """``{name, hex, lab, distance}`` for one Lab triplet."""
    triplet = [float(x) for x in lab]
    name, dist = name_for_lab(triplet)
    return {
        "name": name,
        "hex": lab_to_hex(triplet),
        "lab": [round(x, 2) for x in triplet],
        "distance": round(dist, 2),
    }


def skin_mask(bgr_region: np.ndarray) -> np.ndarray:
    """Boolean mask of likely-skin pixels in a BGR region."""
    import cv2

    hsv = cv2.cvtColor(bgr_region, cv2.COLOR_BGR2HSV)
    mask = np.zeros(hsv.shape[:2], dtype=bool)
    for lo, hi in SKIN_HSV_RANGES:
        mask |= cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8)) > 0
    return mask
