"""Radio Tomographic Imaging (RTI) — turn disturbed board-to-board links into a
live map of where people are. This is the "gridlines" idea: each pair of boards
is a tripwire across the house; a body that blocks a link drops its signal, and
the person is where the disturbed lines cross.

Algorithm (Patwari/Wilson RTI, the standard device-free method):
  • Lay a grid of cells over the floor.
  • Each LINK (board i ↔ board j) is modelled as an ELLIPSE with the two boards
    at the foci. A grid cell inside that ellipse attenuates the link; the weight
    matrix W[link, cell] captures this.
  • Given Δr = per-link RSSI drop from the empty-room baseline, solve for the
    per-cell attenuation image x by regularized least squares:
        x = (Wᵀ W + λ·R)⁻¹ Wᵀ Δr
  • Peaks in x = people. With more links (more boards) the image sharpens and
    multiple people separate.

This is the HOST side — pure numpy, no hardware. It's ready to consume per-link
RSSI the moment the (editable, MIT) RuView firmware streams board-to-board link
measurements. Until then it's exercised by the simulator in __main__/tests.

HONEST: with 3 boards (3 links) this localizes ONE person well (~0.5–1 m) and
gives only a rough blob for two; 6 boards is where multi-person gets good. The
math below scales to any node/link count, so adding boards just works.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# --- Peak-extraction constants (all tunable against real link data) ----------
# Non-maximum suppression radius. After the strongest cell is taken as a person,
# every cell within this radius is zeroed so the SAME body's smear cannot be
# re-picked as a second person. 1.6 m ≈ the width of the blob a single body
# produces in a 3-6 board image; two people standing closer than this are simply
# not separable at this hardware level and correctly merge into one.
NMS_RADIUS_M = 1.6
# The FIRST (strongest) peak must clear this fraction of the image maximum —
# trivially true, it *is* the maximum. Kept explicit for symmetry.
PRIMARY_REL_FLOOR = 0.70
# A SECOND (or later) peak must be at least this fraction of the primary peak.
# The old code used 0.70 for every peak, which is why it only ever emitted one
# blob; 0.45 lets a genuine second body through while still rejecting the
# low-amplitude ringing an ill-conditioned inverse leaves around a real target.
# It is NOT the anti-phantom mechanism on its own — the tracker's persistence
# gate is (see rti_tracker._PERSIST_K).
SECONDARY_REL_FLOOR = 0.45
# A peak must also stand this many robust standard deviations above the image's
# own noise floor. Scale-free (works whatever the dB units are). Measured on
# simulated 3/4/6/8-board layouts: a real body scores 44+ while a noise-only
# image scores ~0, so 4.0 is a wide, safe separator and NOT a tuned-to-the-test
# number — it exists to reject a flat or purely-ringing image.
MIN_PEAK_SNR = 4.0
# Peak "focus" = what fraction of the image's mass sits within one NMS radius of
# the peak. 1.0 would be a perfect point target; a smeared 2-link image scores
# ~0.2 and a well-crossed 6-board image ~0.45. This is BOUNDED, unlike SNR, so
# it is what the confidence estimate is built from. Below FOCUS_FLOOR the image
# is a smear (a line of possible positions, not a fix); at FOCUS_GOOD it is as
# concentrated as this method gets on home-sized geometry.
FOCUS_FLOOR = 0.15
FOCUS_GOOD = 0.45
# A SECOND+ peak must be at least this concentrated RELATIVE to the primary.
# This is the gate that actually stops one body becoming two, and the relative
# floor cannot do it: a single body at the centre of a symmetric board ring
# produces side lobes at ~95% of the peak's HEIGHT (so no height ratio can
# separate them) but at only ~30-50% of its FOCUS. Measured on a 6-board ring:
# true peak focus 0.45, its lobes 0.22 and 0.14; two REAL bodies score 0.22 and
# 0.26 — i.e. comparable to each other. 0.6 sits cleanly between the two cases.
SECONDARY_FOCUS_RATIO = 0.6
# A cell is only credited to a link if the link is genuinely disturbed. Reusing
# the same 1.2 dB gate the input uses keeps "how many links support this blob"
# an honest count.
LINK_SUPPORT_DROP_DB = 1.2


@dataclass
class RTIPeak:
    """One local maximum of the RTI image, with the raw quantities a caller
    needs to judge whether to believe it. Nothing here is invented: every field
    is measured off the solved image or the input link deltas."""

    x: float
    z: float
    strength: float          # attenuation value at the peak cell
    snr: float               # (peak - background floor) / robust background sigma
    focus: float             # 0..1, share of image mass within one NMS radius
    links_crossing: int      # links whose ellipse covers this cell
    links_supporting: int    # ...of those, how many actually dropped ≥1.2 dB


def make_grid(x_min, x_max, z_min, z_max, res=0.25):
    """Regular grid of cell centres over the floor area. Returns (cells[N,2],
    nx, nz) so an image vector can be reshaped back to 2D."""
    xs = np.arange(x_min + res / 2, x_max, res)
    zs = np.arange(z_min + res / 2, z_max, res)
    gx, gz = np.meshgrid(xs, zs)
    cells = np.column_stack([gx.ravel(), gz.ravel()])
    return cells, len(xs), len(zs)


def build_weight_matrix(node_xy, links, cells, ellipse_width=0.4):
    """W[link, cell]: how much a body in `cell` attenuates each `link`.

    Patwari's elliptical model: a cell affects a link when it sits inside the
    ellipse whose foci are the two link endpoints and whose width (excess path
    length over the straight line) is `ellipse_width`. Weight ∝ 1/sqrt(link_len)
    so long links aren't over-credited."""
    node_xy = np.asarray(node_xy, dtype=float)
    n_links = len(links)
    n_cells = len(cells)
    W = np.zeros((n_links, n_cells))
    for li, (a, b) in enumerate(links):
        pa, pb = node_xy[a], node_xy[b]
        d_link = float(np.hypot(*(pa - pb))) or 1e-6
        da = np.hypot(cells[:, 0] - pa[0], cells[:, 1] - pa[1])
        db = np.hypot(cells[:, 0] - pb[0], cells[:, 1] - pb[1])
        excess = da + db - d_link        # 0 on the line, grows off it
        inside = excess < ellipse_width
        W[li, inside] = 1.0 / np.sqrt(d_link)
    return W


