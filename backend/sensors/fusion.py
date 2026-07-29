"""Camera ↔ WiFi fusion engine.

Phase 1 scope (this file): the seam + the camera-blind-room presence emission.
A single app-level FusionEngine reads the latest per-node sensor scene and emits
a synthetic ``PersonObject`` (``source="wifi"``) at the centroid of any occupied
room that no camera currently covers — so WiFi-only presence shows up as an
avatar/blob in the 3D house and rides the existing person stream unchanged.

Phases 2-3 extend this same object with: camera→WiFi identity handoff, gait
enrollment while a camera confirms identity, multi-person separation across the
3-node mesh, and occupancy persistence when cameras are off. Those hooks are
marked TODO so the architecture is visible now.
"""
from __future__ import annotations

import logging
import time
import zlib

from ..schemas import (
    CameraAnchor,
    CameraInfo,
    FrameMsg,
    PersonObject,
)
from ..world import WorldStore
from ..websocket.hub import WebSocketHub
from .localize import NodeSense, PersonEstimate, estimate_people
from .people import activity_label
from .gait import featurize
from .kalman import KalmanCV2D

log = logging.getLogger("aegis.sensors.fusion")

# Synthetic WiFi tracks live in a reserved high id range so they never collide
# with real per-camera track ids.
WIFI_TRACK_BASE = 900_000
# Track ids must be STABLE across process restarts, so a reconnecting UI (and
# anything that persists a track id) keeps referring to the same person. Python's
# built-in hash() is salted per process, so it is NOT usable here — crc32 is.
_TRACK_ID_SPACE = 100_000

# Per-node signal weights are EMA'd over time so the weighted centroid doesn't
# lurch when one board's presence_score spikes for a single packet.
_WEIGHT_ALPHA = 0.25
_TRACK_TTL_S = 4.0
# How long a WiFi track keeps carrying a camera-confirmed identity with NO fresh
# camera re-confirmation. This is what lets "Alec" stay Alec as he walks into a
# camera-blind room — but after this long with no camera backing it, we revert
# to "unknown" so a stale identity can't mislabel whoever's there now.
_IDENTITY_CONFIRM_TTL_S = 180.0
_HUMAN_BREATH_MIN = 6.0
_HUMAN_BREATH_MAX = 24.0


def _human_vital_locked(scene: dict) -> bool:
    for snap in scene.values():
        br = snap.get("breathing_bpm")
        if br is None:
            continue
        try:
            if _HUMAN_BREATH_MIN <= float(br) <= _HUMAN_BREATH_MAX:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _activity_for(est: PersonEstimate) -> str:
    label = f"{est.room} {est.zone}"
    return activity_label(label, est.motion, est.breathing_bpm, est.heart_bpm, est.kind)


def _stable_track_id(key: str) -> int:
    """Deterministic track id for a WiFi track key.

    Uses crc32, NOT ``hash()``: Python salts str hashing per process (PYTHONHASH
    SEED), so the previous ``hash(tkey)`` gave a DIFFERENT track id for the same
    person after every restart. Anything holding a track id across a restart —
    the UI's person map, saved events — silently pointed at a stranger.
    """
    return WIFI_TRACK_BASE + (zlib.crc32(key.encode("utf-8")) % _TRACK_ID_SPACE)


