"""Per-camera async pipeline: grabber → worker → identity → emit."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

# Small shared pool for best-effort, off-loop disk writes (full-scene frames).
# These are never on the critical path — they're read later by the capture
# viewer — so writing them on the event loop only added latency to every
# camera frame. Fire-and-forget into a couple of worker threads instead.
_WRITE_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="aegis-imwrite")


def _write_jpeg_async(path: str, img: np.ndarray, quality: int = 75) -> None:
    """Encode + write a JPEG on a background thread (best-effort)."""
    def _job():
        try:
            cv2.imwrite(path, img, [cv2.IMWRITE_JPEG_QUALITY, quality])
        except Exception:  # noqa: BLE001
            pass
    try:
        _WRITE_POOL.submit(_job)
    except Exception:  # noqa: BLE001
        pass

from ..alerts.base import Alerter
from ..config import Settings
from ..persons.matcher import best_match, best_match_gallery
from ..runtime import get_runtime
from ..persons.repository import PersonRepository
from ..schemas import (
    CameraAnchor,
    CameraInfo,
    Clothing,
    EventMsg,
    FrameMsg,
    PersonObject,
)
from ..projection import build_camera_matrix, keypoints_to_world
from ..spatial import (
    DwellTracker,
    LoiteringDetector,
    PathSmoother,
    PerimeterWatcher,
    ProximityDetector,
    floor_for,
    height_from_keypoints_world,
    zone_for,
)
from ..utils.timing import now
from ..websocket.hub import WebSocketHub
from .backend import RawDetection, VisionBackend
from .geometry import pixel_to_world, viewer_distance
from .threat import threat_score

log = logging.getLogger("aegis.pipeline")


def _downscale(img: np.ndarray, max_w: int) -> np.ndarray:
    """Shrink a frame so its width <= max_w (keeps aspect). No-op if smaller."""
    h, w = img.shape[:2]
    if w <= max_w:
        return img
    scale = max_w / float(w)
    return cv2.resize(
        img, (max_w, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA
    )


# Faces blurrier than this (variance-of-Laplacian) are motion-blurred or out
# of focus — fine as last-resort evidence, but never an opportunistic upgrade
# and heavily penalised when choosing the profile's primary photo.
_SHARP_MIN = 45.0


def _sharpness(crop: np.ndarray) -> float:
    """Variance of the Laplacian — a cheap, reliable focus/blur metric.
    Higher = sharper. Returns 0.0 on any failure (treated as 'unknown')."""
    try:
        if crop is None or crop.size == 0:
            return 0.0
        g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
        return float(cv2.Laplacian(g, cv2.CV_64F).var())
    except Exception:  # noqa: BLE001
        return 0.0


# Face quality gates (face_confidence is a 0-1 quality score). Module-level so
# EVERY method can see them — they used to be locals inside _identify_and_build,
# which made _maybe_upgrade_avatar raise `NameError: GOOD_Q` on every confirmed
# face and silently abort identification for that frame (the "it keeps breaking"
# bug). Below MATCH_Q a face is too poor to even attempt recognition; below
# GOOD_Q a face may identify but must never teach / create / upgrade an avatar.
# One appearance sample per person per this many seconds. What matters is
# "what were they wearing on this visit", not a sample every frame.
_APPEARANCE_INTERVAL_S = 45.0

# Non-person object handling. COCO has no firearm class, so `knife`,
# `scissors` and `baseball bat` are the only weapon-adjacent labels that
# exist — this is partial by construction and says so wherever it surfaces.
_WEAPON_LABELS = frozenset({"knife", "scissors", "baseball bat"})
_VEHICLE_LABELS = frozenset({"car", "truck", "bus", "motorcycle"})
# Weapons are held to a higher bar than people: a false "weapon detected" at
# 3am is a genuinely harmful alert, so a weak detection is not worth raising.
_WEAPON_MIN_SCORE = 0.55
_VEHICLE_MIN_SCORE = 0.45
_OBJECT_COOLDOWN_S = 120.0

MATCH_Q = 0.25
GOOD_Q = 0.50

# --- What is allowed to become a person -------------------------------------
# A profile is a claim that AEGIS saw a *specific human it does not know*. It
# may therefore only ever be created from a real, recognisable FACE.
#
# Previously a track with no usable face still minted a profile from whatever
# body crop was lying around, on the theory that evidence of a masked person
# should not be lost. In practice the person detector's false positives — a
# patch of carpet, a wall, a microwave — sailed straight through that path and
# became "people", because nothing downstream ever asked "is this a face?".
# Evidence is still kept: it goes on the incident, which is where it belongs.
#
# A face must clear ALL of these to be worth a profile.
_PROFILE_MIN_QUALITY = 0.34    # detector confidence in the face itself
_PROFILE_MIN_SHARP = 55.0      # variance of Laplacian; a smear is not an identity
_PROFILE_MIN_FACE_PX = 48      # a face smaller than this cannot be re-identified


def _is_profile_worthy(bucket: list[dict]) -> tuple[bool, str]:
    """May these staged captures become a new person?

    Returns (allowed, reason). The reason is logged so a rejected track is
    explainable rather than silently vanishing.
    """
    faces = [b for b in bucket if b.get("kind") == "face" and b.get("emb") is not None]
    if not faces:
        return False, "no face was ever captured for this track"

    best = max(faces, key=lambda b: float(b.get("q", 0.0)))
    if float(best.get("q", 0.0)) < _PROFILE_MIN_QUALITY:
        return False, (
            f"best face scored {best.get('q', 0):.2f}, below the "
            f"{_PROFILE_MIN_QUALITY:.2f} needed to identify someone later"
        )
    # Sharpness of exactly 0 means it was never measured, which is not the same
    # as measured-and-blurry; only reject a real measurement below the floor.
    sharp = float(best.get("sharp", 0.0))
    if 0.0 < sharp < _PROFILE_MIN_SHARP:
        return False, f"best face is too blurred (sharpness {sharp:.0f})"
    return True, "ok"


class CameraSnapshotStore:
    """Holds latest JPEG bytes per camera_id for the /api/snapshots route."""

    def __init__(self):
        self._latest: dict[str, tuple[int, bytes]] = {}

    def put(self, camera_id: str, seq: int, frame_bgr: np.ndarray) -> None:
        ok, buf = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, 70])
        if ok:
            self._latest[camera_id] = (seq, buf.tobytes())

    def get(self, camera_id: str) -> tuple[int, bytes] | None:
        return self._latest.get(camera_id)

    def drop(self, camera_id: str) -> None:
        """Forget a camera's last frame — called when its pipeline stops so a
        stopped camera cannot keep serving a stale snapshot."""
        self._latest.pop(camera_id, None)

    def camera_ids(self) -> list[str]:
        return list(self._latest)


class PerCameraPipeline:
    def __init__(
        self,
        source,
        anchor: dict,
        backend: VisionBackend,
        hub: WebSocketHub,
        repo: PersonRepository,
        alerter: Alerter,
        snapshots: CameraSnapshotStore,
        settings: Settings,
        incidents=None,
        world_store=None,
        clips=None,
    ):
        self.source = source
        self.anchor = anchor
        self.backend = backend
        self.clips = clips
        self.hub = hub
        self.repo = repo
        self.alerter = alerter
        self.snapshots = snapshots
        self.settings = settings
        self.incidents = incidents
        # Appearance recording. Both are optional: the intel layer leans on
        # packages that may not be installed, and a security camera that still
        # records is better than one that refuses to start.
        self._appearance_last: dict[str, float] = {}
        self._object_cooldown: dict[str, float] = {}
        self._intel_store = None
        self._attributes = None
        self._vehicles = None
        try:
            from ..intel import AttributeExtractor, VehicleTracker
            from ..intel.store import IntelStore

            self._attributes = AttributeExtractor()
            self._intel_store = IntelStore.from_repository(repo)
            self._vehicles = VehicleTracker(self._intel_store)
        except ImportError as e:
            log.info("appearance and vehicle recording disabled: %s", e)
        # Track the most recent clip per camera so an alert investigation
        # can be pointed at footage from RIGHT before the event fired.
        self._last_clip_by_cam: dict[str, str] = {}
        self.world_store = world_store

        # Identity caches per track_id (in-memory, reset per process)
        self._track_to_person: dict[int, str] = {}
        # Richer per-track identity state for sticky recognition:
        #   {track_id: {"person_id", "confirmed": bool, "misses": int,
        #               "last_embed": ts}}
        self._track_state: dict[int, dict] = {}
        self._last_seen_track: dict[int, float] = {}
        # Last world_pos per track for velocity/approach computation
        self._last_pos: dict[int, tuple[float, tuple[float, float, float]]] = {}
        # Suppress duplicate alerts per person_id (timestamp of last alert)
        self._alert_cooldown: dict[str, float] = defaultdict(lambda: 0.0)
        # Track which person_ids have already been "announced" via a toast
        # event in this session so we don't spam the UI on every frame.
        self._announced: set[str] = set()

        # --- Phase 2 spatial state (per-camera) ---
        self._dwell = DwellTracker()
        self._loiter = LoiteringDetector(threshold_s=60.0)
        self._perimeter = PerimeterWatcher(cooldown_s=120.0)
        self._proximity = ProximityDetector(radius=1.5, min_group=3)
        self._paths = PathSmoother(maxlen=60)
        self._spatial_cooldown: dict[str, float] = defaultdict(lambda: 0.0)
        # Heatmap write-coalescing: accumulate cell hits, flush every 30s.
        self._heat_acc: dict[tuple[int, int, int], int] = defaultdict(int)
        self._heat_last_flush = 0.0
        self._frame_n = 0
        self._last_motion_clip = 0.0
        # Per-track staged face captures: every detected face is saved
        # immediately to a track-scoped staging folder. When the track is
        # confirmed (known) they migrate to that person; if the track expires
        # unconfirmed they auto-create an unknown profile and migrate. So a
        # fast/masked entry always leaves evidence under a real profile.
        self._staged: dict[int, list[dict]] = defaultdict(list)
        self._last_stage_ts: dict[int, float] = defaultdict(float)
        self._staging_dir = Path(settings.captures_dir) / "_staging"
        self._staging_dir.mkdir(parents=True, exist_ok=True)
        # Best FACE thumbnail seen so far per track — carried on every
        # PersonObject so the Identity panel / avatar always show an actual
        # face, never a stale per-frame body crop or a null.
        self._track_face_url: dict[int, str] = {}
        # First time each person_id was seen this session — used to hold the
        # "face detected" toast until we actually have a face (or time out).
        self._announce_first: dict[str, float] = {}
        # "Better selfie" upgrades for already-known people: throttle + the
        # quality bar a new shot must beat to replace the avatar.
        self._last_upgrade_ts: dict[str, float] = defaultdict(float)
        self._avatar_quality: dict[str, float] = {}
        # Identity gallery cache. Loading EVERY person + EVERY embedding from
        # SQLite on every frame doesn't scale (hundreds of profiles × dozens of
        # embeddings = MBs deserialized 10×/s, saturating the shared DB
        # connection and freezing the camera). The gallery changes rarely, so
        # we snapshot it and refresh on an interval / when we learn something.
        self._gallery_cache: list | None = None
        self._records_cache: list | None = None
        self._gallery_ts: float = 0.0
        self._gallery_dirty: bool = False
        # last_seen only needs to advance occasionally — bumping it on every
        # frame was a needless per-frame DB write per visible person.
        self._last_touch: dict[str, float] = defaultdict(float)
        # Pending bridge: when a track expires unidentified, its captures
        # wait here briefly. If a NEW track in the same cam confirms a known
        # identity within the TTL and the embeddings match softly, those
        # pending captures attribute to that known person instead of becoming
        # a stray UNKNOWN_xxxx profile. (Survives brief track splits.)
        self._pending_archive: list[dict] = []
        # Throttle for the pending-archive sweep (see _expire_tracks).
        self._last_sweep: float = 0.0
        # 3D head model auto-refresh. Fire-and-forget background tasks, one
        # per person at most every FACE_MODEL_COOLDOWN_S; the STRONG reference
        # set is not optional — a bare create_task can be garbage-collected
        # mid-flight, which this codebase has already been bitten by.
        self._face_model_tasks: set[asyncio.Task] = set()
        self._face_model_last: dict[str, float] = defaultdict(float)

    async def run(self) -> None:
        cam_id = self.source.camera_id
        emit_period = 1.0 / max(self.settings.ws_frame_hz, 1.0)
        last_emit = 0.0

        log.info("pipeline start: %s anchor=%s", cam_id, self.anchor)
        async for frame in self.source.frames():
            # Throttle the WHOLE per-frame path to ws_frame_hz FIRST. Webcams
            # hand us frames at ~30 fps but we only need ~10. Everything below
            # — anchor refresh, the 4K→960 downscale, the JPEG encode for the
            # snapshot endpoint, the clip feed, and vision — used to run on
            # every raw frame, doing ~3× the JPEG/CPU work for no benefit and
            # cooking the laptop. Drop the extra frames up front.
            if frame.ts - last_emit < emit_period:
                continue
            last_emit = frame.ts

            # Refresh anchor from the world store so drag-to-place edits in the
            # UI take effect immediately without a backend restart.
            if self.world_store is not None:
                spec = self.world_store.get().camera_for_source(self.source.source)
                if spec is not None:
                    self.anchor = spec.to_anchor()
            anchor_obj = CameraAnchor(**self.anchor)
            cam_info = CameraInfo(
                camera_id=cam_id, anchor=anchor_obj, fov_deg=anchor_obj.fov_deg
            )
            # Downscale once. Real webcams hand us 1080p/4K frames; pushing
            # those through JPEG + the browser next to a large splat/mesh
            # exhausts the tab's GPU memory. ~960px wide is plenty.
            img = _downscale(frame.image, 960)

            # Update snapshot for the JPEG endpoint + feed the rolling clip
            # buffer (clips throttle themselves further, internally).
            self.snapshots.put(cam_id, frame.seq, img)
            if self.clips is not None:
                self.clips.feed(cam_id, frame.ts, img)

            try:
                raws = await self.backend.process(img, cam_id)
            except Exception as e:  # noqa: BLE001
                log.exception("vision error on %s: %s", cam_id, e)
                continue

            # Identity/spatial work must NEVER take the camera down. A bug or a
            # momentarily slow DB op on one frame is logged and skipped so the
            # feed keeps moving instead of freezing the whole pipeline.
            try:
                persons = await self._identify_and_build(raws, img, cam_id, frame.ts)
            except Exception as e:  # noqa: BLE001
                log.exception("identify error on %s: %s", cam_id, e)
                continue

            msg = FrameMsg(
                ts=frame.ts,
                camera_id=cam_id,
                frame_seq=frame.seq,
                image_url=f"/api/snapshots/{cam_id}.jpg",
                persons=persons,
                camera=cam_info,
            )
            await self.hub.broadcast("stream", msg)

    # How long a cached identity gallery stays valid before a refresh. The
    # gallery only changes when a person/embedding is added (rare), so a couple
    # of seconds of staleness is invisible to recognition but turns a
    # per-frame multi-MB DB read into an occasional one.
    _GALLERY_TTL_S = 3.0

    async def _identity_gallery(self, ts: float):
        """Return (records, gallery), reloading from the DB at most every few
        seconds (or immediately after we learn a new face). This keeps the
        per-frame path off the shared DB connection so the camera never
        starves under UI/API load."""
        if (
            self._gallery_cache is None
            or self._records_cache is None
            or self._gallery_dirty
            or (ts - self._gallery_ts) > self._GALLERY_TTL_S
        ):
            self._records_cache = await self.repo.all_persons()
            self._gallery_cache = await self.repo.embedding_gallery()
            self._gallery_ts = ts
            self._gallery_dirty = False
        return self._records_cache, self._gallery_cache

    async def _identify_and_build(
        self,
        raws: list[RawDetection],
        frame_bgr: np.ndarray,
        camera_id: str,
        ts: float,
    ) -> list[PersonObject]:
        h, w = frame_bgr.shape[:2]
        rt = get_runtime()
        thresh = rt.face_match_threshold
        debounce = rt.unknown_debounce
        records, gallery = await self._identity_gallery(ts)
        rec_by_id = {x.id: x for x in records}
        self._expire_tracks(ts)
        out: list[PersonObject] = []
        # Only a clearly STRONG match is allowed to teach the gallery — a
        # borderline match must never fold an embedding in, or one wrong frame
        # snowballs into cross-person contamination.
        STRONG = max(thresh + 0.12, 0.55)
        # MATCH_Q / GOOD_Q are module-level constants (see top of file) so
        # helper methods like _maybe_upgrade_avatar can see them too.
        for r in raws:
            person_id, name, status = None, f"UNKNOWN_{r.track_id:02d}", "unknown"
            st = self._track_state.setdefault(
                r.track_id,
                {"person_id": None, "confirmed": False, "misses": 0,
                 "conf": 0.0, "votes": 0, "dispute_id": None, "dispute": 0},
            )
            self._last_seen_track[r.track_id] = ts

            match = None
            if r.face_embedding is not None and r.face_confidence >= MATCH_Q:
                # LIVE matching ONLY considers KNOWN people. UNKNOWN profiles
                # are evidence archives — never identities you can be
                # "recognized as" during live tracking. This prevents a stale
                # UNKNOWN (often containing the user's own obstructed face)
                # from hijacking live identity. Consolidation against
                # existing unknowns still happens at track expiry inside
                # _finalize_unknown.
                k_records = [x for x in records if x.status != "unknown"]
                k_ids = {x.id for x in k_records}
                k_gallery = [(pid, e) for (pid, e) in gallery if pid in k_ids]
                match = best_match_gallery(
                    r.face_embedding, k_records, k_gallery, threshold=thresh
                )
            good_q = r.face_confidence >= GOOD_Q  # safe to teach / create from

            if st["confirmed"] and st["person_id"] in rec_by_id:
                # --- Confirmed track: keep identity, but stay open to being
                #     wrong. Repeated STRONG matches for a *different* person
                #     flip it; a one-off bad frame never does. ---
                rec = rec_by_id[st["person_id"]]
                person_id, name, status = rec.id, rec.name, rec.status  # type: ignore
                if match and match.person_id:
                    if match.person_id == person_id:
                        st["dispute"] = 0
                        st["conf"] = max(st["conf"], match.score)
                        # Learn only from a confident, agreeing, HIGH-QUALITY
                        # frame — never from a blurry / tiny face.
                        if (
                            match.score >= STRONG
                            and good_q
                            and ts - st.get("last_embed", 0.0) > 3.0
                        ):
                            st["last_embed"] = ts
                            await self.repo.add_embedding(person_id, r.face_embedding)
                            self._gallery_dirty = True
                    elif match.score >= STRONG:
                        # Strong disagreement — count it.
                        if st["dispute_id"] == match.person_id:
                            st["dispute"] += 1
                        else:
                            st["dispute_id"] = match.person_id
                            st["dispute"] = 1
                        if st["dispute"] >= 3 and match.person_id in rec_by_id:
                            nrec = rec_by_id[match.person_id]
                            person_id, name, status = nrec.id, nrec.name, nrec.status  # type: ignore
                            st.update(person_id=person_id, conf=match.score,
                                      dispute=0, dispute_id=None)

            elif match and match.person_id and match.person_id in rec_by_id:
                # --- Unconfirmed track with a match: require 2 agreeing
                #     frames before committing, so a stray match can't lock in.
                if st["dispute_id"] == match.person_id:
                    st["votes"] = st.get("votes", 0) + 1
                else:
                    st["dispute_id"] = match.person_id
                    st["votes"] = 1
                rec = rec_by_id[match.person_id]
                person_id, name, status = rec.id, rec.name, rec.status  # type: ignore
                if st["votes"] >= 2:
                    st.update(person_id=person_id, confirmed=True, misses=0,
                              conf=match.score, dispute=0, dispute_id=None)
                    if match.score >= STRONG and good_q:
                        await self.repo.add_embedding(person_id, r.face_embedding)
                        st["last_embed"] = ts
                        self._gallery_dirty = True
                    # Phase 2: learn this person's normal hours.
                    try:
                        await self.repo.bump_behavior(person_id, ts)
                    except Exception as e:  # noqa: BLE001
                        log.debug("bump_behavior failed: %s", e)
                    # Bridge: absorb any pending captures from a prior track
                    # of the same person (e.g. when the face was briefly
                    # covered and the tracker split into two tracks).
                    await self._check_pending_for(person_id, camera_id)

            elif r.face_embedding is not None and r.face_confidence >= MATCH_Q:
                # --- Embedding but no match → stay track-level UNKNOWN_NN. ---
                # Profile creation is DEFERRED until track expiry (see
                # _finalize_unknown). Creating a profile here would mint a
                # stray UNKNOWN_xxxx every time a known person's face was
                # briefly obstructed before recognition could lock on.
                st["misses"] = st.get("misses", 0) + 1
                if st["person_id"] in rec_by_id:
                    rec = rec_by_id[st["person_id"]]
                    person_id, name, status = rec.id, rec.name, rec.status  # type: ignore

            elif st["person_id"] in rec_by_id:
                # --- No embedding this frame → hold the track's identity. ---
                rec = rec_by_id[st["person_id"]]
                person_id, name, status = rec.id, rec.name, rec.status  # type: ignore

            if person_id is not None:
                self._track_to_person[r.track_id] = person_id

            # World position + dynamics
            x1, y1, x2, y2 = r.bbox
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            world = pixel_to_world(cx, cy, r.depth_median, w, h, self.anchor)
            speed, approach = 0.0, 0.0
            if r.track_id in self._last_pos:
                prev_t, prev_p = self._last_pos[r.track_id]
                dt = max(ts - prev_t, 1e-3)
                dx = world[0] - prev_p[0]
                dy = world[1] - prev_p[1]
                dz = world[2] - prev_p[2]
                speed = float(np.sqrt(dx * dx + dy * dy + dz * dz) / dt)
                # approach rate: signed change in distance to camera
                prev_dist = viewer_distance(prev_p, self.anchor)
                cur_dist = viewer_distance(world, self.anchor)
                approach = float((prev_dist - cur_dist) / dt)
            self._last_pos[r.track_id] = (ts, world)
            distance_m = viewer_distance(world, self.anchor)
            score = threat_score(distance_m, speed, approach, status)

            # --- Phase 2: spatial intelligence ---
            zone_name, floor_idx, height_est, kps_world = await self._spatial_pass(
                r, world, w, h, person_id, status, camera_id, ts
            )

            # Evidence capture: stage a face when this track enters frame,
            # opportunistically upgrade to a sharper shot, then STOP — once
            # identity is confirmed we don't need more captures of this track
            # until the person leaves the camera and re-enters as a new track.
            face_url: str | None = None      # this frame's crop (face or body)
            staged_face_now = False          # did we get an actual FACE crop?
            if r.face_crop is not None and not st.get("confirmed"):
                face_url = self._stage_face(
                    r.track_id, r.face_crop, r.face_confidence,
                    r.face_embedding, camera_id, ts, full_frame=frame_bgr,
                )
                staged_face_now = r.face_crop is not None
            elif r.face_crop is None and not st.get("confirmed"):
                # No face this frame (covered / off-angle) — capture a
                # torso crop as evidence. Critical for masked sprinters.
                # Whether the pose model found a human skeleton here is the
                # signal that separates a real covered-face person from a
                # detector false positive (carpet, a wall, an appliance).
                has_pose = bool(
                    getattr(r, "keypoints", None)
                    and sum(1 for k in r.keypoints if getattr(k, "conf", 0) > 0.3) >= 5
                )
                face_url = self._stage_body(
                    r.track_id, frame_bgr, r.bbox, camera_id, ts,
                    has_pose=has_pose,
                )
            # Remember the best FACE thumbnail for this track so the Identity
            # panel / avatar always show a real face — never a body crop.
            if staged_face_now:
                best_face = self._best_staged_face_url(r.track_id)
                if best_face:
                    self._track_face_url[r.track_id] = best_face

            # On the first frame this track is confirmed, attribute its staged
            # captures to the resolved person. Once attributed, never again.
            if person_id and st.get("confirmed") and not st.get("attributed"):
                st["attributed"] = True
                moved = await self._attribute_track(
                    r.track_id, person_id, camera_id
                )
                if moved:
                    face_url = moved
                    self._track_face_url[r.track_id] = moved

            # "Better selfie": once a person is KNOWN, keep an eye out for a
            # noticeably sharper / more frontal face and promote it as the new
            # avatar — so a profile that locked on with a poor first shot keeps
            # improving as the person spends time on camera.
            if (
                person_id
                and st.get("attributed")
                and status in ("known", "watchlist")
                and r.face_crop is not None
                and r.face_confidence >= GOOD_Q
            ):
                up = await self._maybe_upgrade_avatar(
                    person_id, r.face_crop, frame_bgr, camera_id, ts,
                    r.face_confidence,
                )
                if up:
                    self._track_face_url[r.track_id] = up

            if person_id and ts - self._last_touch[person_id] > 2.0:
                # Bump last_seen at most every ~2s (not every frame) — a
                # per-frame DB write per visible person needlessly hammered the
                # shared connection. NEVER blend the live face into the stored
                # primary embedding (that drifted identities); learning goes
                # through the conservative strong-match-only gallery instead.
                self._last_touch[person_id] = ts
                await self.repo.touch(person_id)

            # The thumbnail we hand to the UI: prefer the best real FACE we've
            # captured for this track, then this frame's crop, then nothing.
            best_face_url = self._track_face_url.get(r.track_id) or face_url

            # First sighting of this person_id in the current session → emit a
            # "face_detected" toast. HOLD the announce until we actually have a
            # face (so the card shows a face, not "NO FACE"); fall back after a
            # short grace period so masked/face-less strangers still surface.
            if person_id:
                first_seen = self._announce_first.setdefault(person_id, ts)
                # _track_face_url is only ever set from a real face crop, so
                # its presence is the precise "we have a face" signal.
                have_face = self._track_face_url.get(r.track_id) is not None
                timed_out = (ts - first_seen) > 2.5
                if person_id not in self._announced and (have_face or timed_out):
                    self._announced.add(person_id)
                    await self.hub.broadcast(
                        "stream",
                        EventMsg(
                            ts=now(),
                            level="warn" if status != "known" else "info",
                            text=f"{name} detected",
                            person_id=person_id,
                            camera_id=camera_id,
                            meta={
                                "kind": "face_detected",
                                "face_url": best_face_url,
                                "name": name,
                                "status": status,
                            },
                        ),
                    )

            # Alerts (cooldown 60s per person)
            if person_id and status in ("watchlist", "unknown", "repeat_unknown"):
                last_alert = self._alert_cooldown[person_id]
                if ts - last_alert > 60:
                    self._alert_cooldown[person_id] = ts
                    asyncio.create_task(
                        self._fire_alert(person_id, name, status, camera_id, best_face_url)
                    )

            out.append(
                PersonObject(
                    track_id=r.track_id,
                    person_id=person_id,
                    name=name,
                    status=status,  # type: ignore[arg-type]
                    bbox=r.bbox,
                    mask_rle=r.mask_rle,
                    keypoints=r.keypoints or [],
                    world_pos=world,
                    velocity=(0.0, 0.0, 0.0),
                    speed=speed,
                    distance_m=distance_m,
                    approach_rate=approach,
                    threat=score,
                    face_capture_url=best_face_url,
                    clothing=r.clothing or Clothing(),
                    # Stable recognition confidence (cosine match score),
                    # held across frames so it doesn't flicker to 0% when no
                    # face is embedded that frame. Falls back to detector score.
                    confidence=(
                        st.get("conf", 0.0)
                        if st.get("conf", 0.0) > 0
                        else r.face_confidence
                    ),
                    camera_id=camera_id,
                    zone=zone_name,
                    floor=floor_idx,
                    height_estimate=height_est,
                    keypoints_world=kps_world,
                )
            )

        await self._proximity_pass(out, camera_id, ts)
        await self._maybe_flush_heatmap(ts)
        await self._record_appearance(out, camera_id, ts, frame_bgr)
        await self._handle_objects(camera_id, ts, frame_bgr)
        await self._drive_motion_session(out, camera_id, ts, frame_bgr)
        # Tell the clip recorder which identified persons are visible RIGHT
        # NOW. On clip save it unions the window so we know who was in the
        # footage — the smart auto-delete uses this to bin known-only clips.
        if self.clips is not None:
            pids = {p.person_id for p in out if p.person_id}
            try:
                self.clips.mark_persons(camera_id, ts, pids)
            except Exception:  # noqa: BLE001
                pass
        return out

    async def _handle_objects(
        self, camera_id: str, ts: float, frame_bgr: np.ndarray
    ) -> None:
        """Act on the non-person objects the detector saw.

        Weapon-adjacent objects raise an incident; vehicles are registered as
        sightings so plates and arrivals can be linked to people.

        An honest limitation, stated here because it matters: the detector is
        trained on COCO, which has **no firearm class**. `knife`, `scissors`
        and `baseball bat` are the only weapon-adjacent labels that exist, so
        this catches some weapons and cannot catch guns at all. Incidents say
        exactly what was seen rather than claiming "weapon detected".
        """
        objects = getattr(self.backend, "last_objects", None)
        if not objects:
            return

        for obj in objects:
            label = obj.get("label", "")
            score = float(obj.get("score", 0.0))

            if label in _WEAPON_LABELS and score >= _WEAPON_MIN_SCORE:
                key = f"weapon:{camera_id}:{label}"
                if ts - self._object_cooldown.get(key, 0.0) < _OBJECT_COOLDOWN_S:
                    continue
                self._object_cooldown[key] = ts
                await self._save_clip(camera_id, f"{label} seen", None)
                await self._raise_incident(
                    kind="weapon",
                    title=f"Possible weapon on camera: {label}",
                    detail=(
                        f"The detector reported a {label} at {score:.0%} confidence. "
                        f"This model cannot recognise firearms at all — verify on "
                        f"the footage before acting on it."
                    ),
                    camera_id=camera_id,
                    person_id=None,
                    meta={"label": label, "score": score, "detector": "efficientdet-lite0"},
                )

            elif label in _VEHICLE_LABELS and score >= _VEHICLE_MIN_SCORE:
                key = f"vehicle:{camera_id}:{label}"
                if ts - self._object_cooldown.get(key, 0.0) < _OBJECT_COOLDOWN_S:
                    continue
                self._object_cooldown[key] = ts
                await self._register_vehicle(camera_id, ts, frame_bgr, obj)

    async def _register_vehicle(
        self, camera_id: str, ts: float, frame_bgr: np.ndarray, obj: dict
    ) -> None:
        if self._vehicles is None:
            return
        loop = asyncio.get_running_loop()
        try:
            # Colour clustering and plate OCR are CPU-bound — off the loop.
            analysis = await loop.run_in_executor(
                None, self._vehicles.analyse, frame_bgr, obj["bbox"]
            )
            plate = await loop.run_in_executor(
                None, self._vehicles.read_plate, frame_bgr, obj["bbox"]
            )
            plates = (plate or {}).get("plates") or []
            await self._vehicles.register_sighting(
                camera_id=camera_id,
                analysis=analysis,
                plate=plates[0] if plates else None,
                ts=ts,
                meta={"detector_label": obj.get("label"),
                      "detector_score": obj.get("score")},
            )
        except Exception as e:  # noqa: BLE001 - vehicle tracking is supplementary
            log.warning("could not register a vehicle sighting: %s", e)

    async def _record_appearance(
        self,
        persons: list,
        camera_id: str,
        ts: float,
        frame_bgr: np.ndarray,
    ) -> None:
        """Record what each identified person looks like right now.

        This is what makes a dossier real rather than a shell: clothing
        colours measured in Lab space, an estimated height, and whether their
        face was covered. Throttled hard — the useful signal is "what were
        they wearing on this visit", not sixty samples a minute.
        """
        if self._intel_store is None or not persons:
            return

        for p in persons:
            if not p.person_id:
                continue
            last = self._appearance_last.get(p.person_id, 0.0)
            if ts - last < _APPEARANCE_INTERVAL_S:
                continue
            self._appearance_last[p.person_id] = ts

            bbox = tuple(p.bbox)
            loop = asyncio.get_running_loop()
            try:
                # Colour clustering and skin analysis are pure CPU — never on
                # the event loop, where they would stall every other camera.
                result = await loop.run_in_executor(
                    None, self._extract_attributes, frame_bgr, bbox
                )
            except Exception as e:  # noqa: BLE001 - appearance is a nicety, not the mission
                log.warning("appearance extraction failed on %s: %s", camera_id, e)
                continue
            if result is None:
                continue

            upper = (result.get("upper") or {}) if result.get("available", True) else {}
            lower = (result.get("lower") or {}) if result.get("available", True) else {}
            if not upper.get("name") and not lower.get("name"):
                continue
            try:
                await self._intel_store.add_appearance(
                    person_id=p.person_id,
                    camera_id=camera_id,
                    track_id=p.track_id,
                    upper_color=upper.get("name"),
                    lower_color=lower.get("name"),
                    upper_lab=upper.get("lab"),
                    lower_lab=lower.get("lab"),
                    height_m=p.height_estimate or None,
                    # Face covering is NOT evaluated here. It needs the detected
                    # face object, which this path does not carry, and recording
                    # a default of "not covered" would be a fabricated negative
                    # that the dossier would then report as fact.
                    face_covered=False,
                    covering_kind=None,
                    meta={
                        "covering_evaluated": False,
                        "upper_confident": upper.get("confident"),
                        "lower_confident": lower.get("confident"),
                        "caveats": (upper.get("caveats") or []) + (lower.get("caveats") or []),
                    },
                    ts=ts,
                )
            except Exception as e:  # noqa: BLE001
                log.warning("could not store appearance for %s: %s", p.person_id, e)

    def _extract_attributes(self, frame_bgr, bbox) -> dict | None:
        """Sync half of appearance extraction — safe to run in a thread."""
        extractor = self._attributes
        if extractor is None:
            return None
        clothing = extractor.clothing(frame_bgr, bbox)
        return clothing.to_dict() if hasattr(clothing, "to_dict") else clothing

    async def _drive_motion_session(
        self,
        persons: list,
        camera_id: str,
        ts: float,
        frame_bgr: np.ndarray,
    ) -> None:
        """Event-driven motion recording. Starts the moment a person enters,
        finalises ~3 s after the last person leaves. If everyone in the
        finished clip was recognised (known/family) and auto_delete_known_clips
        is on, the clip soft-deletes to the bin immediately."""
        rt = get_runtime()
        if not rt.motion_record or self.clips is None:
            return
        motion_present = bool(persons)
        pids = {p.person_id for p in persons if p.person_id}
        meta = self.clips.update_motion(
            camera_id, ts, frame_bgr, pids, motion_present,
            tail_seconds=float(rt.motion_record_seconds or 3.0),
        )
        if not meta:
            return
        try:
            await self.repo.add_clip(
                meta["id"], meta["camera_id"], meta["label"],
                meta["person_id"], meta["frames"], meta["fps"],
                person_ids=list(meta.get("person_ids") or []),
            )
            self._last_clip_by_cam[camera_id] = meta["id"]
            await self._maybe_auto_bin_clip(meta["id"], list(meta.get("person_ids") or []))
        except Exception as e:  # noqa: BLE001
            log.warning("motion clip persist failed: %s", e)

    async def _spatial_pass(
        self,
        r: RawDetection,
        world: tuple[float, float, float],
        w: int,
        h: int,
        person_id: str | None,
        status: str,
        camera_id: str,
        ts: float,
    ) -> tuple[str, int, float, list]:
        """Zone/floor classification, dwell, loitering, perimeter + heatmap.

        Returns (zone_name, floor_idx, height_estimate, keypoints_world).
        Degrades gracefully to defaults if no world config is wired.
        """
        if self.world_store is None:
            return "", 0, 0.0, []
        cfg = self.world_store.get()

        # Project keypoints to world + estimate height.
        K = build_camera_matrix(
            float(self.anchor.get("fov_deg", 78)), w, h
        )
        kps_world = keypoints_to_world(
            r.keypoints or [], r.depth_median, K, self.anchor
        )
        height_est = round(height_from_keypoints_world(kps_world), 2)

        zone = zone_for(world, cfg)
        floor_idx = floor_for(world, cfg)
        zone_id = zone.id if zone else ""
        zone_name = zone.name if zone else ""

        ident = person_id or f"trk:{camera_id}:{r.track_id}"
        self._paths.add(r.track_id, world)

        # Dwell tracking + zone-visit bookkeeping.
        trans = self._dwell.update(ident, zone_id, floor_idx, ts)
        if trans is not None:
            if trans.from_zone:
                await self.repo.end_zone_visit(
                    person_id, trans.from_zone, ts, trans.dwell_seconds
                )
                await self.repo.log_event(
                    "info",
                    "zone_transition",
                    f"{self._safe_name(person_id)} left {trans.from_zone} "
                    f"after {trans.dwell_seconds:.0f}s",
                    person_id=person_id,
                    camera_id=camera_id,
                    meta={"kind": "zone_exit", "zone": trans.from_zone,
                          "dwell_seconds": round(trans.dwell_seconds, 1)},
                )
            if zone_id:
                await self.repo.start_zone_visit(
                    person_id, zone_id, floor_idx, camera_id, ts
                )
                ev = EventMsg(
                    ts=now(), level="info",
                    text=f"{self._safe_name(person_id)} entered {zone_name}",
                    person_id=person_id, camera_id=camera_id,
                    meta={"kind": "zone_enter", "zone": zone_id, "floor": floor_idx},
                )
                await self.hub.broadcast("stream", ev)

        # Loitering.
        dwell_s = self._dwell.dwell_seconds(ident, zone_id, ts)
        if zone_id and self._loiter.check(ident, status, zone_id, dwell_s):
            await self._fire_spatial(
                "alert", f"loiter:{ident}:{zone_id}",
                f"{self._safe_name(person_id)} has been in {zone_name} for "
                f"{dwell_s:.0f} seconds",
                person_id, camera_id, {"kind": "loitering", "zone": zone_id},
            )

        # Perimeter breach (exterior + time-of-day window).
        if self._perimeter.check(ident, status, zone, ts):
            await self._fire_spatial(
                "alert", f"perim:{ident}:{zone_id}",
                f"{self._safe_name(person_id)} is in {zone_name} "
                f"after hours",
                person_id, camera_id, {"kind": "perimeter", "zone": zone_id},
            )

        # Heatmap accumulation (coalesced; flushed every 30s).
        gx = int(round(world[0] / 0.5))
        gz = int(round(world[2] / 0.5))
        self._heat_acc[(floor_idx, gx, gz)] += 1

        return zone_name, floor_idx, height_est, kps_world

    def _expire_tracks(self, ts: float, max_gap_s: float = 5.0) -> None:
        """Forget tracks not seen for a while. On re-entry the person is
        re-identified against the gallery (so known people are re-recognized,
        and the 'announce once per session' toast fires again).

        Any track that expires with staged face captures but no resolved
        identity is finalized into a new unknown profile — so a fast/masked
        entry always shows up as a profile in People with the evidence."""
        for tid in list(self._last_seen_track.keys()):
            if ts - self._last_seen_track[tid] > max_gap_s:
                st = self._track_state.get(tid, {})
                pid = st.get("person_id")
                staged = self._staged.get(tid)
                if pid and not st.get("attributed") and staged:
                    asyncio.create_task(
                        self._attribute_track(tid, pid, staged[0]["cam"])
                    )
                elif not pid and staged:
                    asyncio.create_task(self._finalize_unknown(tid))
                self._last_seen_track.pop(tid, None)
                self._track_state.pop(tid, None)
                self._track_to_person.pop(tid, None)
                self._last_pos.pop(tid, None)
                self._track_face_url.pop(tid, None)
                self._paths.drop(tid)
        # Age out pending-archive entries that nobody bridged to. Throttled to
        # ~1 Hz — it used to fire a fresh task on every frame (10 Hz), piling up
        # redundant DB-touching coroutines.
        if self._pending_archive and (ts - self._last_sweep) > 1.0:
            self._last_sweep = ts
            asyncio.create_task(self._sweep_pending())

    def _safe_name(self, person_id: str | None) -> str:
        return person_id or "person"

    async def _proximity_pass(
        self, persons: list[PersonObject], camera_id: str, ts: float
    ) -> None:
        positions = {
            (p.person_id or f"trk:{camera_id}:{p.track_id}"): p.world_pos
            for p in persons
        }
        for group in self._proximity.groups(positions):
            key = "crowd:" + ",".join(sorted(group))
            await self._fire_spatial(
                "warn", key,
                f"{len(group)} people gathered together",
                None, camera_id,
                {"kind": "crowd", "size": len(group), "members": list(group)},
            )

    async def _maybe_flush_heatmap(self, ts: float) -> None:
        if not self._heat_acc:
            return
        if ts - self._heat_last_flush < 30.0:
            return
        cells = [(f, x, z, c) for (f, x, z), c in self._heat_acc.items()]
        self._heat_acc.clear()
        self._heat_last_flush = ts
        try:
            await self.repo.bump_heatmap_cells(cells)
        except Exception as e:  # noqa: BLE001
            log.warning("heatmap flush failed: %s", e)

    async def _fire_spatial(
        self,
        level: str,
        cooldown_key: str,
        text: str,
        person_id: str | None,
        camera_id: str,
        meta: dict,
    ) -> None:
        """Emit a spatial event (log + WS) and alert, with per-key cooldown."""
        now_ts = time.time()
        if now_ts - self._spatial_cooldown[cooldown_key] < 60.0:
            return
        self._spatial_cooldown[cooldown_key] = now_ts
        await self.repo.log_event(
            level, meta.get("kind", "spatial"), text,
            person_id=person_id, camera_id=camera_id, meta=meta,
        )
        await self.hub.broadcast(
            "stream",
            EventMsg(
                ts=now(), level=level, text=text,
                person_id=person_id, camera_id=camera_id, meta=meta,
            ),
        )
        if level == "alert":
            await self._save_clip(camera_id, text, person_id)
            # The incident bus owns notification: it consults the active
            # security mode for severity and calls the gate itself. Firing the
            # alerter here as well would double-notify the user.
            await self._raise_incident(
                kind=meta.get("kind", "manual"),
                title=text,
                camera_id=camera_id,
                person_id=person_id,
                meta=meta,
            )

    async def _raise_incident(
        self,
        *,
        kind: str,
        title: str,
        camera_id: str,
        person_id: str | None,
        meta: dict | None = None,
        detail: str = "",
        face_covered: bool = False,
    ) -> None:
        """Hand an event to the incident bus so a connected agent is woken.

        Everything the agent needs to investigate without asking is attached
        up front: the camera, the clip we just recorded, the person, and the
        zone. That is the difference between a useful 3am page and a useless one.
        """
        if self.incidents is None:
            return
        clip_id = self._last_clip_by_cam.get(camera_id) or None
        status = (meta or {}).get("status")
        known = status == "known"
        try:
            await self.incidents.raise_incident(
                kind,
                title=title,
                detail=detail or title,
                camera_id=camera_id,
                person_ids=[person_id] if person_id else [],
                clip_id=clip_id,
                zone=self.anchor.get("zone"),
                floor=self.anchor.get("floor"),
                known_person=known,
                indoors=self.anchor.get("placement") != "outside",
                face_covered=face_covered,
                meta=dict(meta or {}),
            )
        except Exception as e:  # noqa: BLE001 - never let alerting break the pipeline
            log.warning("could not raise incident (%s): %s", kind, e, exc_info=True)

    async def _save_clip(
        self, camera_id: str, label: str, person_id: str | None
    ) -> None:
        """Flush the rolling buffer into a saved alert clip."""
        if self.clips is None:
            return
        try:
            meta = self.clips.save(camera_id, label[:120], person_id)
            if meta:
                pids = list(meta.get("person_ids") or [])
                await self.repo.add_clip(
                    meta["id"], meta["camera_id"], meta["label"],
                    meta["person_id"], meta["frames"], meta["fps"],
                    person_ids=pids,
                )
                self._last_clip_by_cam[camera_id] = meta["id"]
                # Smart auto-delete: if every person in the clip is recognised
                # (known/family) AND no unknown was present AND the toggle is
                # on → soft-delete to the clip recycle bin. Conservative: any
                # uncertainty (no persons resolved at all, an unknown present,
                # toggle off) keeps the clip active.
                await self._maybe_auto_bin_clip(meta["id"], pids)
        except Exception as e:  # noqa: BLE001
            log.warning("clip save failed: %s", e)

    async def _maybe_auto_bin_clip(
        self, clip_id: str, person_ids: list[str]
    ) -> None:
        rt = get_runtime()
        if not rt.auto_delete_known_clips:
            return
        if not person_ids:
            return  # no identified people → keep (could be a stranger we
                    # didn't lock on; safer to keep the evidence)
        all_safe = True
        for pid in person_ids:
            try:
                rec = await self.repo.get(pid)
            except Exception:  # noqa: BLE001
                rec = None
            if rec is None:
                all_safe = False
                break
            is_known = rec.status == "known"
            try:
                is_family = await self.repo.is_family(pid)
            except Exception:  # noqa: BLE001
                is_family = False
            if not (is_known or is_family):
                all_safe = False
                break
        if all_safe:
            try:
                await self.repo.soft_delete_clip(clip_id)
                log.info("auto-binned clip %s (all known: %s)", clip_id, person_ids)
            except Exception as e:  # noqa: BLE001
                log.debug("auto-bin failed: %s", e)

    # ---- Per-track staging + retroactive attribution -----------------------

    def _stage_face(
        self,
        track_id: int,
        face_crop: np.ndarray | None,
        quality: float,
        embedding: np.ndarray | None,
        camera_id: str,
        ts: float,
        max_keep: int = 4,
        full_frame: np.ndarray | None = None,
    ) -> str | None:
        """Stage a face for this track — sparingly. One shot on entry, an
        opportunistic upgrade if a much sharper face appears, occasional
        retries while identity is still unresolved. Stops entirely once the
        track is confirmed (we don't need more shots of a known person until
        they leave the camera and come back as a new track)."""
        if face_crop is None or face_crop.size == 0:
            return None
        st = self._track_state.get(track_id, {})
        # Confirmed identity → no more captures for this track.
        if st.get("confirmed"):
            return None

        # Sharpness: motion-blurred / out-of-focus faces are useless for
        # identification and look bad in the profile. We never hard-drop the
        # very first shot (evidence), but a blurry face is not allowed to
        # become an opportunistic "upgrade" and is scored down at migration.
        sharp = _sharpness(face_crop)

        bucket = self._staged[track_id]
        best_q = max((b["q"] for b in bucket), default=0.0)

        if not bucket:
            # First shot: ALWAYS take it. Evidence is paramount — a robber
            # sprinting through frame might only give us one chance.
            pass
        else:
            last_ts = bucket[-1]["ts"]
            gap = ts - last_ts
            if gap < 5.0:
                return None
            # An "upgrade" must be a genuinely better face: higher detector
            # quality AND not a blurry frame. This stops a sequence of slightly
            # different blurry shots from filling the bucket.
            improved = quality > best_q + 0.10 and sharp >= _SHARP_MIN
            retry_window = gap > 15.0
            if not improved and not retry_window:
                return None
            if len(bucket) >= max_keep and not improved:
                return None
            # During a retry, skip clearly blurry frames — wait for a sharp one.
            if retry_window and not improved and sharp < _SHARP_MIN:
                return None

        tdir = self._staging_dir / f"t{camera_id}_{track_id}"
        tdir.mkdir(parents=True, exist_ok=True)
        stem = f"{int(ts * 1000)}"
        path = tdir / f"{stem}.jpg"
        try:
            cv2.imwrite(str(path), face_crop)
        except Exception as e:  # noqa: BLE001
            log.debug("stage_face write failed: %s", e)
            return None
        # Also stash the FULL frame (downscaled) beside the face crop so the
        # capture viewer can show the whole scene. Written off the event loop
        # (best-effort) — it's only read later, never on the hot path.
        full_path: str | None = None
        if full_frame is not None and full_frame.size > 0:
            fp = tdir / f"{stem}_full.jpg"
            _write_jpeg_async(str(fp), _downscale(full_frame, 960), 75)
            full_path = str(fp)
        bucket.append({
            "path": str(path), "ts": ts, "q": float(quality),
            "sharp": float(sharp), "full_path": full_path,
            "emb": embedding, "cam": camera_id, "kind": "face",
        })
        if len(bucket) > max_keep:
            bucket.sort(key=lambda b: b["q"], reverse=True)
            for b in bucket[max_keep:]:
                try:
                    Path(b["path"]).unlink(missing_ok=True)
                    if b.get("full_path"):
                        Path(b["full_path"]).unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
            self._staged[track_id] = bucket[:max_keep]
        return f"/api/captures/_staging_/{path.name}"

    async def _maybe_upgrade_avatar(
        self,
        person_id: str,
        face_crop: np.ndarray,
        full_frame: np.ndarray | None,
        camera_id: str,
        ts: float,
        confidence: float,
    ) -> str | None:
        """If a known person shows a sharper/cleaner face than their current
        best, save it active and trim to the best few — improving the avatar
        over time. Heavily throttled so it never floods the profile."""
        if face_crop is None or face_crop.size == 0:
            return None
        # One upgrade attempt per person per ~12s.
        if ts - self._last_upgrade_ts[person_id] < 12.0:
            return None
        sharp = _sharpness(face_crop)
        # Absolute quality bar: a crisp, confidently-detected face only.
        if sharp < 120.0 or confidence < GOOD_Q:
            return None
        self._last_upgrade_ts[person_id] = ts
        new_quality = float(confidence) + 0.004 * sharp + 1.0  # kind='face' bonus
        # Compare against the person's current best (cached, refreshed lazily).
        cur_best = self._avatar_quality.get(person_id)
        if cur_best is None:
            try:
                cur_best = await self.repo.best_face_quality(person_id)
            except Exception:  # noqa: BLE001
                cur_best = 0.0
            self._avatar_quality[person_id] = cur_best
        # Require a clear improvement so we don't churn near-identical shots.
        if new_quality <= cur_best + 0.15:
            return None

        person_dir = Path(self.settings.captures_dir) / person_id
        person_dir.mkdir(parents=True, exist_ok=True)
        stem = f"up_{int(ts * 1000)}"
        path = person_dir / f"{stem}.jpg"
        try:
            cv2.imwrite(str(path), face_crop)
        except Exception as e:  # noqa: BLE001
            log.debug("avatar upgrade write failed: %s", e)
            return None
        # Full scene is written off-loop (best-effort) — never on the hot path.
        if full_frame is not None and full_frame.size > 0:
            _write_jpeg_async(
                str(person_dir / f"{stem}_full.jpg"), _downscale(full_frame, 960), 75
            )
        try:
            await self.repo.add_screenshot_full(
                person_id, str(path), float(confidence), camera_id,
                sharpness=float(sharp), kind="face",
            )
            # Keep the profile tidy — best few faces stay, rest to the bin.
            binned = await self.repo.trim_active_faces(person_id, keep=8)
            for p in binned:
                # Files stay on disk (bin), only the row is soft-deleted.
                _ = p
        except Exception as e:  # noqa: BLE001
            log.debug("avatar upgrade db failed: %s", e)
            return None
        self._avatar_quality[person_id] = new_quality
        log.info("avatar upgrade for %s (q=%.2f→%.2f)", person_id, cur_best, new_quality)
        return f"/api/captures/{person_id}/{path.name}"

    def _best_staged_face_url(self, track_id: int) -> str | None:
        """The sharpest, highest-quality FACE staged for this track so far —
        used as the live thumbnail so the UI never shows a body/blurry crop."""
        bucket = self._staged.get(track_id) or []
        faces = [b for b in bucket if b.get("kind") == "face"]
        if not faces:
            return None
        best = max(
            faces,
            key=lambda b: float(b.get("q", 0.0)) + 0.002 * float(b.get("sharp", 0.0)),
        )
        return f"/api/captures/_staging_/{Path(best['path']).name}"

    def _stage_body(
        self,
        track_id: int,
        frame_bgr: np.ndarray,
        bbox: tuple[float, float, float, float],
        camera_id: str,
        ts: float,
        has_pose: bool = False,
    ) -> str | None:
        """Save a body/torso crop as physical evidence — used when no face is
        available (fully-masked sprinter). At most 2 body shots per track so
        we have multiple angles without spam.

        ``has_pose`` records whether the pose model actually found a human
        skeleton in this detection. It never creates a profile on its own, but
        it is what lets a covered-face person be told apart from a misdetected
        piece of furniture when the track ends."""
        if self._track_state.get(track_id, {}).get("confirmed"):
            return None
        bucket = self._staged[track_id]
        body_shots = [b for b in bucket if b.get("kind") == "body"]
        # Already have face evidence? Don't bother with body shots.
        if any(b.get("kind") == "face" for b in bucket):
            return None
        if body_shots:
            # Throttle to one body shot per ~4 s up to 2 total.
            if len(body_shots) >= 2:
                return None
            if ts - body_shots[-1]["ts"] < 4.0:
                return None
        h_, w_ = frame_bgr.shape[:2]
        x1, y1, x2, y2 = bbox
        h = max(1.0, y2 - y1)
        # Upper 70 % of the body bbox = head + torso. Better than full body
        # for an identifiable still.
        cx1 = max(0, int(x1))
        cy1 = max(0, int(y1))
        cx2 = min(w_, int(x2))
        cy2 = min(h_, int(y1 + h * 0.72))
        if cx2 - cx1 < 24 or cy2 - cy1 < 24:
            return None
        crop = frame_bgr[cy1:cy2, cx1:cx2].copy()
        if crop.size == 0:
            return None
        tdir = self._staging_dir / f"t{camera_id}_{track_id}"
        tdir.mkdir(parents=True, exist_ok=True)
        fname = f"body_{int(ts * 1000)}.jpg"
        path = tdir / fname
        try:
            cv2.imwrite(str(path), crop)
        except Exception as e:  # noqa: BLE001
            log.debug("stage_body write failed: %s", e)
            return None
        bucket.append({
            "path": str(path), "ts": ts, "q": 0.45, "sharp": 0.0,
            "emb": None, "cam": camera_id, "kind": "body",
            "has_pose": bool(has_pose),
        })
        return f"/api/captures/_staging_/{path.name}"

    async def _discard_faceless_track(
        self, captures: list[dict], camera_id: str, reason: str
    ) -> None:
        """A track ended without a face worth keeping. Create no profile.

        Two very different things arrive here:

        * a real person who kept their face covered or turned away — worth an
          incident, with the body crops attached as evidence;
        * a false positive from the person detector — carpet, a wall, a
          worktop. Worth nothing, and it must leave no trace.

        Pose is what separates them. The pose model finds a human skeleton in a
        person and finds nothing in a rug, so a body crop that never had one is
        treated as a misdetection and deleted silently.
        """
        body = [b for b in captures if b.get("kind") == "body"]
        with_pose = [b for b in body if b.get("has_pose")]
        looks_human = len(with_pose) >= 1

        if looks_human:
            paths = [b["path"] for b in body[:3]]
            evidence = await self._archive_evidence(paths, camera_id)
            await self.repo.log_event(
                "warn", "detection",
                "A person was seen but never showed a usable face — no profile created",
                None, camera_id, meta={"reason": reason, "body_crops": len(body)},
            )
            await self._raise_incident(
                kind="masked_person",
                title="Person with an obscured face",
                detail=(
                    "AEGIS tracked someone for their whole visit and never got a "
                    "usable view of their face, so no profile was created — there "
                    "is nothing to recognise them by next time. Body crops are "
                    "attached."
                ),
                camera_id=camera_id,
                person_id=None,
                face_covered=True,
                meta={"body_crops": len(body), "reason": reason,
                      "evidence": evidence},
            )
        else:
            log.debug("discarded a faceless track on %s (%s)", camera_id, reason)

        loop = asyncio.get_running_loop()

        def _unlink() -> None:
            for b in captures:
                for key in ("path", "full_path"):
                    p = b.get(key)
                    if p:
                        try:
                            Path(p).unlink(missing_ok=True)
                        except OSError as e:
                            log.debug("could not remove %s: %s", p, e)

        await loop.run_in_executor(None, _unlink)

    async def _archive_evidence(
        self, paths: list[str], camera_id: str
    ) -> list[str]:
        """Copy crops somewhere durable so an incident can still show them
        after the staging directory is cleaned up."""
        if not paths:
            return []
        import shutil

        dest = self.settings.abs_path("data/evidence") / camera_id
        loop = asyncio.get_running_loop()

        def _copy() -> list[str]:
            dest.mkdir(parents=True, exist_ok=True)
            out: list[str] = []
            for src in paths:
                s = Path(src)
                if not s.is_file():
                    continue
                target = dest / f"{int(time.time() * 1000)}_{s.name}"
                try:
                    shutil.copy2(s, target)
                    out.append(f"evidence/{camera_id}/{target.name}")
                except OSError as e:
                    log.warning("could not archive evidence %s: %s", src, e)
            return out

        return await loop.run_in_executor(None, _copy)

    async def _migrate_captures(
        self,
        captures: list[dict],
        person_id: str,
        camera_id: str,
        keep_active: int = 3,
        person_ref_embs: list | None = None,
    ) -> str | None:
        """Move staged captures into a person's folder.

        SMART FILTER: when ``person_ref_embs`` is provided (the confirmed
        person's primary + gallery embeddings), each capture is scored — only
        ones that clearly look like the person stay ACTIVE in the profile
        (cap of ``keep_active``). The rest (initial safety shot of an
        obstructed face, low-quality stragglers) are inserted as SOFT-DELETED
        — kept as evidence in the recycle bin, hidden from the live profile,
        auto-purged per the bin retention.
        """
        if not captures:
            return None
        person_dir = Path(self.settings.captures_dir) / person_id
        person_dir.mkdir(parents=True, exist_ok=True)

        # Score each capture: combined quality + match to the person.
        refs = None
        if person_ref_embs:
            refs = []
            for v in person_ref_embs:
                if v is None:
                    continue
                n = float(np.linalg.norm(v)) or 1.0
                refs.append(v / n)

        # Does this batch contain at least one usable FACE? If so, body crops
        # are demoted to bin-only evidence — the profile shows faces, period
        # (the user's explicit ask). Body crops only ever go active when the
        # person has NO face at all (fully-masked stranger).
        has_any_face = any(b.get("kind") == "face" for b in captures)

        scored = []
        for b in captures:
            match = 0.0
            if refs and b.get("emb") is not None:
                emb = b["emb"]
                n = float(np.linalg.norm(emb)) or 1.0
                en = emb / n
                match = max(float(np.dot(en, r)) for r in refs)
            # Sharpness folded in (normalised ~0..1 around the blur floor) so
            # the SHARPEST well-matching face becomes the profile primary.
            sharp = float(b.get("sharp", 0.0))
            sharp_norm = min(1.0, sharp / 200.0)
            score = float(b["q"]) + 0.5 * match + 0.4 * sharp_norm
            # Face shots ALWAYS rank above body shots when both exist (we
            # care about identity, body crops are pure evidence fallback).
            if b.get("kind") == "face":
                score += 1.0
            scored.append((score, match, sharp, b))
        scored.sort(key=lambda t: t[0], reverse=True)

        kept_active: list[Path] = []
        for score, match, sharp, b in scored:
            src = Path(b["path"])
            if not src.exists():
                continue
            dst = person_dir / src.name
            try:
                src.replace(dst)
            except Exception as e:  # noqa: BLE001
                log.debug("migrate failed: %s", e)
                continue
            # Move the matching full-frame scene (<stem>_full.jpg) alongside.
            fpath = b.get("full_path")
            if fpath and Path(fpath).exists():
                try:
                    Path(fpath).replace(person_dir / Path(fpath).name)
                except Exception:  # noqa: BLE001
                    pass
            is_face = b.get("kind") == "face"
            has_emb = b.get("emb") is not None
            # Body crops are evidence-only whenever a face exists; they never
            # pollute the visible profile with clothing/hand shots.
            if not is_face and has_any_face:
                active = False
            else:
                # Active face requires: a top slot, a real match to the person
                # (when we can judge), decent detector quality, and not a
                # blurry frame. Body fallback (no face anywhere) stays lenient.
                is_top = len(kept_active) < keep_active
                looks_like_person = refs is None or not has_emb or match >= 0.40
                decent_quality = b["q"] >= 0.30 or not has_emb
                # Always allow the single best face through even if a touch
                # soft, so a profile is never left with zero face thumbnails.
                first_face = is_face and not kept_active
                sharp_ok = (
                    sharp >= _SHARP_MIN or sharp == 0.0 or not is_face or first_face
                )
                active = is_top and looks_like_person and decent_quality and sharp_ok
            await self.repo.add_screenshot_full(
                person_id, str(dst), b["q"], b["cam"] or camera_id,
                soft_deleted=not active,
                sharpness=float(b.get("sharp", 0.0)),
                kind="face" if is_face else "body",
            )
            if active:
                kept_active.append(dst)
        if not kept_active:
            return None
        return f"/api/captures/{person_id}/{kept_active[0].name}"

    async def _attribute_track(
        self,
        track_id: int,
        person_id: str,
        camera_id: str,
        keep_active: int = 3,
    ) -> str | None:
        """Migrate this track's staged captures into the confirmed person.
        Smart filter keeps only well-matching shots in the active profile."""
        captures = list(self._staged.get(track_id, ()))
        self._staged.pop(track_id, None)
        # Storage saver: a known person doesn't need a new photo every visit.
        # Migrate captures as already soft-deleted so the bin still has the
        # evidence (auto-purged per retention) but the profile stays clean.
        if get_runtime().skip_known_captures:
            try:
                rec = await self.repo.get(person_id)
            except Exception:  # noqa: BLE001
                rec = None
            if rec is not None and rec.status != "unknown":
                keep_active = 0  # nothing active — everything to the bin
        refs = await self._person_ref_embs(person_id)
        return await self._migrate_captures(
            captures, person_id, camera_id, keep_active, refs
        )

    async def _person_ref_embs(self, person_id: str) -> list:
        """Primary + gallery embeddings of a person — the reference set used
        to decide whether a candidate capture really looks like them."""
        try:
            rec = await self.repo.get(person_id)
        except Exception:  # noqa: BLE001
            return []
        if rec is None:
            return []
        refs = []
        if rec.embedding is not None:
            refs.append(rec.embedding)
        try:
            gal = await self.repo.embedding_gallery()
            refs.extend(e for (pid, e) in gal if pid == person_id)
        except Exception:  # noqa: BLE001
            pass
        return refs

    async def _check_pending_for(self, person_id: str, camera_id: str) -> None:
        """A track just confirmed as a known person. Scan the pending archive:
        bridge a pending bucket to this person if EITHER
          (a) any of its embeddings softly matches the person (cosine >= 0.25), OR
          (b) it died very recently on the SAME camera and no embedding
              actively contradicts (cosine > -0.05) — common when the face
              was briefly covered/turned and the tracker split into two."""
        if not self._pending_archive:
            return
        try:
            person = await self.repo.get(person_id)
        except Exception:  # noqa: BLE001
            return
        if person is None or person.embedding is None:
            return
        gal = await self.repo.embedding_gallery()
        refs = [person.embedding] + [e for (pid, e) in gal if pid == person_id]
        refs_n = [v / (float(np.linalg.norm(v)) + 1e-9) for v in refs if v is not None]
        now = time.time()

        remaining: list[dict] = []
        for p in self._pending_archive:
            best_match = 0.0
            for emb in p["embeddings"]:
                en = emb / (float(np.linalg.norm(emb)) + 1e-9)
                s = max(float(np.dot(en, r)) for r in refs_n)
                if s > best_match:
                    best_match = s
            age = now - p["ts"]
            same_cam = p["cam"] == camera_id
            embedding_bridge = best_match >= 0.25
            proximity_bridge = (
                same_cam and age < 6.0 and best_match > -0.05
            )
            if embedding_bridge or proximity_bridge:
                await self._migrate_captures(
                    p["captures"], person_id, p["cam"],
                    person_ref_embs=refs,
                )
            else:
                remaining.append(p)
        self._pending_archive = remaining

    async def _sweep_pending(self, ttl: float = 12.0) -> None:
        """Pending entries that aged out finally become UNKNOWN profiles."""
        if not self._pending_archive:
            return
        now = time.time()
        keep: list[dict] = []
        for p in self._pending_archive:
            if now - p["ts"] < ttl:
                keep.append(p)
                continue
            allowed, reason = _is_profile_worthy(p["captures"])
            if not p.get("embeddings") or not allowed:
                # Not a face we could ever recognise again. Keep the evidence on
                # an incident, discard the crops, and create no person.
                await self._discard_faceless_track(
                    p["captures"], p["cam"],
                    reason if not allowed else "no face embedding",
                )
                continue
            try:
                pid = await self.repo.create_unknown(p["embeddings"][0])
            except Exception as e:  # noqa: BLE001
                log.warning("pending finalize failed: %s", e)
                continue
            await self._migrate_captures(p["captures"], pid, p["cam"])
            name = f"UNKNOWN_{pid[-4:].upper()}"
            await self.repo.log_event(
                "warn", "detection",
                f"Unidentified person archived as {name}", pid, p["cam"],
            )
            await self._raise_incident(
                kind="unknown_person",
                title=f"Unrecognised person — {name}",
                detail=("Someone AEGIS does not recognise was seen and has been "
                        "given a new profile. Their captures are attached."),
                camera_id=p["cam"],
                person_id=pid,
                meta={"status": "unknown", "capture_count": len(p["captures"])},
            )
        self._pending_archive = keep

    async def _finalize_unknown(self, track_id: int) -> None:
        """A track expired without being confirmed live. Before creating a
        new UNKNOWN profile, try matching ANY of its staged embeddings against
        the gallery at a softer threshold — a far/blurry face that didn't
        pass the strict live threshold can still strongly suggest a known
        person. If so, attribute captures there. Only create an unknown if
        even the soft match fails."""
        staged = self._staged.get(track_id)
        if not staged:
            return
        with_emb = [b for b in staged if b["emb"] is not None]
        allowed, reason = _is_profile_worthy(staged)
        if not with_emb or not allowed:
            # No face good enough to recognise this person again. That means no
            # profile — a person record without a face is not an identity, it
            # is a guess, and the detector's false positives (carpet, walls,
            # appliances) all arrive down exactly this path.
            cam = staged[0]["cam"]
            self._staged.pop(track_id, None)
            await self._discard_faceless_track(
                staged, cam, reason if not allowed else "no face embedding"
            )
            return

        # Soft-match retry, KNOWNS FIRST. A far/blurry face that didn't pass
        # the live threshold can still strongly suggest a real person — and
        # must beat a similar-looking stale unknown.
        records = await self.repo.all_persons()
        gallery = await self.repo.embedding_gallery()
        k_records = [r for r in records if r.status != "unknown"]
        k_ids = {r.id for r in k_records}
        k_gallery = [(pid, e) for (pid, e) in gallery if pid in k_ids]
        rec_by_id = {r.id: r for r in records}

        best_known_hit, best_score = None, 0.0
        for b in with_emb:
            m = best_match_gallery(b["emb"], k_records, k_gallery, threshold=0.35)
            if m.person_id and m.score > best_score:
                best_known_hit, best_score = m, m.score
        if best_known_hit is not None:
            await self._attribute_track(
                track_id, best_known_hit.person_id, with_emb[0]["cam"]
            )
            rec = rec_by_id[best_known_hit.person_id]
            await self.repo.log_event(
                "info", "detection",
                f"Late recognition: {rec.name} (score {best_known_hit.score:.2f})",
                person_id=best_known_hit.person_id, camera_id=with_emb[0]["cam"],
            )
            return

        # No known match — try to recognise this as a RETURN of an existing
        # unknown so we don't mint UNKNOWN_2/3/4 of the same person.
        u_records = [r for r in records if r.status == "unknown"]
        u_ids = {r.id for r in u_records}
        u_gallery = [(pid, e) for (pid, e) in gallery if pid in u_ids]
        best_unk_hit, best_unk_score = None, 0.0
        for b in with_emb:
            m = best_match_gallery(b["emb"], u_records, u_gallery, threshold=0.45)
            if m.person_id and m.score > best_unk_score:
                best_unk_hit, best_unk_score = m, m.score
        if best_unk_hit is not None:
            await self._attribute_track(track_id, best_unk_hit.person_id, with_emb[0]["cam"])
            return

        # Nothing matches yet. Park the captures in the pending archive — if
        # a NEW track in the next few seconds confirms a known identity that
        # matches softly (common: face was briefly covered, tracker split),
        # those captures attribute to that person. Else they age out into a
        # genuine new UNKNOWN profile.
        captures = list(self._staged.pop(track_id, []))
        # Last bbox we saw for this track (for spatial-proximity bridging).
        last_bbox = None
        if track_id in self._last_pos:
            last_bbox = self._last_pos[track_id][1]  # world pos, just for ref
        self._pending_archive.append({
            "captures": captures,
            "embeddings": [b["emb"] for b in with_emb],
            "ts": time.time(),
            "cam": with_emb[0]["cam"],
            "last_world": last_bbox,
        })

    async def _save_capture(
        self,
        person_id: str,
        face_crop: np.ndarray,
        confidence: float,
        camera_id: str,
    ) -> str:
        cap_dir = Path(self.settings.captures_dir) / person_id
        cap_dir.mkdir(parents=True, exist_ok=True)
        # Cap at most one capture per minute per person to avoid disk thrash
        ts = int(time.time())
        existing = list(cap_dir.glob("*.jpg"))
        if existing:
            newest = max(p.stat().st_mtime for p in existing)
            if ts - newest < 60:
                # Reuse the newest path for the URL
                latest = max(existing, key=lambda p: p.stat().st_mtime)
                return f"/api/captures/{person_id}/{latest.name}"
        path = cap_dir / f"{ts}.jpg"
        cv2.imwrite(str(path), face_crop)
        await self.repo.add_screenshot(person_id, str(path), confidence, camera_id)
        return f"/api/captures/{person_id}/{path.name}"

    async def _fire_alert(
        self,
        person_id: str,
        name: str,
        status: str,
        camera_id: str,
        face_url: str | None,
    ) -> None:
        zone = self.anchor.get("zone", "Unknown")
        rec = await self.repo.get(person_id)
        visits = rec.visit_count if rec else 1
        # Family members suppress routine alerts entirely — they're supposed
        # to be here. Watchlist always escalates, even if also tagged family.
        if status != "watchlist":
            try:
                if await self.repo.is_family(person_id):
                    return
            except Exception:  # noqa: BLE001
                pass
        text = f"{name} seen in {zone} (visit {visits})"
        photo_path = None
        if face_url:
            # face_url is like /api/captures/<pid>/<file>.jpg; map to disk path.
            # abs_path, not a bare relative path — this only ever resolved
            # because run.sh happens to cd to the repo root first.
            local = self.settings.abs_path(self.settings.captures_dir) / person_id / Path(face_url).name
            if local.exists():
                photo_path = str(local)
        if status != "watchlist":
            # Watchlist hits go through the incident bus below, which notifies
            # according to the active security mode. Only the softer
            # "someone unfamiliar is here" case notifies directly.
            try:
                gate = getattr(self.alerter, "fire", None)
                if gate:
                    await gate(text, photo_path, kind="alert", severity="medium")
                else:
                    await self.alerter.send(text, photo_path)
            except Exception as e:  # noqa: BLE001
                log.warning("alert failed: %s", e)
        await self.repo.log_event(
            "alert" if status == "watchlist" else "warn",
            "alert",
            text,
            person_id=person_id,
            camera_id=camera_id,
        )
        ev = EventMsg(
            ts=now(),
            level="alert" if status == "watchlist" else "warn",
            text=text,
            person_id=person_id,
            camera_id=camera_id,
        )
        await self.hub.broadcast("stream", ev)
        if status == "watchlist":
            await self._save_clip(camera_id, text, person_id)
            await self._raise_incident(
                kind="watchlist",
                title=text,
                detail=(f"{name} is on the watchlist and was recognised on "
                        f"camera {camera_id}."),
                camera_id=camera_id,
                person_id=person_id,
                meta={"status": status},
            )