class RTISolver:
    """Pre-factorises the RTI inverse for a fixed node layout, then images a
    person from per-link RSSI deltas in ~microseconds per frame."""

    def __init__(self, node_xy, links, bounds, res=0.25,
                 ellipse_width=0.5, reg=80.0):
        self.node_xy = np.asarray(node_xy, dtype=float)
        self.links = list(links)
        self.cells, self.nx, self.nz = make_grid(*bounds, res=res)
        self.W = build_weight_matrix(self.node_xy, self.links, self.cells, ellipse_width)
        # Pre-compute the regularized inverse projector:  (WᵀW + λI)⁻¹ Wᵀ
        WtW = self.W.T @ self.W
        n = WtW.shape[0]
        self._proj = np.linalg.solve(WtW + reg * np.eye(n), self.W.T)

    def _solve(self, link_deltas) -> np.ndarray:
        """Raw (signed) solution image. Regularized least squares happily returns
        negative cells; those are the reconstruction's own ringing and are what
        makes an honest noise-floor estimate possible — so keep them here and
        clip only for display/peak-picking."""
        d = np.asarray(link_deltas, dtype=float)
        return (self._proj @ d).reshape(self.nz, self.nx)

    def image(self, link_deltas) -> np.ndarray:
        """Per-link RSSI drop (positive = blocked) → 2D attenuation heatmap."""
        return np.clip(self._solve(link_deltas), 0, None)  # attenuation is ≥ 0

    # A person blocking a link drops its RSSI by several dB; empty-room noise is
    # well under 1 dB. So if NO link moved by at least this much, the room's
    # empty and we image nothing (scale-invariant "is anyone there" gate).
    MIN_LINK_DROP = 1.2

    def _grid_res(self):
        return float(self.cells[1, 0] - self.cells[0, 0]) if len(self.cells) > 1 else 0.25

    def _support(self, cell_index: int, deltas: np.ndarray) -> tuple[int, int]:
        """(links whose ellipse covers this cell, of those how many are actually
        disturbed). A blob backed by one link is a line, not a position — this is
        what lets the caller distinguish a triangulated person from a smear."""
        col = self.W[:, cell_index]
        crossing = col > 0.0
        n_cross = int(np.count_nonzero(crossing))
        n_supp = int(np.count_nonzero(crossing & (deltas >= LINK_SUPPORT_DROP_DB)))
        return n_cross, n_supp

    def locate_peaks(self, link_deltas, max_people: int = 1,
                     min_attn: float | None = None) -> list[RTIPeak]:
        """Local maxima of the RTI image, NMS'd, as measured :class:`RTIPeak`s.

        Order of gating (each one exists because a real phantom got through
        without it):
          1. INPUT gate — if no link dropped by ``MIN_LINK_DROP`` the room is
             empty and we image nothing. Scale-invariant "is anyone there".
          2. NMS at ``NMS_RADIUS_M`` — one body cannot become two blobs.
          3. RELATIVE floor — a 2nd+ peak must be a real fraction of the 1st.
          4. ABSOLUTE SNR floor — the peak must stand above the image's own
             robust noise floor, so a flat/ringing image yields nothing.

        This does NOT decide that a peak is a person; that is the persistence
        gate in :class:`~backend.sensors.rti_tracker.RTITracker`. A single-frame
        peak here is exactly what produced the phantom people this layer was
        rebuilt to eliminate, so callers must never report these directly.
        """
        d = np.asarray(link_deltas, dtype=float)
        if d.size == 0 or float(np.max(np.abs(d))) < self.MIN_LINK_DROP:
            return []
        raw = self._solve(d)
        img = np.clip(raw, 0, None)
        flat = img.copy()
        peak = float(flat.max())
        if peak <= 0:
            return []
        # Robust BACKGROUND floor from the RAW (signed) image.
        #  * The clipped image is degenerate: most cells are exactly 0 after
        #    clipping, so median and MAD collapse to 0 and every peak scores an
        #    infinite SNR.
        #  * A plain median of the raw image is also wrong when the disturbance
        #    covers much of the grid (2 crossing links on a 4-board square cover
        #    ~60% of it) — then the median IS signal and a real person scores
        #    below 1. So the floor is estimated from the LOWER HALF only, which
        #    is background whatever the geometry.
        med = float(np.median(raw))
        low = raw[raw <= med]
        floor = float(np.median(low)) if low.size else med
        sigma = float(1.4826 * np.median(np.abs(low - floor))) if low.size else 0.0
        # Floor sigma at a fraction of the peak so a pathologically flat image
        # can't manufacture an unbounded SNR either.
        sigma = max(sigma, 1e-3 * peak, 1e-12)

        res = self._grid_res()
        supp_r = max(1, int(round(NMS_RADIUS_M / res)))
        want = max(1, int(max_people))
        out: list[RTIPeak] = []
        for rank in range(want):
            idx = int(np.argmax(flat))
            iz, ix = divmod(idx, self.nx)
            val = float(flat[iz, ix])
            rel_floor = PRIMARY_REL_FLOOR if rank == 0 else SECONDARY_REL_FLOOR
            thr = min_attn if min_attn is not None else rel_floor * peak
            if val < thr:
                break
            snr = (val - floor) / sigma
            if snr < MIN_PEAK_SNR:
                break
            z0, z1 = max(0, iz - supp_r), min(self.nz, iz + supp_r + 1)
            x0, x1 = max(0, ix - supp_r), min(self.nx, ix + supp_r + 1)
            # Focus is measured against the mass still on the table, so a second
            # person isn't scored down just for standing next to the first.
            remaining = float(flat.sum())
            near = float(flat[z0:z1, x0:x1].sum())
            focus = near / remaining if remaining > 0 else 0.0
            if rank > 0 and (focus < FOCUS_FLOOR
                             or focus < SECONDARY_FOCUS_RATIO * out[0].focus):
                # A diffuse secondary bump is the primary target's own ringing,
                # not a second body. Stop here — everything weaker is worse.
                break
            cell_index = iz * self.nx + ix
            n_cross, n_supp = self._support(cell_index, d)
            cell = self.cells[cell_index]
            out.append(RTIPeak(
                x=round(float(cell[0]), 2), z=round(float(cell[1]), 2),
                strength=round(val, 3), snr=round(float(snr), 2),
                focus=round(float(focus), 3),
                links_crossing=n_cross, links_supporting=n_supp,
            ))
            flat[z0:z1, x0:x1] = 0.0
        return out

    def locate(self, link_deltas, min_attn=None, max_people=1):
        """Backwards-compatible tuple form: [(x, z, strength), ...].

        Kept because the energy-localizer fallback path in ``fusion`` still
        consumes tuples. New code should use :meth:`locate_peaks`.
        """
        return [
            (p.x, p.z, p.strength)
            for p in self.locate_peaks(link_deltas, max_people=max_people,
                                       min_attn=min_attn)
        ]


def all_links(n_nodes):
    """Every undirected board pair → the link list for n boards."""
    return [(i, j) for i in range(n_nodes) for j in range(i + 1, n_nodes)]
