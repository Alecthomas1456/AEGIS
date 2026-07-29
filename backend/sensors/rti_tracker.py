"""Host-side RTI tracker — turns the boards' per-link RSSI reports into people.

Consumes the `0xC5110007` link packets the edited RuView firmware streams (each
board reports the RSSI of every other board it hears), maintains:
  • a MAC→node-id map (each board reports its own MAC + provisioned node id),
  • the current undirected per-link RSSI (averaging both directions),
  • an empty-room BASELINE per link (EMA'd only while the room reads clear),
then builds an :class:`RTISolver` from the boards' placed positions and images
people from the per-link RSSI DROP (baseline − current).

Kept separate from the energy-weighted localizer so it can run alongside it and
be switched on once real link data is flowing (runtime ``wifi_rti_enabled``).
"""
from __future__ import annotations

import logging
import time
from collections import deque

import numpy as np

from .kalman import KalmanCV2D
from .rti import FOCUS_FLOOR, FOCUS_GOOD, RTISolver

log = logging.getLogger("aegis.sensors.rti")

# Per-link rolling history. Each link's "clear" (unobstructed) level is the HIGH
# percentile of its own recent RSSI — the moments nothing was crossing THAT link.
# This self-calibrates continuously and per-link, so it works even though the
# whole house is never empty/still and a dog is wandering around: each link finds
# its own clear level from its own quiet moments, independently.
_HIST_LEN = 160        # rolling samples per link (~1–1.5 min)
_BASE_PCT = 80         # "clear" = 80th-percentile RSSI (least obstruction)
_MIN_HIST = 16         # samples before a link is trustworthy (~10–20 s)

# --- Multi-target blob tracking (the anti-phantom layer) --------------------
# THE PERSISTENCE GATE. A peak in a single solved image is NOT a person: an
# ill-conditioned inverse, one noisy link, or a door swinging all produce a
# one-frame maximum. Historically, reporting those directly is exactly what put
# phantom people in the user's house — which is why multi-person was ripped out
# entirely. It comes back gated: a candidate must be re-found within
# _PERSIST_RADIUS_M on _PERSIST_K CONSECUTIVE solves before it is ever reported.
# At the ~3 Hz fusion tick that is ~1 s of coherent evidence — a walking person
# clears it easily, a transient never does.
_PERSIST_K = 3
_PERSIST_RADIUS_M = 1.2
# Frame-to-frame association radius for an already-confirmed blob. Slightly
# wider than the persistence radius: a confirmed person is allowed to move
# faster than a candidate is allowed to wander before we believe it.
_ASSOC_RADIUS_M = 1.8
# A confirmed blob that stops being imaged (person stood still → their blocked
# link is absorbed into its own baseline) decays over this long instead of
# vanishing, so the figure doesn't blink out mid-room.
_BLOB_TTL_S = 2.5
# A candidate that misses this many consecutive solves is abandoned. Kept small
# so a flicker never accumulates its way to confirmation across minutes.
_CANDIDATE_MISS_LIMIT = 2
# Hard ceiling on simultaneous RTI blobs regardless of what the caller asks for.
# Above ~6 targets the Patwari inverse on a home-sized link set is not resolving
# people any more, it is resolving noise.
MAX_TRACKED_BLOBS = 6
# Links needed before the multi-person path is trustworthy at all. 3 boards = 3
# links images ONE mover well; genuine 2+ separation wants ≥4-6 boards (6-15
# links) with the boards spread around the room, not clustered on one wall.
MULTI_PERSON_MIN_LINKS = 6


