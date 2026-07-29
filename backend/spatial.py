"""Spatial reasoning: zones, floors, dwell, proximity, loitering, perimeter.

Pure numpy + stdlib. Operates on a ``WorldConfig`` and ``(x, y, z)`` world
positions. The pipeline owns one instance of each stateful detector per
camera and feeds it per-frame.
"""
from __future__ import annotations

import math
import time
from collections import defaultdict, deque
from typing import Optional

import numpy as np

from .world import WorldConfig, Zone


# --- Geometry primitives ----------------------------------------------------


def point_in_polygon(p: tuple[float, float], poly: list[list[float]]) -> bool:
    """Even-odd ray-cast point-in-polygon (XZ plane). Handles concave shapes."""
    if not poly or len(poly) < 3:
        return False
    pts = np.asarray(poly, dtype=np.float64)
    x, z = float(p[0]), float(p[1])
    n = len(pts)
    inside = False
    j = n - 1
    for i in range(n):
        xi, zi = pts[i]
        xj, zj = pts[j]
        if ((zi > z) != (zj > z)) and (
            x < (xj - xi) * (z - zi) / ((zj - zi) or 1e-12) + xi
        ):
            inside = not inside
        j = i
    return inside


def floor_for(world_pos, world: WorldConfig) -> int:
    """Pick the floor whose [y_min, y_max] band contains Y; else nearest."""
    y = float(world_pos[1])
    if not world.floors:
        return 0
    for f in world.floors:
        if f.y_min <= y <= f.y_max:
            return f.idx
    # nearest band by distance to its midpoint
    best = min(
        world.floors,
        key=lambda f: abs(y - (f.y_min + f.y_max) / 2.0),
    )
    return best.idx


def zone_for(world_pos, world: WorldConfig) -> Optional[Zone]:
    """First zone on the matching floor whose polygon contains (x, z)."""
    fl = floor_for(world_pos, world)
    px, pz = float(world_pos[0]), float(world_pos[2])
    # Prefer zones on the resolved floor, then any zone (exterior fallback).
    ordered = sorted(world.zones, key=lambda z: 0 if z.floor == fl else 1)
    for z in ordered:
        if point_in_polygon((px, pz), z.polygon):
            return z
    return None


# --- Dwell tracking ---------------------------------------------------------


class ZoneTransition:
    __slots__ = ("person_id", "from_zone", "to_zone", "floor", "entered_at", "dwell_seconds")

    def __init__(self, person_id, from_zone, to_zone, floor, entered_at, dwell_seconds):
        self.person_id = person_id
        self.from_zone = from_zone
        self.to_zone = to_zone
        self.floor = floor
        self.entered_at = entered_at
        self.dwell_seconds = dwell_seconds


class DwellTracker:
    """Per-person current zone + accumulated dwell seconds.

    ``update`` returns a ``ZoneTransition`` only when the person changes zone
    (or first appears), carrying how long they sat in the *previous* zone.
    """

    def __init__(self):
        self._cur: dict[str, str] = {}
        self._since: dict[str, float] = {}
        self._floor: dict[str, int] = {}
        self.dwell: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))

    def update(
        self, person_id: str, zone_id: Optional[str], floor: int, ts: float
    ) -> Optional[ZoneTransition]:
        zone_id = zone_id or ""
        prev = self._cur.get(person_id)
        if prev == zone_id:
            since = self._since.get(person_id, ts)
            if zone_id:
                self.dwell[person_id][zone_id] = ts - since
            return None
        trans = None
        if prev is not None:
            since = self._since.get(person_id, ts)
            dwell = max(0.0, ts - since)
            if prev:
                self.dwell[person_id][prev] = dwell
            trans = ZoneTransition(person_id, prev, zone_id, floor, since, dwell)
        self._cur[person_id] = zone_id
        self._since[person_id] = ts
        self._floor[person_id] = floor
        return trans

    def dwell_seconds(self, person_id: str, zone_id: str, ts: float) -> float:
        if self._cur.get(person_id) == zone_id:
            return max(0.0, ts - self._since.get(person_id, ts))
        return self.dwell.get(person_id, {}).get(zone_id, 0.0)


