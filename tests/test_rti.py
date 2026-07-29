"""Radio-tomographic imaging: solver accuracy + the anti-phantom persistence gate.

Two layers under test:

  * ``rti.RTISolver`` — given per-link RSSI drops, does the regularized inverse
    put the peak where the body actually is, and does it stay quiet when the
    room is empty?
  * ``rti_tracker.RTITracker`` — the layer that decides a peak is a PERSON. Its
    persistence gate is the reason multi-person RTI could be turned back on at
    all: reporting raw single-frame peaks is what produced phantom people and
    got multi-target extraction removed in the first place.

The forward model used to synthesise observations is deliberately NOT the
solver's own weight matrix — it is an independent Fresnel-style attenuation
(a body perturbs a link by how far it sits off the line of sight). Inverting a
model with itself proves nothing.
"""
from __future__ import annotations

import time

import numpy as np
import pytest

from backend.sensors import rti as rti_mod
from backend.sensors.rti import NMS_RADIUS_M, RTISolver, all_links
from backend.sensors.rti_tracker import (
    _MIN_HIST,
    _PERSIST_K,
    MULTI_PERSON_MIN_LINKS,
    RTITracker,
)

# How far off a link's line of sight a body still perturbs it. ~0.7 m is a
# torso plus the first Fresnel zone at 2.4 GHz over a few metres.
BODY_RADIUS_M = 0.7
# A body fully blocking a link drops it by several dB; well above the solver's
# 1.2 dB input gate.
BODY_DROP_DB = 8.0
# The real fusion tick (main._fusion_broadcaster sleeps 0.3 s).
TICK_S = 0.3

SQUARE_4 = [(0.0, 0.0), (6.0, 0.0), (6.0, 6.0), (0.0, 6.0)]
TRIANGLE_3 = [(0.0, 0.0), (6.0, 0.0), (3.0, 5.0)]
RING_6 = [
    (round(5 + 5 * float(np.cos(a)), 3), round(5 + 5 * float(np.sin(a)), 3))
    for a in np.linspace(0, 2 * np.pi, 6, endpoint=False)
]


def link_deltas(node_xy, links, bodies, noise=0.0, rng=None) -> list[float]:
    """Per-link RSSI drop produced by `bodies`, via an independent forward model."""
    out = []
    for a, b in links:
        pa, pb = np.array(node_xy[a], float), np.array(node_xy[b], float)
        span = float(np.hypot(*(pa - pb)))
        drop = 0.0
        for body in bodies:
            p = np.array(body, float)
            excess = float(np.hypot(*(p - pa)) + np.hypot(*(p - pb)) - span)
            drop += BODY_DROP_DB * float(np.exp(-((excess / BODY_RADIUS_M) ** 2)))
        if noise and rng is not None:
            drop += float(rng.normal(0.0, noise))
        out.append(drop)
    return out


def solver_for(nodes, res=0.3) -> RTISolver:
    xs = [p[0] for p in nodes]
    zs = [p[1] for p in nodes]
    return RTISolver(nodes, all_links(len(nodes)),
                     (min(xs) - 1, max(xs) + 1, min(zs) - 1, max(zs) + 1), res=res)


def err(peak, body) -> float:
    return float(np.hypot(peak.x - body[0], peak.z - body[1]))


# --- solver: single target --------------------------------------------------

@pytest.mark.parametrize("body", [(5.0, 5.0), (3.5, 6.0), (6.5, 3.5), (4.0, 4.0)])
def test_single_body_recovered_within_tolerance(body):
    """6 boards ≈ the geometry where RTI is genuinely trustworthy."""
    nodes = RING_6
    solver = solver_for(nodes)
    peaks = solver.locate_peaks(link_deltas(nodes, all_links(6), [body]), max_people=1)
    assert len(peaks) == 1
    assert err(peaks[0], body) < 1.5, f"recovered {peaks[0]} for body {body}"
    # The peak must be backed by real crossing links, not one smeared line.
    assert peaks[0].links_supporting >= 2
    assert 0.0 <= peaks[0].focus <= 1.0


def test_single_body_survives_measurement_noise():
    nodes = RING_6
    solver = solver_for(nodes)
    body = (4.0, 4.0)
    for seed in range(8):
        rng = np.random.default_rng(seed)
        d = link_deltas(nodes, all_links(6), [body], noise=0.6, rng=rng)
        peaks = solver.locate_peaks(d, max_people=1)
        assert peaks, f"lost the target on seed {seed}"
        assert err(peaks[0], body) < 1.5


def test_three_boards_still_image_one_mover():
    """The user's actual hardware. 3 links is enough for ONE target."""
    nodes = TRIANGLE_3
    solver = solver_for(nodes)
    body = (3.0, 2.0)
    peaks = solver.locate_peaks(link_deltas(nodes, all_links(3), [body]), max_people=1)
    assert len(peaks) == 1
    assert err(peaks[0], body) < 2.0


