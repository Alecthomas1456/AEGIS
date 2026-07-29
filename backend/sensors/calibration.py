"""Self-calibration status — what the WiFi layer still needs, in plain English.

**There is no manual calibration.** The user is never asked to leave the house,
stand still, or press a "calibrate" button. Every model in this layer learns
itself continuously from ordinary life:

  * each BOARD learns its own empty-room presence-score floor from its quiet
    moments (``people.RoomPeopleFusion._learn`` → ``node_maturity()``);
  * each board-to-board LINK learns its own unobstructed RSSI as the high
    percentile of its own recent history (``rti_tracker`` ``_HIST_LEN`` /
    ``_BASE_PCT``), so a link is calibrated even while the house is occupied and
    a dog is wandering around.

This module reports PROGRESS on that automatic learning, and — crucially — a
``blocking`` list of concrete, plain-English statements of what is still missing.
That list is what the UI shows instead of a calibration wizard: "node 3 has not
been heard from in 4 minutes" is actionable; "calibration 62%" is not.

Nothing here is fabricated: every number is a real sample count, a real age, or
a ratio of the two. When something is unknown we say so rather than guessing.
"""
from __future__ import annotations

import time

from .people import _MATURE_CLEAR
from .rti_tracker import _MIN_HIST, MULTI_PERSON_MIN_LINKS

# Both maturity counters are fed once per fusion tick (main._fusion_broadcaster
# sleeps 0.3 s), so this is the rate used to turn "N more samples" into "about M
# more seconds". It is a NOMINAL rate for a human-readable hint only — no
# decision is made from it.
_NOMINAL_TICK_HZ = 3.0
# A node that hasn't produced a sample in this long is treated as not reporting.
# Matches the 12 s liveness window learning_status() already uses.
_NODE_STALE_S = 12.0
# Overall percentage at which we call the layer ready (a couple of late samples
# shouldn't hold "ready" hostage).
_READY_PCT = 95
# A node whose world_position is within this of the origin has never been placed
# in the House view — the default SensorSpec position is [0, 1, 0].
_UNPLACED_RADIUS_M = 0.5


def _human_duration(seconds: float) -> str:
    """'about 40 seconds' / 'about 4 minutes' — never false precision."""
    s = max(0.0, float(seconds))
    if s < 90:
        return f"about {int(round(s / 5.0)) * 5 or 5} seconds"
    minutes = s / 60.0
    if minutes < 60:
        return f"about {int(round(minutes))} minute{'s' if round(minutes) != 1 else ''}"
    hours = minutes / 60.0
    return f"about {hours:.1f} hours"


def _human_age(seconds: float) -> str:
    s = max(0.0, float(seconds))
    if s < 90:
        return f"{int(s)} seconds"
    if s < 3600:
        return f"{int(round(s / 60.0))} minutes"
    return f"{s / 3600.0:.1f} hours"