class _Blob:
    """One tracked RTI target: a Kalman-smoothed position plus the evidence
    counters the persistence gate and the confidence estimate are built from."""

    __slots__ = ("x", "z", "kf", "hits", "misses", "first_ts", "last_hit_ts",
                 "snr", "focus", "links_supporting", "links_crossing", "strength")

    def __init__(self, peak, now: float):
        self.x, self.z = peak.x, peak.z
        self.kf = KalmanCV2D()
        self.kf.update(peak.x, peak.z, now, moving=True)
        self.hits = 1
        self.misses = 0
        self.first_ts = now
        self.last_hit_ts = now
        self.snr = peak.snr
        self.focus = peak.focus
        self.links_supporting = peak.links_supporting
        self.links_crossing = peak.links_crossing
        self.strength = peak.strength

    @property
    def confirmed(self) -> bool:
        return self.hits >= _PERSIST_K

    def hit(self, peak, now: float) -> None:
        self.hits += 1
        self.misses = 0
        self.last_hit_ts = now
        self.snr = peak.snr
        self.focus = peak.focus
        self.links_supporting = peak.links_supporting
        self.links_crossing = peak.links_crossing
        self.strength = peak.strength
        self.x, self.z = self.kf.update(peak.x, peak.z, now, moving=True)

    def miss(self) -> None:
        self.misses += 1

    def confidence(self, now: float) -> float:
        """Confidence from MEASURED quantities only — no magic number.

          • how concentrated the blob is (focus): a smear spanning half the room
            is a line of possible positions, not a fix;
          • how many DISTURBED links actually crossed the peak cell — one link
            cannot give a position no matter how strong it is;
          • how long the blob has persisted (the phantom filter's own evidence);
          • decayed while coasting with no fresh image support.

        Deliberately NOT included: raw peak height. It scales with how much the
        body happens to attenuate and with the units of the RSSI drop, so a
        strong-but-smeared blob would score high on it. SNR is used as the
        accept/reject gate in ``rti.locate_peaks`` instead of as a score.
        """
        focus_term = min(1.0, max(0.0, (self.focus - FOCUS_FLOOR)
                                  / max(1e-6, FOCUS_GOOD - FOCUS_FLOOR)))
        # 4 disturbed links crossing a cell is a genuine intersection; more is
        # better but saturates — the ceiling keeps a dense mesh from claiming
        # certainty the physics doesn't support.
        link_term = min(1.0, max(0.0, (self.links_supporting - 1) / 3.0))
        persist_term = min(1.0, self.hits / float(2 * _PERSIST_K))
        conf = 0.15 + 0.35 * focus_term + 0.25 * link_term + 0.25 * persist_term
        coast = now - self.last_hit_ts
        if coast > 0:
            conf *= max(0.0, 1.0 - coast / _BLOB_TTL_S)
        return round(min(0.95, max(0.0, conf)), 2)

    def evidence(self, now: float) -> list[str]:
        ev = ["rti"]
        if self.links_supporting >= 2:
            ev.append("link_drop")
        if now - self.last_hit_ts > 0.5:
            ev.append("coasting")
        return ev