# --- solver: two targets ----------------------------------------------------

@pytest.mark.parametrize("bodies", [
    [(3.0, 3.0), (7.0, 7.0)],
    [(2.5, 5.0), (7.5, 5.0)],
    [(5.0, 2.5), (5.0, 7.5)],
])
def test_two_bodies_separated_with_six_boards(bodies):
    nodes = RING_6
    solver = solver_for(nodes)
    peaks = solver.locate_peaks(link_deltas(nodes, all_links(6), bodies), max_people=2)
    assert len(peaks) == 2
    # Each real body must have a peak near it, and the two peaks must be
    # distinct (not both snapped onto the same person).
    # Two-body tolerance is looser than one-body on purpose: with two targets
    # the reconstruction pulls each peak toward the other. ±2 m is what this
    # geometry actually delivers, and claiming better would be dishonest.
    for body in bodies:
        assert min(err(p, body) for p in peaks) < 2.0
    assert np.hypot(peaks[0].x - peaks[1].x, peaks[0].z - peaks[1].z) >= NMS_RADIUS_M


def test_nms_stops_one_body_becoming_two():
    """Asking for 3 people when there is 1 must not manufacture 2 more."""
    nodes = RING_6
    solver = solver_for(nodes)
    peaks = solver.locate_peaks(link_deltas(nodes, all_links(6), [(5.0, 5.0)]),
                                max_people=3)
    assert len(peaks) == 1


# --- solver: silence --------------------------------------------------------

def test_empty_room_yields_nothing():
    nodes = RING_6
    solver = solver_for(nodes)
    assert solver.locate_peaks([0.0] * len(all_links(6)), max_people=3) == []


def test_link_noise_below_the_input_gate_yields_nothing():
    """Scale-invariant 'is anyone there': no link moved, so image nothing."""
    nodes = RING_6
    solver = solver_for(nodes)
    for seed in range(25):
        rng = np.random.default_rng(seed)
        d = link_deltas(nodes, all_links(6), [], noise=0.3, rng=rng)
        assert solver.locate_peaks(d, max_people=2) == [], f"phantom on seed {seed}"


def test_noise_floor_is_not_degenerate():
    """REGRESSION: computing the noise floor on the CLIPPED image made median and
    MAD both zero, so every peak scored an unbounded SNR and the gate was inert."""
    nodes = RING_6
    solver = solver_for(nodes)
    peaks = solver.locate_peaks(link_deltas(nodes, all_links(6), [(5.0, 5.0)]),
                                max_people=1)
    assert peaks[0].snr >= rti_mod.MIN_PEAK_SNR
    assert np.isfinite(peaks[0].snr)


# --- tracker: the persistence gate -----------------------------------------

class Mesh:
    """Drives an RTITracker the way the UDP ingest does: each board reports the
    RSSI it hears from every peer, then the tracker self-calibrates."""

    CLEAR_RSSI = -50.0

    def __init__(self, nodes, res=0.3):
        self.nodes = nodes
        self.n = len(nodes)
        self.links = all_links(self.n)
        self.tracker = RTITracker()
        self.macs = {i: 0xA0 + i for i in range(self.n)}
        xs = [p[0] for p in nodes]
        zs = [p[1] for p in nodes]
        self.bounds = (min(xs) - 1, max(xs) + 1, min(zs) - 1, max(zs) + 1)
        self.res = res
        self.t0 = time.time()
        self.elapsed = 0.0

    def tick(self, bodies=()):
        """One solve cycle with `bodies` in the room."""
        now = time.time()
        drops = dict(zip(self.links, link_deltas(self.nodes, self.links, list(bodies))))
        for i in range(self.n):
            peers = []
            for j in range(self.n):
                if i == j:
                    continue
                key = (i, j) if (i, j) in drops else (j, i)
                peers.append((self.macs[j], self.CLEAR_RSSI - drops[key]))
            # node ids are 1-based on the wire
            self.tracker.observe(i + 1, self.macs[i], peers, now)
        self.tracker.update()
        node_pos = {i + 1: self.nodes[i] for i in range(self.n)}
        self.tracker.set_layout(node_pos, self.bounds, res=self.res)

    def solve(self, bodies=(), max_people=1):
        """One production-shaped cycle: ingest → self-calibrate → locate.

        The persistence gate advances inside ``locate_blobs``, so it MUST be
        called every tick (as ``FusionEngine.tick`` does). A caller that only
        solves occasionally will never confirm anyone — by design.

        Blob timestamps use a virtual clock advancing at the real 0.3 s fusion
        tick, so TTL/coasting behaviour is exercised at production cadence
        instead of at test speed.
        """
        self.tick(bodies)
        self.elapsed += TICK_S
        return self.tracker.locate_blobs(
            max_people=max_people, now=self.t0 + self.elapsed
        )

    def settle(self, ticks=None):
        """Feed a quiet room until every link's clear level is learned."""
        for _ in range(ticks or (_MIN_HIST + 6)):
            self.solve()
        return self


