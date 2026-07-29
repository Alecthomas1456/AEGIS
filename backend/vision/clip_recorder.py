"""Rolling per-camera frame buffer → saves a short clip when an alert fires.

Clips are stored as a numbered sequence of JPEGs (a flipbook) rather than an
encoded video — that sidesteps all the H.264/codec pain in headless OpenCV
and plays back reliably anywhere. The frontend cycles the frames.
"""
from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("aegis.clips")

CLIP_FPS = 4.0          # frames stored per second
CLIP_SECONDS = 6.0      # rolling buffer length (for alert snapshots)
_MAXLEN = int(CLIP_FPS * CLIP_SECONDS)
# Event-driven motion sessions: keep recording for this many seconds after
# the last person disappears, then finalize the clip.
MOTION_TAIL_S = 3.0
MOTION_MAX_S = 300.0    # safety cap — never write a single clip longer than this


class _MotionSession:
    """One live recording-in-progress per camera."""
    __slots__ = ("start_ts", "last_motion_ts", "last_frame_ts",
                 "frames", "person_ids")

    def __init__(self, ts: float):
        self.start_ts = ts
        self.last_motion_ts = ts
        self.last_frame_ts = 0.0
        self.frames: list[bytes] = []
        self.person_ids: set[str] = set()


class ClipRecorder:
    def __init__(self, clips_dir: Path):
        self.dir = Path(clips_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._buf: dict[str, deque] = defaultdict(lambda: deque(maxlen=_MAXLEN))
        self._last_feed: dict[str, float] = defaultdict(lambda: 0.0)
        # Rolling window of who was visible per camera during the clip period.
        # Each entry: (ts, frozenset(person_ids)). On save we union the
        # entries still inside CLIP_SECONDS — that's the "who is in this clip"
        # answer the smart auto-delete logic needs.
        self._persons_window: dict[str, deque] = defaultdict(lambda: deque(maxlen=_MAXLEN))
        # Live event-driven motion sessions, one per camera. Created when
        # a person/motion appears, written to disk + dropped when the camera
        # has been still for MOTION_TAIL_S.
        self._motion: dict[str, _MotionSession] = {}

    def feed(self, camera_id: str, ts: float, frame_bgr: np.ndarray) -> None:
        """Add a frame to the rolling buffer, throttled to CLIP_FPS."""
        if ts - self._last_feed[camera_id] < 1.0 / CLIP_FPS:
            return
        self._last_feed[camera_id] = ts
        ok, enc = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, 72])
        if ok:
            self._buf[camera_id].append(enc.tobytes())

    def mark_persons(
        self, camera_id: str, ts: float, person_ids: set[str] | list[str]
    ) -> None:
        """Record which identified persons were visible at this instant.
        Pipeline calls this every detection frame. Stale entries (>CLIP_SECONDS)
        are dropped lazily."""
        ids = frozenset(p for p in person_ids if p)
        window = self._persons_window[camera_id]
        window.append((ts, ids))
        cutoff = ts - CLIP_SECONDS
        while window and window[0][0] < cutoff:
            window.popleft()

    def _persons_in_window(self, camera_id: str) -> list[str]:
        out: set[str] = set()
        for _ts, ids in self._persons_window.get(camera_id, ()):
            out.update(ids)
        return sorted(out)

    def save(
        self, camera_id: str, label: str, person_id: str | None
    ) -> dict | None:
        """Flush the current buffer to disk as a clip. Returns metadata
        (now includes `person_ids` — everyone visible in the clip window)."""
        frames = list(self._buf.get(camera_id, ()))
        if len(frames) < 3:
            return None
        clip_id = f"clip_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        cdir = self.dir / clip_id
        cdir.mkdir(parents=True, exist_ok=True)
        for i, jpg in enumerate(frames):
            (cdir / f"frame_{i:04d}.jpg").write_bytes(jpg)
        person_ids = self._persons_in_window(camera_id)
        log.info(
            "saved clip %s (%d frames, cam=%s, persons=%s)",
            clip_id, len(frames), camera_id, person_ids or "[]",
        )
        return {
            "id": clip_id,
            "camera_id": camera_id,
            "label": label,
            "person_id": person_id,
            "frames": len(frames),
            "fps": CLIP_FPS,
            "person_ids": person_ids,
        }

    # ---- Event-driven motion session (the user-facing "Record on motion") --

    def update_motion(
        self,
        camera_id: str,
        ts: float,
        frame_bgr: np.ndarray,
        person_ids: set[str] | list[str],
        motion_present: bool,
        tail_seconds: float = MOTION_TAIL_S,
    ) -> dict | None:
        """Drive the event-driven motion clip for this camera. Call EVERY
        frame regardless of whether motion is present.

        Behaviour:
          - motion_present=True opens a session if none exists, extends it,
            and appends the frame (throttled to CLIP_FPS).
          - motion_present=False keeps appending tail footage for
            `tail_seconds` after the last motion, then closes the session.
            The caller (pipeline) drives this from the Settings slider —
            user-facing meaning: "stop recording N seconds after the last
            motion." If someone walks in during that tail, motion_present
            resets and the clip continues.
          - On close: writes frames to disk and returns clip metadata
            (including the union of person_ids seen during the session).
            Returns None if the session is still active or had too few
            frames to bother saving.
        """
        tail = max(1.0, float(tail_seconds or MOTION_TAIL_S))
        sess = self._motion.get(camera_id)
        if motion_present:
            if sess is None:
                sess = _MotionSession(ts)
                self._motion[camera_id] = sess
            sess.last_motion_ts = ts
            for pid in person_ids:
                if pid:
                    sess.person_ids.add(pid)
            self._maybe_append(sess, ts, frame_bgr)
            # Safety cap: super-long sustained motion still finalises.
            if ts - sess.start_ts > MOTION_MAX_S:
                return self._close_session(camera_id, sess)
            return None
        if sess is None:
            return None
        # Tail: keep recording for a moment so the "after" is captured.
        if ts - sess.last_motion_ts < tail:
            self._maybe_append(sess, ts, frame_bgr)
            return None
        return self._close_session(camera_id, sess)

    def _maybe_append(self, sess: _MotionSession, ts: float, frame_bgr: np.ndarray) -> None:
        if ts - sess.last_frame_ts < 1.0 / CLIP_FPS:
            return
        sess.last_frame_ts = ts
        ok, enc = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, 72])
        if ok:
            sess.frames.append(enc.tobytes())

    def _close_session(self, camera_id: str, sess: _MotionSession) -> dict | None:
        self._motion.pop(camera_id, None)
        if len(sess.frames) < 3:
            return None
        clip_id = f"clip_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        cdir = self.dir / clip_id
        cdir.mkdir(parents=True, exist_ok=True)
        for i, jpg in enumerate(sess.frames):
            (cdir / f"frame_{i:04d}.jpg").write_bytes(jpg)
        duration = sess.last_motion_ts - sess.start_ts
        person_ids = sorted(sess.person_ids)
        log.info(
            "motion clip %s (%d frames, %.1fs, cam=%s, persons=%s)",
            clip_id, len(sess.frames), duration, camera_id, person_ids or "[]",
        )
        return {
            "id": clip_id,
            "camera_id": camera_id,
            "label": f"Motion · {camera_id}",
            "person_id": None,
            "frames": len(sess.frames),
            "fps": CLIP_FPS,
            "person_ids": person_ids,
            "duration_s": duration,
        }