# --- Loitering --------------------------------------------------------------


class LoiteringDetector:
    """Fires once when an unknown/watchlist person sits >threshold s in a zone."""

    def __init__(self, threshold_s: float = 60.0):
        self.threshold_s = threshold_s
        self._fired: set[tuple[str, str]] = set()

    def check(
        self, person_id: str, status: str, zone_id: Optional[str], dwell_s: float
    ) -> bool:
        if not zone_id or status == "known":
            return False
        key = (person_id, zone_id)
        if dwell_s >= self.threshold_s and key not in self._fired:
            self._fired.add(key)
            return True
        if dwell_s < self.threshold_s * 0.5:
            self._fired.discard(key)
        return False


# --- Perimeter watch --------------------------------------------------------


class PerimeterWatcher:
    """Exterior zone breach during its watch window by a non-known person."""

    def __init__(self, cooldown_s: float = 120.0):
        self.cooldown_s = cooldown_s
        self._last: dict[tuple[str, str], float] = {}

    def check(
        self, person_id: str, status: str, zone: Optional[Zone], ts: float
    ) -> bool:
        if zone is None or not zone.is_exterior or status == "known":
            return False
        if zone.watch_after_hour is not None:
            hour = time.localtime(ts).tm_hour
            after = zone.watch_after_hour
            # window wraps midnight: [after, 24) U [0, 6)
            active = hour >= after or hour < 6
            if not active:
                return False
        key = (person_id, zone.id)
        if ts - self._last.get(key, 0.0) > self.cooldown_s:
            self._last[key] = ts
            return True
        return False


# --- Proximity / crowd ------------------------------------------------------


class ProximityDetector:
    """Group people within ``radius`` m; flags crowds >= ``min_group``."""

    def __init__(self, radius: float = 1.5, min_group: int = 3):
        self.radius = radius
        self.min_group = min_group

    def groups(self, positions: dict[str, tuple[float, float, float]]) -> list[list[str]]:
        ids = list(positions.keys())
        parent = {i: i for i in ids}

        def find(a):
            while parent[a] != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = ids[i], ids[j]
                pa = np.asarray(positions[a], dtype=np.float64)
                pb = np.asarray(positions[b], dtype=np.float64)
                if np.linalg.norm(pa - pb) <= self.radius:
                    parent[find(a)] = find(b)

        clusters: dict[str, list[str]] = defaultdict(list)
        for i in ids:
            clusters[find(i)].append(i)
        return [g for g in clusters.values() if len(g) >= self.min_group]


# --- Path smoothing ---------------------------------------------------------


class PathSmoother:
    """Catmull-Rom spline through the last ``maxlen`` world points per id."""

    def __init__(self, maxlen: int = 60):
        self.maxlen = maxlen
        self._pts: dict[int, deque] = defaultdict(lambda: deque(maxlen=self.maxlen))

    def add(self, track_id: int, p: tuple[float, float, float]) -> None:
        self._pts[track_id].append(tuple(float(v) for v in p))

    def smoothed(self, track_id: int, samples_per_seg: int = 6) -> list[list[float]]:
        pts = list(self._pts.get(track_id, []))
        if len(pts) < 4:
            return [list(p) for p in pts]
        P = np.asarray(pts, dtype=np.float64)
        out: list[list[float]] = []
        for i in range(1, len(P) - 2):
            p0, p1, p2, p3 = P[i - 1], P[i], P[i + 1], P[i + 2]
            for s in range(samples_per_seg):
                t = s / samples_per_seg
                t2, t3 = t * t, t * t * t
                pt = 0.5 * (
                    (2 * p1)
                    + (-p0 + p2) * t
                    + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2
                    + (-p0 + 3 * p1 - 3 * p2 + p3) * t3
                )
                out.append([float(pt[0]), float(pt[1]), float(pt[2])])
        return out

    def drop(self, track_id: int) -> None:
        self._pts.pop(track_id, None)


def height_from_keypoints_world(kps_world: list) -> float:
    """Estimate person height as the world-Y span of projected keypoints."""
    if not kps_world:
        return 0.0
    ys = [float(p[1]) for p in kps_world]
    return float(abs(max(ys) - min(ys)))