class CalibrationStatus:
    """Read-only view over the layer's self-calibration state.

    Construct per request — it holds no state of its own, it only reads the live
    objects on the app state.
    """

    def __init__(self, state, cfg=None):
        self.state = state
        if cfg is None:
            store = getattr(state, "world_store", None)
            cfg = store.get() if store is not None else None
        self.cfg = cfg

    # --- pieces ------------------------------------------------------------

    def _sensors(self) -> list:
        return list(getattr(self.cfg, "sensors", []) or []) if self.cfg else []

    def _per_node(self, now: float) -> list[dict]:
        """Per-board baseline maturity. Every board in the world config appears,
        even one that has never reported — that absence IS the finding."""
        fusion = getattr(self.state, "people_fusion", None)
        maturity = fusion.node_maturity() if fusion is not None else {}
        out = []
        for spec in self._sensors():
            m = maturity.get(spec.node_id)
            samples = int(m["samples"]) if m else 0
            last_seen = float(m["last_seen"]) if m else 0.0
            pos = list(getattr(spec, "world_position", [0.0, 1.0, 0.0]))
            placed = (abs(pos[0]) > _UNPLACED_RADIUS_M
                      or abs(pos[2]) > _UNPLACED_RADIUS_M)
            out.append({
                "node_id": spec.node_id,
                "room": spec.room or spec.name or spec.node_id,
                "baseline_samples": samples,
                "needed": _MATURE_CLEAR,
                "mature": samples >= _MATURE_CLEAR,
                "last_seen": last_seen,
                "age_s": round(now - last_seen, 1) if last_seen else None,
                "reporting": bool(last_seen) and (now - last_seen) < _NODE_STALE_S,
                "placed": placed,
                "is_mock": str(getattr(spec, "source", "")).startswith("mocksensor://"),
            })
        return out

    def _per_link(self, tracker) -> list[dict]:
        """Per board-to-board link history depth. ``a``/``b`` are RuView node
        ids (the numeric id the board stamps into its packets)."""
        if tracker is None:
            return []
        links = getattr(tracker, "link_hist", {}) or {}
        out = []
        for (a, b), hist in sorted(links.items()):
            samples = len(hist)
            out.append({
                "a": int(a), "b": int(b),
                "samples": samples,
                "needed": _MIN_HIST,
                "mature": samples >= _MIN_HIST,
            })
        return out

    def _rti(self, tracker, per_link: list[dict], per_node: list[dict]) -> dict:
        placed = [n for n in per_node if n["placed"]]
        geometry_known = len(placed) >= 2
        if not per_node:
            geometry_source = "none"
        elif geometry_known:
            # Positions come from where the user dragged the boards in the House
            # view. RTITracker.estimate_geometry() (classical MDS over link RSSI)
            # can refine them, but it is only applied when explicitly asked for,
            # so we never claim it as the source here.
            geometry_source = "house_placement"
        else:
            geometry_source = "unplaced"
        total = len(per_link)
        mature = sum(1 for l in per_link if l["mature"])
        return {
            "links_mature": mature,
            "links_total": total,
            "geometry_known": geometry_known,
            "geometry_source": geometry_source,
            "nodes_placed": len(placed),
            "solver_ready": bool(getattr(tracker, "_solver", None) is not None)
            if tracker is not None else False,
            # Multi-person separation is only honest above this many links.
            "multi_person_capable": total >= MULTI_PERSON_MIN_LINKS,
            "links_for_multi_person": MULTI_PERSON_MIN_LINKS,
        }

    # --- the readout -------------------------------------------------------

    def snapshot(self, now: float | None = None) -> dict:
        """The readout. ``now`` is injectable so tests can drive the staleness
        and ETA logic on a virtual clock."""
        now = time.time() if now is None else float(now)
        tracker = getattr(self.state, "rti_tracker", None)
        per_node = self._per_node(now)
        per_link = self._per_link(tracker)
        rti = self._rti(tracker, per_link, per_node)

        blocking: list[str] = []
        remaining_s = 0.0

        if not per_node:
            blocking.append(
                "No WiFi sensors have been added yet — connect a board to start sensing."
            )

        # 1. Boards that have gone quiet. This is the single most common real
        #    problem (power, WiFi, board wedged) and the user can act on it.
        for n in per_node:
            if n["age_s"] is None:
                blocking.append(
                    f"{n['room']} has never reported — check that the board is "
                    f"powered and on the same WiFi."
                )
            elif not n["reporting"]:
                blocking.append(
                    f"{n['room']} has not been heard from in {_human_age(n['age_s'])}."
                )

        # 2. Boards still learning their own quiet level.
        for n in per_node:
            if n["reporting"] and not n["mature"]:
                need = max(0, n["needed"] - n["baseline_samples"])
                secs = need / _NOMINAL_TICK_HZ
                remaining_s = max(remaining_s, secs)
                blocking.append(
                    f"{n['room']} needs {_human_duration(secs)} more of ordinary "
                    f"room data ({n['baseline_samples']}/{n['needed']} samples)."
                )

        # 3. Boards not placed in the House view — the layer still counts people
        #    but cannot say WHERE without a position.
        unplaced = [n["room"] for n in per_node if not n["placed"]]
        if unplaced:
            blocking.append(
                "Place " + ", ".join(unplaced) + " in the House view so AEGIS "
                "knows where the board physically is."
            )

        # 4. Board-to-board triangulation, only when the user has it on.
        rti_on = self._rti_enabled()
        if rti_on:
            if rti["links_total"] == 0:
                blocking.append(
                    "The boards have not heard each other yet — triangulation "
                    "needs at least two boards running the link firmware."
                )
            else:
                immature = [l for l in per_link if not l["mature"]]
                if immature:
                    worst = max(l["needed"] - l["samples"] for l in immature)
                    secs = worst / _NOMINAL_TICK_HZ
                    remaining_s = max(remaining_s, secs)
                    blocking.append(
                        f"{len(immature)} of {rti['links_total']} board-to-board "
                        f"links still need {_human_duration(secs)} of link data."
                    )
            if not rti["geometry_known"]:
                blocking.append(
                    "Triangulation needs at least two placed boards before it can "
                    "work out where a disturbance is."
                )

        overall_pct = self._overall_pct(per_node, per_link, rti_on)
        ready = overall_pct >= _READY_PCT and not blocking

        if ready:
            eta_hint = "Calibrated — AEGIS keeps adapting on its own from here."
        elif remaining_s > 0:
            eta_hint = (
                f"{_human_duration(remaining_s)} of normal activity left — "
                "no need to leave the house or stand still."
            )
        elif blocking:
            eta_hint = "Waiting on the items above; nothing to do once they clear."
        else:
            eta_hint = "Waiting for the first sensor readings."

        return {
            "overall_pct": overall_pct,
            "ready": ready,
            "per_link": per_link,
            "per_node": per_node,
            "rti": rti,
            "blocking": blocking,
            "eta_hint": eta_hint,
            # Stated explicitly so no UI ever grows a "calibrate" button.
            "manual_calibration_required": False,
            "ts": now,
        }

    def _rti_enabled(self) -> bool:
        try:
            from ..runtime import get_runtime

            return bool(getattr(get_runtime(), "wifi_rti_enabled", False))
        except Exception as e:  # noqa: BLE001
            # Runtime config unavailable (e.g. a bare unit-test state). Report
            # RTI as off rather than pretending it's calibrating.
            import logging

            logging.getLogger("aegis.sensors.calibration").warning(
                "could not read runtime config, assuming RTI off: %s", e
            )
            return False

    @staticmethod
    def _overall_pct(per_node: list[dict], per_link: list[dict], rti_on: bool) -> int:
        """Mean per-node maturity, blended with per-link maturity when RTI is on.

        A board that isn't reporting counts as 0% — it genuinely contributes
        nothing, and hiding that behind an average of the healthy boards is how a
        readout starts lying.
        """
        if not per_node:
            return 0
        node_fracs = [
            min(1.0, n["baseline_samples"] / max(1, n["needed"]))
            if n["reporting"] else 0.0
            for n in per_node
        ]
        node_pct = sum(node_fracs) / len(node_fracs)
        if not rti_on or not per_link:
            return int(round(100 * node_pct))
        link_fracs = [min(1.0, l["samples"] / max(1, l["needed"])) for l in per_link]
        link_pct = sum(link_fracs) / len(link_fracs)
        # Boards carry the presence/count answer; links only refine position, so
        # they're weighted lower.
        return int(round(100 * (0.7 * node_pct + 0.3 * link_pct)))


def calibration_snapshot(state, cfg=None, now: float | None = None) -> dict:
    """Convenience wrapper for API/MCP callers."""
    return CalibrationStatus(state, cfg).snapshot(now)