class FusionEngine:
    """Merges camera persons with WiFi presence into one person stream.

    Phase 3 — camera↔WiFi identity handoff. When a camera identifies a person
    in a zone, we remember "this zone currently holds <person>". If that person
    then moves into a camera-blind spot but a WiFi node there still senses
    presence, we carry their identity onto the WiFi presence — so the camera
    "hands off" to WiFi and you keep tracking the same person room-to-room,
    through walls, with no camera. Identities expire quickly so a stale handoff
    never mislabels a new person.
    """

    HANDOFF_TTL_S = 25.0  # how long a camera identity stays usable for handoff

    def __init__(self, state, store: WorldStore, hub: WebSocketHub):
        self.state = state
        self.store = store
        self.hub = hub
        # zone_id -> (person_id, name, status, ts) last seen by a camera there.
        self._zone_identity: dict[str, tuple] = {}
        # Smoothed WiFi track positions, keyed by floor: {x, z, floor, ts}.
        self._tracks: dict[str, dict] = {}
        # Per-track constant-velocity Kalman filter (the steady-dot smoother).
        self._kf: dict[str, KalmanCV2D] = {}
        # Per-node signal-weight EMA, so a single noisy packet can't lurch the
        # estimate. Keyed by node_id.
        self._node_w: dict[str, float] = {}
        # Per-node EMPTY baseline of presence_score — each board's "nobody here"
        # level. Weighting by score-above-baseline (RELATIVE disturbance) makes
        # the board you're physically next to win, instead of whichever board is
        # intrinsically loudest or catches the most multipath.
        self._node_base: dict[str, float] = {}
        # Track-level identity: which person each floor's WiFi track currently
        # IS, bound when a camera confirms them and carried as they move. Keyed
        # by the same stable floor key as _tracks: {pid, name, status, ts}.
        self._track_identity: dict[str, dict] = {}

    def _camera_zones_now(self) -> set[str]:
        """Zones where a camera is CURRENTLY seeing a person (right now), and
        refresh the per-zone identity memory used for handoff."""
        now = time.time()
        active: set[str] = set()
        scene = getattr(self.state, "latest_scene", {}) or {}
        for p in scene.get("persons", []) or []:
            zone = p.get("zone") or ""
            if not zone:
                continue
            active.add(zone)
            pid = p.get("person_id")
            if pid:  # remember a real identity for handoff
                self._zone_identity[zone] = (
                    pid, p.get("name", "PERSON"), p.get("status", "known"), now,
                )
        return active

    def _handoff_identity(self, zone_id: str):
        """Return (person_id, name, status) if a camera recently identified
        someone in this zone and the memory is still fresh; else None."""
        ent = self._zone_identity.get(zone_id)
        if not ent:
            return None
        pid, name, status, ts = ent
        if time.time() - ts > self.HANDOFF_TTL_S:
            self._zone_identity.pop(zone_id, None)
            return None
        return pid, name, status

    def _resolve_identity(self, est: PersonEstimate, now: float, key: str):
        """Decide who this WiFi track IS, binding camera-confirmed identity to
        the moving track and carrying it into camera-blind rooms.

        Returns (person_id, name, status, source, confidence).
          • A camera seeing a known person in this person's area → bind/refresh
            the identity to the track (high confidence, source "fused").
          • No camera right now but the track was confirmed recently → KEEP the
            identity, confidence decaying with age, so it follows them through
            blind rooms — until _IDENTITY_CONFIRM_TTL_S passes, then unknown.
          • Otherwise → an UNKNOWN presence (feeds intruder logic in Phase C).
        """
        gait = getattr(self.state, "gait_store", None)
        motion_scalar = 0.5 if est.motion == "active" else (
            0.12 if est.motion == "still" else 0.0
        )
        ident = self._handoff_identity(est.zone)
        if not ident:
            for n in est.contributors:
                ident = self._handoff_identity(n.zone)
                if ident:
                    break
        if ident:
            pid, name, status = ident
            self._track_identity[key] = {
                "pid": pid, "name": name, "status": status, "ts": now,
            }
            # Camera ground-truth → fold this moment into the person's WiFi gait
            # signature (builds enrollment data for camera-free ID later).
            if gait and pid:
                try:
                    gait.enroll(
                        pid, name,
                        featurize(est.breathing_bpm, est.heart_bpm, motion_scalar),
                    )
                except Exception as e:  # noqa: BLE001
                    # Enrollment is a background nicety; a failure must never
                    # break the person stream, but it must be visible or the
                    # gait store silently stops learning.
                    log.warning("gait enroll failed for person %s: %s", pid, e)
            return pid, name, status, "fused", 0.9
        prev = self._track_identity.get(key)
        if prev and (now - prev["ts"]) < _IDENTITY_CONFIRM_TTL_S:
            age = now - prev["ts"]
            conf = max(0.5, 0.9 - 0.4 * (age / _IDENTITY_CONFIRM_TTL_S))
            return prev["pid"], prev["name"], prev["status"], "fused", round(conf, 2)
        # WiFi-alone gait assist (opt-in, low confidence, never alert-grade).
        if gait is not None:
            try:
                from ..runtime import get_runtime

                if getattr(get_runtime(), "wifi_gait_id_enabled", False):
                    m = gait.match(
                        featurize(est.breathing_bpm, est.heart_bpm, motion_scalar)
                    )
                    if m:
                        pid, name, conf = m
                        return pid, name, "known", "wifi", conf
            except Exception as e:  # noqa: BLE001
                # Falling through leaves the person UNKNOWN, which is the safe
                # answer — but a persistently broken matcher would silently
                # disable opt-in WiFi identification, so say so.
                log.warning("wifi gait match failed: %s", e)
        return None, "PRESENCE", "unknown", "wifi", est.confidence

    def _floor_y(self, cfg, floor: int) -> float:
        for f in cfg.floors:
            if f.idx == floor:
                return f.y_min + 1.0
        return 1.0

    def _smooth_position(self, est: PersonEstimate, now: float, key: str) -> tuple[float, float]:
        """Constant-velocity Kalman filter per track → a physical, steady dot.

        Low process noise while STILL (a seated person holds rock-steady, no
        drift or room-jumping); higher while MOVING (tracks smoothly). This
        replaces the ad-hoc EMA+deadband with a principled filter (the research's
        #1 steadiness recommendation)."""
        kf = self._kf.get(key)
        if kf is None:
            kf = self._kf[key] = KalmanCV2D()
        moving = est.motion == "active"
        sx, sz = kf.update(est.x, est.z, now, moving)
        self._tracks[key] = {"x": sx, "z": sz, "floor": est.floor, "ts": now}
        return sx, sz

    @staticmethod
    def _rti_max_people(rt) -> int:
        """How many RTI blobs the user has opted into. Default 1 = the historic,
        phantom-free behaviour. The tracker refuses to multi-target anyway when
        there aren't enough links, so a mis-set value can't invent people."""
        try:
            return max(1, int(getattr(rt, "wifi_rti_max_people", 1) or 1))
        except (TypeError, ValueError):
            return 1

    def _rti_estimates(self, cfg, scene, rt, now):
        """Feed the RTI tracker (baseline + layout) and, when enabled + ready,
        return person PersonEstimates triangulated from board-to-board link
        drops. Returns None when RTI is inactive (→ use the energy localizer),
        or a list (possibly empty) when RTI is driving."""
        tracker = getattr(self.state, "rti_tracker", None)
        if tracker is None:
            return None
        node_pos: dict[int, tuple[float, float]] = {}
        floor0 = 0
        for s in cfg.sensors:
            if getattr(s, "firmware", "") == "ruview" and getattr(s, "ruview_node_id", 0):
                p = s.world_position
                node_pos[int(s.ruview_node_id)] = (float(p[0]), float(p[2]))
                floor0 = s.floor
        if len(node_pos) >= 2:
            xs = [p[0] for p in node_pos.values()]
            zs = [p[1] for p in node_pos.values()]
            tracker.set_layout(node_pos, (min(xs) - 3, max(xs) + 3, min(zs) - 3, max(zs) + 3))
        # Continuous per-link self-calibration — no empty-room required.
        tracker.update()
        if not getattr(rt, "wifi_rti_enabled", False) or not tracker.ready():
            return None
        if _human_vital_locked(scene):
            # A current human breathing lock is stronger evidence than an RTI
            # motion blob. This keeps a seated person anchored to the table while
            # a dog crosses links elsewhere; RTI takes over again when the human
            # starts walking and the still-vitals lock disappears.
            return None
        # Persistence-gated blobs. Every one of these has already survived
        # _PERSIST_K consecutive solves — a single-frame spike never gets here.
        blobs = tracker.locate_blobs(max_people=self._rti_max_people(rt), now=now)
        if not blobs:
            # RTI sees no confirmed disturbance right now (e.g. someone sitting
            # perfectly still — their blocked link adapted into the baseline).
            # Fall back to the energy/vitals localizer so a still person still
            # shows; RTI takes over the instant there's movement to image.
            # HYBRID = best of both.
            return None
        ests = []
        for i, b in enumerate(blobs):
            ests.append(PersonEstimate(
                x=b["x"], z=b["z"], floor=floor0, occupancy=1, node_ids=[],
                # Blob identity is positional, so key by rank: the blob list is
                # confidence-sorted and the tracker keeps blobs across ticks, so
                # rank 0 stays rank 0 for a persisting person.
                dominant_node=f"rti{i}", room="", zone="", motion="active",
                breathing_bpm=None, heart_bpm=None,
                confidence=float(b["confidence"]), kind="person",
                contributors=[], evidence=list(b["evidence"]),
            ))
        return ests

    # Extra RTI people must be this confident and this far from every already-
    # counted person before we will add them. Both are deliberately strict: the
    # counting path is the trusted one, RTI only ADDS someone it is sure about.
    _RTI_EXTRA_MIN_CONF = 0.60
    _RTI_EXTRA_MIN_SEP_M = 2.5

    def _rti_supplement(self, have: list[PersonEstimate], rti, rt) -> list[PersonEstimate]:
        """Extra people RTI is confident about that the count path didn't find.

        Returns [] unless the user opted into multi-person RTI. This is the ONLY
        place a person can be added on RTI evidence alone, and it is fenced by:
        the persistence gate (upstream), a confidence floor, a separation floor
        from every existing person, and the overall max_people cap.
        """
        want = self._rti_max_people(rt)
        if want <= 1 or not rti:
            return []
        room = max(0, want - len(have))
        if room <= 0:
            return []
        extra: list[PersonEstimate] = []
        for est in rti:
            if len(extra) >= room:
                break
            if est.confidence < self._RTI_EXTRA_MIN_CONF:
                continue
            too_close = any(
                e.floor == est.floor
                and ((e.x - est.x) ** 2 + (e.z - est.z) ** 2) < self._RTI_EXTRA_MIN_SEP_M ** 2
                for e in list(have) + extra
            )
            if too_close:
                continue
            extra.append(est)
        if extra:
            log.info(
                "RTI added %d person(s) the breathing-lock count did not see "
                "(confidences %s)", len(extra), [e.confidence for e in extra],
            )
        return extra

    async def tick(self) -> None:
        """Estimate WHERE people are from all sensing nodes (multi-node
        localization) and emit smoothed person tracks, carrying camera-confirmed
        identity onto the nearest WiFi track for room-to-room tracking."""
        from ..runtime import get_runtime

        rt = get_runtime()
        if not getattr(rt, "sensor_fusion_enabled", True):
            return
        scene = getattr(self.state, "latest_sensor_scene", {}) or {}
        cfg = self.store.get()
        cam_active = self._camera_zones_now()  # always refresh handoff memory
        now = time.time()

        # If board-to-board RTI is active + ready, it triangulates position from
        # disturbed links — use those people and skip the energy localizer.
        rti = self._rti_estimates(cfg, scene, rt, now)

        # Build the set of nodes currently sensing presence, each with its PLACED
        # world position + a signal-strength weight. This is the input to the
        # energy-weighted localizer (works with 1..N nodes, no triangle needed).
        sensing: list[NodeSense] = []
        present_ids = set()
        for node_id, snap in scene.items():
            if not snap.get("present"):
                continue
            present_ids.add(node_id)
            pos = snap.get("world_pos", [0.0, 1.0, 0.0])
            # RELATIVE disturbance: how far this board's score is above its OWN
            # learned empty level. Track that empty baseline per node (adapt down
            # fast toward quiet, up only glacially so a present body can't raise
            # it). The board with the biggest relative jump is the closest one.
            score = float(snap.get("presence_score", 1.0))
            base = self._node_base.get(node_id, score)
            base = (0.7 * base + 0.3 * score) if score < base else (0.997 * base + 0.003 * score)
            self._node_base[node_id] = base
            rel = max(0.0, score - base)
            me = float(snap.get("motion_energy", 0.0))
            raw_w = max(0.03, rel + 0.5 * me)
            prev_w = self._node_w.get(node_id, raw_w)
            sm_w = (1 - _WEIGHT_ALPHA) * prev_w + _WEIGHT_ALPHA * raw_w
            self._node_w[node_id] = sm_w
            sensing.append(
                NodeSense(
                    node_id=node_id,
                    x=float(pos[0]),
                    z=float(pos[2]),
                    floor=int(snap.get("floor", 0)),
                    weight=sm_w,
                    radius=4.0,
                    occupancy=int(snap.get("occupancy", 1) or 1),
                    room=snap.get("room", "") or "",
                    zone=snap.get("zone", "") or "",
                    motion=snap.get("motion", "still") or "still",
                    breathing_bpm=snap.get("breathing_bpm"),
                    heart_bpm=snap.get("heart_bpm"),
                )
            )

        # COUNT-DRIVEN path (primary): the RoomPeopleFusion already decided HOW
        # MANY people there are (distinct heartbeats, dedup'd across boards) and
        # WHERE each one is (assigned room). We emit one figure per counted
        # person from those tracks — so 1 person shows as 1 and genuine multiple
        # people show as multiple, without per-board through-wall phantoms.
        rp = getattr(self.state, "room_people", None)
        rp_tracks = rp.get("tracks") if isinstance(rp, dict) else None
        track_mode = rp_tracks is not None
        if track_mode:
            estimates = [
                PersonEstimate(
                    x=float(t["x"]), z=float(t["z"]), floor=int(t["floor"]),
                    occupancy=1, node_ids=[], dominant_node=str(t["key"]),
                    room=t.get("room", "") or "", zone=t.get("room", "") or "",
                    motion=t.get("motion", "still") or "still",
                    breathing_bpm=t.get("breathing_bpm"), heart_bpm=t.get("heart_bpm"),
                    confidence=float(t.get("confidence", 0.5)),
                    kind=t.get("kind", "person"), contributors=[],
                    evidence=list(t.get("evidence") or []),
                    is_mock=bool(t.get("is_mock")),
                )
                for t in rp_tracks
            ]
            # NOTE: we deliberately do NOT override position with RTI here. RTI's
            # per-link triangulation is too jumpy on 3 boards and made a STILL
            # person's figure teleport around the house. The person is pinned to
            # the room they're actually in (sticky dominant-room), which is steady
            # and is all the user wants ("which room", not exact XY).
            #
            # OPT-IN multi-person supplement: with enough boards, RTI can see a
            # SECOND mover the breathing-lock count misses (a walking person
            # produces no respiration lock). Only runs when the user raised
            # wifi_rti_max_people above 1, and each extra blob must be
            # persistence-confirmed, confident, and well separated from every
            # person we already have — otherwise it is dropped. A false person is
            # worse than a missed one.
            estimates.extend(self._rti_supplement(estimates, rti, rt))
        else:
            # Fallback (no count data yet): RTI when active, else the
            # energy-weighted / vitals-anchored localizer (one per floor).
            estimates = rti if rti is not None else estimate_people(sensing)
        # Drop stale tracks so the avatar disappears shortly after you leave.
        # When a track dies, also forget its bound identity — the next person on
        # that floor must be re-identified, never inherit the last person's name.
        for k in [k for k, v in self._tracks.items() if now - v["ts"] > _TRACK_TTL_S]:
            self._tracks.pop(k, None)
            self._track_identity.pop(k, None)
            self._kf.pop(k, None)
        if not estimates:
            return

        # Stable per-person track key: when a floor holds ONE person, key by
        # floor (stable even as the dominant sensor flips). When it holds several
        # (vitals-separated people), key by the person's anchor node so each has
        # its own continuous track.
        floor_counts: dict[int, int] = {}
        for e in estimates:
            floor_counts[e.floor] = floor_counts.get(e.floor, 0) + 1

        persons: list[PersonObject] = []
        for est in estimates:
            # If a camera is ACTIVELY watching this zone, its avatar already
            # represents the person — don't double-draw.
            if est.zone and est.zone in cam_active:
                continue
            # Count-driven tracks already carry a stable per-person key in
            # dominant_node ("f0:living room#0"); the fallback localizer keys by
            # floor (one person) or floor+node (vitals-separated).
            if track_mode:
                tkey = est.dominant_node
            else:
                tkey = (
                    f"floor{est.floor}" if floor_counts.get(est.floor, 1) <= 1
                    else f"floor{est.floor}:{est.dominant_node}"
                )
            sx, sz = self._smooth_position(est, now, tkey)
            fy = self._floor_y(cfg, est.floor)
            activity = _activity_for(est)
            # Who is this? Camera-confirmed identity bound to the moving track,
            # carried into camera-blind rooms; else an unknown presence.
            pid, name, status, source, conf = self._resolve_identity(est, now, tkey)
            # A pet (by vital signature) is labelled as such and never carries a
            # person identity — so it can't become a phantom intruder.
            if est.kind == "pet":
                pid, name, status, source = None, "PET", "unknown", "wifi"
            # Stable track id derived from the per-person key (crc32, not hash()
            # — see _stable_track_id).
            tid = _stable_track_id(tkey)
            # Which signals support this person. The estimate carries the sensing
            # evidence (breathing / motion / rti / link_drop / vitals); a camera
            # confirmation adds itself so the UI can show WHY it's named.
            evidence = list(est.evidence)
            if source == "fused" and "camera" not in evidence:
                evidence.append("camera")
            persons.append(
                PersonObject(
                    track_id=tid,
                    person_id=pid,
                    name=name,
                    status=status,  # type: ignore[arg-type]
                    bbox=(0.0, 0.0, 0.0, 0.0),
                    world_pos=(sx, fy, sz),
                    zone=est.room or est.zone,
                    floor=est.floor,
                    source=source,  # type: ignore[arg-type]
                    activity=activity,
                    breathing_bpm=est.breathing_bpm,
                    heart_bpm=est.heart_bpm,
                    id_confidence=round(conf, 2),
                    camera_id=f"wifi_{est.dominant_node}",
                    # `confidence` = how sure we are the PERSON is there (the
                    # sensing confidence); `id_confidence` = how sure we are WHO
                    # they are. They were the same number before, which made a
                    # confidently-detected unknown look uncertain.
                    confidence=round(float(est.confidence), 2),
                    kind=est.kind,
                    evidence=evidence,
                    # Every WiFi person is inferred, never directly observed.
                    is_estimate=True,
                    is_mock=bool(est.is_mock),
                )
            )

        if not persons:
            return
        anchor = CameraAnchor(pos=(0.0, 3.0, 0.0), zone="WiFi")
        msg = FrameMsg(
            ts=time.time(),
            camera_id="wifi_fusion",
            frame_seq=0,
            image_url=None,
            persons=persons,
            camera=CameraInfo(camera_id="wifi_fusion", anchor=anchor),
        )
        await self.hub.broadcast("stream", msg)