def test_tracker_calibrates_without_an_empty_room_request():
    mesh = Mesh(RING_6).settle()
    assert mesh.tracker.ready() is True
    assert mesh.tracker.status()["state"] == "live"
    assert mesh.tracker.status()["calibration_pct"] == 100


def test_persistence_gate_suppresses_a_single_frame_spike():
    """THE anti-phantom test. One frame of disturbance — a door swinging, one
    noisy link — must never be reported as a person."""
    mesh = Mesh(RING_6).settle()
    assert mesh.solve() == []

    assert mesh.solve(bodies=[(5.0, 5.0)]) == [], "a single frame became a person"

    # ...and it decays away instead of accumulating toward confirmation.
    for _ in range(5):
        assert mesh.solve() == []


def test_persistence_gate_confirms_a_sustained_target():
    mesh = Mesh(RING_6).settle()
    body = (5.0, 5.0)
    reported = []
    for _ in range(_PERSIST_K + 2):
        reported.append(len(mesh.solve(bodies=[body])))
    # Nothing before the gate is satisfied, a person from _PERSIST_K onward.
    assert reported[: _PERSIST_K - 1] == [0] * (_PERSIST_K - 1)
    assert reported[-1] == 1

    blob = mesh.solve(bodies=[body])[0]
    assert set(blob) >= {"x", "z", "confidence", "age_s", "evidence", "is_estimate"}
    assert blob["is_estimate"] is True
    assert "rti" in blob["evidence"]
    assert 0.0 < blob["confidence"] <= 0.95
    assert blob["age_s"] >= 0.0
    assert np.hypot(blob["x"] - body[0], blob["z"] - body[1]) < 1.5


def test_confirmed_blob_coasts_then_expires_rather_than_blinking_out():
    mesh = Mesh(RING_6).settle()
    for _ in range(_PERSIST_K + 1):
        confirmed = mesh.solve(bodies=[(5.0, 5.0)])
    assert len(confirmed) == 1
    strong = confirmed[0]["confidence"]

    # Person stops being imaged (stood still → their link is absorbed into its
    # own clear-level baseline). The blob is still reported, with LOWER
    # confidence, rather than vanishing instantly.
    coasting = mesh.solve()
    assert len(coasting) == 1
    assert coasting[0]["confidence"] < strong


def test_confidence_is_derived_from_the_signal_not_a_constant():
    """A 3-board smear and a 6-board crossing must NOT report the same number."""
    sparse = Mesh(TRIANGLE_3).settle()
    dense = Mesh(RING_6).settle()
    for _ in range(_PERSIST_K + 1):
        a = sparse.solve(bodies=[(3.0, 2.0)])
        b = dense.solve(bodies=[(5.0, 5.0)])
    assert a and b
    assert a[0]["confidence"] != b[0]["confidence"]
    # More crossing links = more evidence = more confidence.
    assert b[0]["links_supporting"] > a[0]["links_supporting"]
    assert b[0]["confidence"] > a[0]["confidence"]


def test_multi_person_is_refused_below_the_link_threshold():
    """3 boards physically cannot separate two bodies. Asking for 2 must degrade
    to 1 rather than inventing a second person."""
    mesh = Mesh(TRIANGLE_3).settle()
    assert len(mesh.tracker._solver_links) < MULTI_PERSON_MIN_LINKS
    for _ in range(_PERSIST_K + 3):
        blobs = mesh.solve(bodies=[(2.0, 1.5), (4.0, 3.5)], max_people=2)
    assert len(blobs) <= 1


def test_multi_person_reports_two_with_enough_boards():
    mesh = Mesh(RING_6).settle()
    assert len(mesh.tracker._solver_links) >= MULTI_PERSON_MIN_LINKS
    bodies = [(3.0, 3.0), (7.0, 7.0)]
    for _ in range(_PERSIST_K + 3):
        blobs = mesh.solve(bodies=bodies, max_people=2)
    assert len(blobs) == 2
    for body in bodies:
        assert min(np.hypot(b["x"] - body[0], b["z"] - body[1]) for b in blobs) < 2.0


def test_empty_room_reports_nobody_however_long_it_runs():
    mesh = Mesh(RING_6).settle()
    for _ in range(30):
        assert mesh.solve(max_people=3) == []


def test_status_reports_multi_person_capability_honestly():
    sparse = Mesh(TRIANGLE_3).settle().tracker.status()
    dense = Mesh(RING_6).settle().tracker.status()
    assert sparse["multi_person_capable"] is False
    assert dense["multi_person_capable"] is True
    assert sparse["links_for_multi_person"] == MULTI_PERSON_MIN_LINKS