class RTITracker:
    def __init__(self):
        self.mac_to_node: dict[int, int] = {}          # local_mac(u64) -> node_id
        self.link_dir: dict[tuple[int, int], tuple[float, float]] = {}  # (obs,peer)->(rssi,ts)
        self.link_hist: dict[tuple[int, int], deque] = {}  # undirected link -> RSSI history
        self.baseline: dict[tuple[int, int], float] = {}  # undirected link -> clear rssi
        self.node_pos: dict[int, tuple[float, float]] = {}  # node_id -> (x,z)
        self._solver: RTISolver | None = None
        self._solver_links: list[tuple[int, int]] = []  # undirected link keys, solver order
        self._node_index: dict[int, int] = {}
        self._layout_sig = None
        # Tracked blobs (candidates + confirmed), see _Blob / the persistence gate.
        self._blobs: list[_Blob] = []

    # --- ingest ------------------------------------------------------------
    def observe(self, observer_node: int, local_mac: int,
                peer_links: list[tuple[int, int]], now: float | None = None) -> None:
        """One link packet: this board (observer_node / local_mac) heard these
        peers at these RSSIs."""
        now = now or time.time()
        if local_mac:
            self.mac_to_node[int(local_mac)] = int(observer_node)
        for peer_mac, rssi in peer_links:
            peer_node = self.mac_to_node.get(int(peer_mac))
            if peer_node is None or peer_node == observer_node:
                continue  # don't know that board's id yet (learns within a cycle)
            self.link_dir[(int(observer_node), int(peer_node))] = (float(rssi), now)

    def _undirected(self, max_age: float = 4.0) -> dict[tuple[int, int], float]:
        """Fresh undirected link RSSI = mean of whichever directions we have."""
        now = time.time()
        acc: dict[tuple[int, int], list[float]] = {}
        for (a, b), (rssi, ts) in self.link_dir.items():
            if now - ts > max_age:
                continue
            acc.setdefault(tuple(sorted((a, b))), []).append(rssi)
        return {k: sum(v) / len(v) for k, v in acc.items()}

    def update(self) -> None:
        """Per-link continuous self-calibration — NO empty-room needed.

        Push each link's current RSSI into its rolling history and set its
        baseline to the HIGH percentile (the link's unobstructed level, seen in
        its own quiet moments). Works with the house never empty and a dog
        roaming: each link calibrates independently from when nothing crosses
        IT. A body crossing a link drops it below this baseline → that's the
        signal RTI images."""
        for k, r in self._undirected().items():
            h = self.link_hist.get(k)
            if h is None:
                h = self.link_hist[k] = deque(maxlen=_HIST_LEN)
            h.append(r)
            if len(h) >= 3:
                self.baseline[k] = float(np.percentile(h, _BASE_PCT))

    # --- layout / solving --------------------------------------------------
    def set_layout(self, node_pos: dict[int, tuple[float, float]], bounds, res=0.3) -> None:
        """(Re)build the RTI solver from the boards' placed positions + the links
        we have a baseline for. Cheap to call each tick; only rebuilds on change."""
        self.node_pos = {int(k): (float(v[0]), float(v[1])) for k, v in node_pos.items()}
        # Build the solver from every link we've SEEN (live or baselined), not
        # just baselined ones — so triangulation is structurally ready the moment
        # the boards hear each other; the baseline then fills in per link.
        seen = set(self._undirected().keys()) | set(self.baseline.keys())
        links = sorted(k for k in seen
                       if k[0] in self.node_pos and k[1] in self.node_pos)
        sig = (tuple(sorted(self.node_pos.items())), tuple(links), bounds)
        if sig == self._layout_sig:
            return
        self._layout_sig = sig
        if len(self.node_pos) < 2 or len(links) < 1:
            self._solver = None
            return
        node_ids = sorted(self.node_pos.keys())
        self._node_index = {nid: i for i, nid in enumerate(node_ids)}
        node_xy = [self.node_pos[nid] for nid in node_ids]
        link_idx = [(self._node_index[a], self._node_index[b]) for (a, b) in links]
        self._solver_links = links
        self._solver = RTISolver(node_xy, link_idx, bounds, res=res)

    def _hist_fill(self) -> float:
        """0..1 — how filled the solver links' histories are (calibration %)."""
        if not self._solver_links:
            return 0.0
        fills = [min(1.0, len(self.link_hist.get(k, ())) / _MIN_HIST)
                 for k in self._solver_links]
        return sum(fills) / len(fills) if fills else 0.0

    def calibrated(self) -> bool:
        """Calibrated once every solver link has enough history to know its
        clear level — reached in ~10–20 s of any normal activity, no step-out."""
        return bool(self._solver_links) and all(
            len(self.link_hist.get(k, ())) >= _MIN_HIST for k in self._solver_links
        )

    def ready(self) -> bool:
        return self._solver is not None and self.calibrated()

    def link_deltas(self) -> list[float]:
        """Per-solver-link RSSI DROP below its own learned clear level. Positive
        = something is blocking that link right now. 0.0 when we have no reading
        or no baseline for a link, so a missing board can never fake a drop."""
        cur = self._undirected()
        deltas = []
        for k in self._solver_links:
            base = self.baseline.get(k)
            now_rssi = cur.get(k)
            deltas.append(
                (base - now_rssi) if (base is not None and now_rssi is not None) else 0.0
            )
        return deltas

    def locate_blobs(self, max_people: int = 1, now: float | None = None) -> list[dict]:
        """Multi-target extraction with the persistence gate. THE anti-phantom path.

        Returns one dict per REPORTED person::

            {x, z, confidence, age_s, evidence: [...], is_estimate: True,
             hits, links_supporting, snr}

        A peak only becomes a reported blob after surviving ``_PERSIST_K``
        consecutive solves within ``_PERSIST_RADIUS_M``; a confirmed blob that
        loses image support coasts (Kalman-held, confidence decaying) for
        ``_BLOB_TTL_S`` rather than vanishing.

        HARDWARE REALITY — read before trusting >1:
          * 3 boards (3 links) image ONE mover to roughly ±1 m. They physically
            cannot separate two bodies; asking for 2 here with 3 boards will at
            best give you one real person and one smear, which is why the
            caller-side default is 1.
          * Trustworthy 2+ separation wants **4-6+ boards (≥6 links,
            ``MULTI_PERSON_MIN_LINKS``) spread around the room**, not clustered
            on one wall — the links must actually cross each other for the
            intersections to be distinct.
          * Still people fade from RTI by design (their blocked link is absorbed
            into that link's own clear-level baseline). RTI counts MOVERS; the
            breathing-lock path in ``people.py`` counts still people.
        """
        now = now or time.time()
        if self._solver is None:
            self._blobs.clear()
            return []
        want = max(1, min(int(max_people), MAX_TRACKED_BLOBS))
        if want > 1 and len(self._solver_links) < MULTI_PERSON_MIN_LINKS:
            # Not enough independent links for the image to resolve two bodies.
            # Degrade to single-target rather than manufacture a second person.
            log.debug(
                "RTI multi-person requested (%d) with only %d links — need %d; "
                "imaging a single target instead",
                want, len(self._solver_links), MULTI_PERSON_MIN_LINKS,
            )
            want = 1
        peaks = self._solver.locate_peaks(self.link_deltas(), max_people=want)

        # --- nearest-neighbour association (greedy, closest pair first) ------
        unmatched = list(range(len(peaks)))
        for blob in self._blobs:
            radius = _ASSOC_RADIUS_M if blob.confirmed else _PERSIST_RADIUS_M
            best_i, best_d = None, radius
            for i in unmatched:
                d = float(np.hypot(peaks[i].x - blob.x, peaks[i].z - blob.z))
                if d < best_d:
                    best_i, best_d = i, d
            if best_i is None:
                blob.miss()
            else:
                blob.hit(peaks[best_i], now)
                unmatched.remove(best_i)
        # Peaks that matched nothing start a NEW candidate (hits = 1 → not
        # reported until it survives _PERSIST_K solves).
        for i in unmatched:
            if len(self._blobs) < MAX_TRACKED_BLOBS:
                self._blobs.append(_Blob(peaks[i], now))

        # --- retire ---------------------------------------------------------
        kept: list[_Blob] = []
        for blob in self._blobs:
            if blob.confirmed:
                if now - blob.last_hit_ts <= _BLOB_TTL_S:
                    kept.append(blob)
            elif blob.misses < _CANDIDATE_MISS_LIMIT:
                kept.append(blob)
        self._blobs = kept

        out = [
            {
                "x": round(float(b.x), 2),
                "z": round(float(b.z), 2),
                "confidence": b.confidence(now),
                "age_s": round(now - b.first_ts, 1),
                "evidence": b.evidence(now),
                "is_estimate": True,
                "hits": b.hits,
                "links_supporting": b.links_supporting,
                "snr": b.snr,
                "focus": b.focus,
            }
            for b in self._blobs if b.confirmed
        ]
        out.sort(key=lambda d: -d["confidence"])
        return out[:want]

    def locate(self, max_people: int = 1):
        """Backwards-compatible tuple form: [(x, z, strength), ...].

        Now routed through the persistence-gated blob tracker, so this is
        strictly safer than the old direct peak-pick it replaces (which reported
        raw single-frame maxima). ``strength`` is the blob's confidence.
        """
        return [
            (b["x"], b["z"], b["confidence"])
            for b in self.locate_blobs(max_people=max_people)
        ]

    def estimate_geometry(self) -> dict:
        """Estimate relative node layout from live link RSSI using classical MDS.

        RSSI gives relative distance, not an absolute tape-measure range, so we
        convert RSSI to monotonic pseudo-distance, run MDS, then Procrustes-align
        and scale the result to the user's current House placement. This keeps
        semantic orientation (Kitchen/Living/Table labels) while fixing badly
        stretched or collapsed geometry from the boards' own radio links.
        """
        links = self._undirected(max_age=10.0)
        node_ids = sorted(self.node_pos)
        if len(node_ids) < 3 or len(links) < 3:
            return {"ok": False, "reason": "Need 3 boards and 3 live links for self-positioning."}
        idx = {nid: i for i, nid in enumerate(node_ids)}
        n = len(node_ids)
        D = np.zeros((n, n), dtype=float)
        have = np.zeros((n, n), dtype=bool)
        for (a, b), rssi in links.items():
            if a not in idx or b not in idx:
                continue
            # Log-distance path-loss model without claiming absolute accuracy.
            # More negative RSSI -> larger distance. Clamp to avoid wild outliers.
            pseudo = float(np.clip(10 ** ((-45.0 - float(rssi)) / 28.0), 0.5, 12.0))
            ia, ib = idx[a], idx[b]
            D[ia, ib] = D[ib, ia] = pseudo
            have[ia, ib] = have[ib, ia] = True
        if not np.all(have | np.eye(n, dtype=bool)):
            return {"ok": False, "reason": "The board link graph is incomplete."}

        # Classical MDS from pairwise distances.
        D2 = D ** 2
        J = np.eye(n) - np.ones((n, n)) / n
        B = -0.5 * J @ D2 @ J
        vals, vecs = np.linalg.eigh(B)
        order = np.argsort(vals)[::-1]
        vals = vals[order[:2]]
        vecs = vecs[:, order[:2]]
        vals = np.maximum(vals, 0.0)
        raw = vecs * np.sqrt(vals)
        if raw.shape[1] < 2 or float(np.max(np.linalg.norm(raw, axis=1))) <= 1e-6:
            return {"ok": False, "reason": "RSSI geometry was degenerate."}

        current = np.asarray([self.node_pos[nid] for nid in node_ids], dtype=float)
        cur_c = current.mean(axis=0)
        raw_c = raw.mean(axis=0)
        X = raw - raw_c
        Y = current - cur_c
        # Scale to the current layout's median pairwise distance, then rotate by
        # Kabsch so labels stay near their known rooms.
        raw_d = []
        cur_d = []
        for i in range(n):
            for j in range(i + 1, n):
                raw_d.append(float(np.linalg.norm(raw[i] - raw[j])))
                cur_d.append(float(np.linalg.norm(current[i] - current[j])))
        scale = (np.median(cur_d) / max(np.median(raw_d), 1e-6)) if raw_d else 1.0
        X *= float(scale)
        U, _S, Vt = np.linalg.svd(X.T @ Y)
        R = U @ Vt
        fitted = X @ R + cur_c
        positions = {
            nid: [round(float(fitted[i, 0]), 2), round(float(fitted[i, 1]), 2)]
            for i, nid in enumerate(node_ids)
        }
        return {
            "ok": True,
            "nodes": node_ids,
            "positions": positions,
            "links": {f"{a}-{b}": round(float(r), 1) for (a, b), r in sorted(links.items())},
        }

    def status(self) -> dict:
        # Count DISTINCT boards (node ids), not raw MAC entries — a stray/garbage
        # MAC can never inflate this into "1908 boards" again.
        nodes = len(set(self.mac_to_node.values()))
        links = len(self._undirected())
        cal_pct = round(100 * self._hist_fill())
        if nodes < 2 or links < 1:
            state, msg = "waiting", "Waiting for the boards to hear each other…"
        elif self._solver is None:
            state, msg = "waiting", "Place your boards in the House view so I know where they are."
        elif not self.calibrated():
            state = "learning"
            msg = (f"Calibrating automatically… {cal_pct}% — no need to leave; "
                   f"I learn each link's clear level on my own (just give it a few seconds).")
        else:
            state = "live"
            msg = f"Live — triangulating from {links} links across {nodes} boards."
        return {
            "state": state,                 # waiting | learning | live
            "message": msg,                 # human-readable, for the UI
            "nodes_known": nodes,
            "links_live": links,
            "links_baselined": len(self.baseline),
            "calibration_pct": cal_pct,
            "solver_ready": self._solver is not None,
            # Blob tracker: candidates are peaks still serving the persistence
            # gate; only "confirmed" ones are ever reported as people.
            "blobs_tracked": len(self._blobs),
            "blobs_confirmed": sum(1 for b in self._blobs if b.confirmed),
            # Multi-person is only honest above this many links (≥4-6 boards).
            "multi_person_capable": len(self._solver_links) >= MULTI_PERSON_MIN_LINKS,
            "links_for_multi_person": MULTI_PERSON_MIN_LINKS,
        }
