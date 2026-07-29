"""Async accessors for the v2 intelligence tables.

Deliberately a *separate* class from :class:`~backend.persons.repository.PersonRepository`
so the two workstreams don't collide in one file. It shares the same aiosqlite
connection and the same write lock, so writes stay serialized across both.

Everything here is genuinely async (aiosqlite runs the sqlite calls on its own
thread) — none of it belongs in ``run_in_executor``.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any, Iterable, Sequence

import aiosqlite

log = logging.getLogger("aegis.intel.store")

INCIDENT_STATUSES = ("open", "acknowledged", "resolved", "dismissed")
SEVERITIES = ("info", "low", "medium", "high", "critical")
MODE_SOURCES = ("user", "schedule", "agent", "api")


def _json_dump(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return json.dumps(value)
    except (TypeError, ValueError) as exc:
        log.warning("intel: value not JSON-serialisable (%s): %r", exc, value)
        return None


def _json_load(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        log.warning("intel: corrupt JSON column (%s): %r", exc, raw)
        return default


def new_incident_id(ts: float | None = None) -> str:
    return f"inc_{int(ts or time.time())}_{uuid.uuid4().hex[:6]}"


def new_vehicle_id() -> str:
    return f"veh_{uuid.uuid4().hex[:8]}"


class IntelStore:
    """CRUD over ``incidents``/``transcripts``/``name_evidence``/``appearance``/
    ``vehicles``/``vehicle_sightings``/``face_views``/``mode_history``."""

    def __init__(self, conn: aiosqlite.Connection, lock) -> None:
        self.conn = conn
        self._lock = lock

    @classmethod
    def from_repository(cls, repo) -> "IntelStore":
        """Build a store that shares an existing PersonRepository's connection
        and write lock. This is the intended construction path — one sqlite
        connection per process, one lock serialising every writer."""
        lock = getattr(repo, "_lock", None)
        if lock is None:  # pragma: no cover - defensive
            raise TypeError(
                "IntelStore.from_repository needs a PersonRepository with a _lock"
            )
        return cls(repo.conn, lock)

    # -- internals ------------------------------------------------------

    async def _fetchall(self, sql: str, args: Sequence[Any] = ()) -> list[tuple]:
        cur = await self.conn.execute(sql, tuple(args))
        rows = await cur.fetchall()
        await cur.close()
        return list(rows)

    async def _fetchone(self, sql: str, args: Sequence[Any] = ()) -> tuple | None:
        cur = await self.conn.execute(sql, tuple(args))
        row = await cur.fetchone()
        await cur.close()
        return row

    # ================= incidents =================

    _INCIDENT_COLS = (
        "id,ts,kind,severity,title,detail,camera_id,person_ids,clip_id,zone,"
        "floor,mode,evidence,status,agent_notes,meta_json"
    )

    @staticmethod
    def _incident_row(r: tuple) -> dict:
        return {
            "id": r[0],
            "ts": r[1],
            "kind": r[2],
            "severity": r[3],
            "title": r[4],
            "detail": r[5],
            "camera_id": r[6],
            "person_ids": _json_load(r[7], []),
            "clip_id": r[8],
            "zone": r[9],
            "floor": r[10],
            "mode": r[11],
            "evidence": _json_load(r[12], []),
            "status": r[13],
            "agent_notes": _json_load(r[14], []),
            "meta": _json_load(r[15], {}),
        }

    async def add_incident(
        self,
        *,
        kind: str,
        severity: str,
        title: str,
        detail: str = "",
        camera_id: str | None = None,
        person_ids: Iterable[str] | None = None,
        clip_id: str | None = None,
        zone: str | None = None,
        floor: int | None = None,
        mode: str | None = None,
        evidence: Iterable[str] | None = None,
        status: str = "open",
        meta: dict | None = None,
        incident_id: str | None = None,
        ts: float | None = None,
    ) -> str:
        if severity not in SEVERITIES:
            raise ValueError(f"bad severity {severity!r}; expected one of {SEVERITIES}")
        if status not in INCIDENT_STATUSES:
            raise ValueError(f"bad status {status!r}; expected one of {INCIDENT_STATUSES}")
        when = float(ts if ts is not None else time.time())
        iid = incident_id or new_incident_id(when)
        async with self._lock:
            await self.conn.execute(
                f"INSERT INTO incidents({self._INCIDENT_COLS}) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    iid, when, kind, severity, title, detail, camera_id,
                    _json_dump(list(person_ids or [])), clip_id, zone,
                    None if floor is None else int(floor), mode,
                    _json_dump(list(evidence or [])), status,
                    _json_dump([]), _json_dump(meta or {}),
                ),
            )
            await self.conn.commit()
        return iid

    async def get_incident(self, incident_id: str) -> dict | None:
        row = await self._fetchone(
            f"SELECT {self._INCIDENT_COLS} FROM incidents WHERE id=?", (incident_id,)
        )
        return self._incident_row(row) if row else None

    async def list_incidents(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        since: float | None = None,
        person_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        where: list[str] = []
        args: list[Any] = []
        if status:
            where.append("status=?")
            args.append(status)
        if kind:
            where.append("kind=?")
            args.append(kind)
        if since is not None:
            where.append("ts>=?")
            args.append(float(since))
        if person_id:
            where.append("person_ids LIKE ?")
            args.append(f'%"{person_id}"%')
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        args.append(int(limit))
        rows = await self._fetchall(
            f"SELECT {self._INCIDENT_COLS} FROM incidents{clause} ORDER BY ts DESC LIMIT ?",
            args,
        )
        return [self._incident_row(r) for r in rows]

    async def incidents_for_person(self, person_id: str, limit: int = 50) -> list[dict]:
        return await self.list_incidents(person_id=person_id, limit=limit)

    async def set_incident_status(self, incident_id: str, status: str) -> bool:
        if status not in INCIDENT_STATUSES:
            raise ValueError(f"bad status {status!r}; expected one of {INCIDENT_STATUSES}")
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE incidents SET status=? WHERE id=?", (status, incident_id)
            )
            changed = cur.rowcount
            await cur.close()
            await self.conn.commit()
        return bool(changed)

    async def append_incident_note(
        self, incident_id: str, note: str, *, author: str = "agent"
    ) -> bool:
        """Append to the incident's ``agent_notes`` JSON list. Read-modify-write
        inside the shared write lock so two agents can't clobber each other."""
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT agent_notes FROM incidents WHERE id=?", (incident_id,)
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                return False
            notes = _json_load(row[0], [])
            if not isinstance(notes, list):
                notes = []
            notes.append({"ts": time.time(), "author": author, "note": note})
            await self.conn.execute(
                "UPDATE incidents SET agent_notes=? WHERE id=?",
                (_json_dump(notes), incident_id),
            )
            await self.conn.commit()
        return True

    async def incident_counts(self) -> dict[str, int]:
        rows = await self._fetchall("SELECT status, COUNT(*) FROM incidents GROUP BY status")
        return {str(r[0]): int(r[1]) for r in rows}

    # ================= transcripts =================

    async def add_transcript(
        self,
        *,
        text: str,
        ts: float | None = None,
        camera_id: str | None = None,
        source: str | None = None,
        confidence: float | None = None,
        speaker_person_id: str | None = None,
        duration_s: float | None = None,
        audio_path: str | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO transcripts(ts,camera_id,source,text,confidence,"
                "speaker_person_id,duration_s,audio_path) VALUES (?,?,?,?,?,?,?,?)",
                (
                    float(ts if ts is not None else time.time()), camera_id, source,
                    text, confidence, speaker_person_id, duration_s, audio_path,
                ),
            )
            tid = cur.lastrowid
            await cur.close()
            await self.conn.commit()
        return int(tid or 0)

    @staticmethod
    def _transcript_row(r: tuple) -> dict:
        return {
            "id": r[0], "ts": r[1], "camera_id": r[2], "source": r[3],
            "text": r[4], "confidence": r[5], "speaker_person_id": r[6],
            "duration_s": r[7], "audio_path": r[8],
        }

    _TRANSCRIPT_COLS = (
        "id,ts,camera_id,source,text,confidence,speaker_person_id,duration_s,audio_path"
    )

    async def recent_transcripts(
        self, limit: int = 50, *, since: float | None = None
    ) -> list[dict]:
        if since is None:
            rows = await self._fetchall(
                f"SELECT {self._TRANSCRIPT_COLS} FROM transcripts ORDER BY ts DESC LIMIT ?",
                (int(limit),),
            )
        else:
            rows = await self._fetchall(
                f"SELECT {self._TRANSCRIPT_COLS} FROM transcripts WHERE ts>=? "
                "ORDER BY ts DESC LIMIT ?",
                (float(since), int(limit)),
            )
        return [self._transcript_row(r) for r in rows]

    async def search_transcripts(self, query: str, limit: int = 50) -> list[dict]:
        """Case-insensitive substring search. No FTS index: transcript volume
        on a home system is tiny, and LIKE keeps the schema migration-free."""
        rows = await self._fetchall(
            f"SELECT {self._TRANSCRIPT_COLS} FROM transcripts "
            "WHERE lower(text) LIKE ? ORDER BY ts DESC LIMIT ?",
            (f"%{query.lower()}%", int(limit)),
        )
        return [self._transcript_row(r) for r in rows]

    async def transcripts_for_person(self, person_id: str, limit: int = 50) -> list[dict]:
        rows = await self._fetchall(
            f"SELECT {self._TRANSCRIPT_COLS} FROM transcripts "
            "WHERE speaker_person_id=? ORDER BY ts DESC LIMIT ?",
            (person_id, int(limit)),
        )
        return [self._transcript_row(r) for r in rows]

    async def transcripts_between(self, start: float, end: float) -> list[dict]:
        rows = await self._fetchall(
            f"SELECT {self._TRANSCRIPT_COLS} FROM transcripts "
            "WHERE ts>=? AND ts<=? ORDER BY ts ASC",
            (float(start), float(end)),
        )
        return [self._transcript_row(r) for r in rows]

    async def set_transcript_speaker(self, transcript_id: int, person_id: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE transcripts SET speaker_person_id=? WHERE id=?",
                (person_id, int(transcript_id)),
            )
            await self.conn.commit()

    async def prune_transcripts(self, older_than_days: float) -> list[str]:
        """Delete transcript rows older than N days; returns the audio file
        paths that were referenced so the caller can unlink them."""
        if older_than_days <= 0:
            return []
        cutoff = time.time() - older_than_days * 86400
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT audio_path FROM transcripts WHERE ts < ? AND audio_path IS NOT NULL",
                (cutoff,),
            )
            rows = await cur.fetchall()
            await cur.close()
            await self.conn.execute("DELETE FROM transcripts WHERE ts < ?", (cutoff,))
            await self.conn.commit()
        return [r[0] for r in rows if r[0]]

    # ================= name evidence =================

    async def add_name_evidence(
        self,
        *,
        name: str,
        person_id: str | None = None,
        source: str = "speech",
        confidence: float | None = None,
        transcript_id: int | None = None,
        note: str | None = None,
        ts: float | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO name_evidence(ts,person_id,name,source,confidence,"
                "transcript_id,note) VALUES (?,?,?,?,?,?,?)",
                (
                    float(ts if ts is not None else time.time()), person_id, name,
                    source, confidence, transcript_id, note,
                ),
            )
            nid = cur.lastrowid
            await cur.close()
            await self.conn.commit()
        return int(nid or 0)

    async def name_evidence_for(self, person_id: str, limit: int = 50) -> list[dict]:
        rows = await self._fetchall(
            "SELECT id,ts,person_id,name,source,confidence,transcript_id,note "
            "FROM name_evidence WHERE person_id=? ORDER BY ts DESC LIMIT ?",
            (person_id, int(limit)),
        )
        return [
            {"id": r[0], "ts": r[1], "person_id": r[2], "name": r[3],
             "source": r[4], "confidence": r[5], "transcript_id": r[6], "note": r[7]}
            for r in rows
        ]

    async def recent_name_evidence(self, limit: int = 50) -> list[dict]:
        rows = await self._fetchall(
            "SELECT id,ts,person_id,name,source,confidence,transcript_id,note "
            "FROM name_evidence ORDER BY ts DESC LIMIT ?",
            (int(limit),),
        )
        return [
            {"id": r[0], "ts": r[1], "person_id": r[2], "name": r[3],
             "source": r[4], "confidence": r[5], "transcript_id": r[6], "note": r[7]}
            for r in rows
        ]

    # ================= appearance =================

    _APPEARANCE_COLS = (
        "id,ts,person_id,camera_id,track_id,upper_color,lower_color,upper_lab,"
        "lower_lab,height_m,face_covered,covering_kind,accessories,meta_json"
    )

    @staticmethod
    def _appearance_row(r: tuple) -> dict:
        return {
            "id": r[0], "ts": r[1], "person_id": r[2], "camera_id": r[3],
            "track_id": r[4], "upper_color": r[5], "lower_color": r[6],
            "upper_lab": _json_load(r[7], None), "lower_lab": _json_load(r[8], None),
            "height_m": r[9], "face_covered": bool(r[10]), "covering_kind": r[11],
            "accessories": _json_load(r[12], []), "meta": _json_load(r[13], {}),
        }

    async def add_appearance(
        self,
        *,
        person_id: str | None,
        camera_id: str | None = None,
        track_id: int | None = None,
        upper_color: str | None = None,
        lower_color: str | None = None,
        upper_lab: Sequence[float] | None = None,
        lower_lab: Sequence[float] | None = None,
        height_m: float | None = None,
        face_covered: bool = False,
        covering_kind: str | None = None,
        accessories: Iterable[str] | None = None,
        meta: dict | None = None,
        ts: float | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO appearance(ts,person_id,camera_id,track_id,upper_color,"
                "lower_color,upper_lab,lower_lab,height_m,face_covered,covering_kind,"
                "accessories,meta_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    float(ts if ts is not None else time.time()), person_id, camera_id,
                    None if track_id is None else int(track_id),
                    upper_color, lower_color,
                    _json_dump(list(upper_lab) if upper_lab is not None else None),
                    _json_dump(list(lower_lab) if lower_lab is not None else None),
                    height_m, 1 if face_covered else 0, covering_kind,
                    _json_dump(list(accessories or [])), _json_dump(meta or {}),
                ),
            )
            aid = cur.lastrowid
            await cur.close()
            await self.conn.commit()
        return int(aid or 0)

    async def appearance_for(self, person_id: str, limit: int = 200) -> list[dict]:
        rows = await self._fetchall(
            f"SELECT {self._APPEARANCE_COLS} FROM appearance WHERE person_id=? "
            "ORDER BY ts DESC LIMIT ?",
            (person_id, int(limit)),
        )
        return [self._appearance_row(r) for r in rows]

    async def recent_appearance(self, limit: int = 100) -> list[dict]:
        rows = await self._fetchall(
            f"SELECT {self._APPEARANCE_COLS} FROM appearance ORDER BY ts DESC LIMIT ?",
            (int(limit),),
        )
        return [self._appearance_row(r) for r in rows]

    # ================= vehicles =================

    _VEHICLE_COLS = (
        "id,first_seen,last_seen,plate,plate_confidence,make,model,color,"
        "body_type,notes,flagged"
    )

    @staticmethod
    def _vehicle_row(r: tuple) -> dict:
        return {
            "id": r[0], "first_seen": r[1], "last_seen": r[2], "plate": r[3],
            "plate_confidence": r[4], "make": r[5], "model": r[6], "color": r[7],
            "body_type": r[8], "notes": r[9], "flagged": bool(r[10]),
        }

    async def upsert_vehicle(
        self,
        *,
        vehicle_id: str | None = None,
        plate: str | None = None,
        plate_confidence: float | None = None,
        make: str | None = None,
        model: str | None = None,
        color: str | None = None,
        body_type: str | None = None,
        notes: str | None = None,
        flagged: bool | None = None,
        ts: float | None = None,
    ) -> str:
        """Insert or update a vehicle. Only non-None fields are written, so a
        sighting with no plate never wipes a plate learned earlier."""
        now = float(ts if ts is not None else time.time())
        async with self._lock:
            vid = vehicle_id
            if vid is None and plate:
                cur = await self.conn.execute(
                    "SELECT id FROM vehicles WHERE plate=?", (plate,)
                )
                row = await cur.fetchone()
                await cur.close()
                vid = row[0] if row else None
            if vid is None:
                vid = new_vehicle_id()
            cur = await self.conn.execute("SELECT id FROM vehicles WHERE id=?", (vid,))
            exists = await cur.fetchone()
            await cur.close()
            if exists is None:
                await self.conn.execute(
                    f"INSERT INTO vehicles({self._VEHICLE_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (vid, now, now, plate, plate_confidence, make, model, color,
                     body_type, notes or "", 1 if flagged else 0),
                )
            else:
                sets = ["last_seen=?"]
                args: list[Any] = [now]
                for col, val in (
                    ("plate", plate), ("plate_confidence", plate_confidence),
                    ("make", make), ("model", model), ("color", color),
                    ("body_type", body_type), ("notes", notes),
                ):
                    if val is not None:
                        sets.append(f"{col}=?")
                        args.append(val)
                if flagged is not None:
                    sets.append("flagged=?")
                    args.append(1 if flagged else 0)
                args.append(vid)
                await self.conn.execute(
                    f"UPDATE vehicles SET {','.join(sets)} WHERE id=?", args
                )
            await self.conn.commit()
        return vid

    async def get_vehicle(self, vehicle_id: str) -> dict | None:
        row = await self._fetchone(
            f"SELECT {self._VEHICLE_COLS} FROM vehicles WHERE id=?", (vehicle_id,)
        )
        return self._vehicle_row(row) if row else None

    async def find_vehicle_by_plate(self, plate: str) -> dict | None:
        row = await self._fetchone(
            f"SELECT {self._VEHICLE_COLS} FROM vehicles WHERE plate=?", (plate,)
        )
        return self._vehicle_row(row) if row else None

    async def list_vehicles(self, limit: int = 100) -> list[dict]:
        rows = await self._fetchall(
            f"SELECT {self._VEHICLE_COLS} FROM vehicles ORDER BY last_seen DESC LIMIT ?",
            (int(limit),),
        )
        return [self._vehicle_row(r) for r in rows]

    async def add_vehicle_sighting(
        self,
        *,
        vehicle_id: str | None,
        camera_id: str | None = None,
        clip_id: str | None = None,
        capture_path: str | None = None,
        plate_text: str | None = None,
        plate_confidence: float | None = None,
        meta: dict | None = None,
        ts: float | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO vehicle_sightings(ts,vehicle_id,camera_id,clip_id,"
                "capture_path,plate_text,plate_confidence,meta_json) VALUES (?,?,?,?,?,?,?,?)",
                (
                    float(ts if ts is not None else time.time()), vehicle_id, camera_id,
                    clip_id, capture_path, plate_text, plate_confidence,
                    _json_dump(meta or {}),
                ),
            )
            sid = cur.lastrowid
            await cur.close()
            await self.conn.commit()
        return int(sid or 0)

    async def vehicle_sightings(self, vehicle_id: str, limit: int = 100) -> list[dict]:
        rows = await self._fetchall(
            "SELECT id,ts,vehicle_id,camera_id,clip_id,capture_path,plate_text,"
            "plate_confidence,meta_json FROM vehicle_sightings WHERE vehicle_id=? "
            "ORDER BY ts DESC LIMIT ?",
            (vehicle_id, int(limit)),
        )
        return [
            {"id": r[0], "ts": r[1], "vehicle_id": r[2], "camera_id": r[3],
             "clip_id": r[4], "capture_path": r[5], "plate_text": r[6],
             "plate_confidence": r[7], "meta": _json_load(r[8], {})}
            for r in rows
        ]

    async def last_vehicle_sighting(self, vehicle_id: str) -> dict | None:
        rows = await self.vehicle_sightings(vehicle_id, limit=1)
        return rows[0] if rows else None

    # ================= face views =================

    _FACE_VIEW_COLS = "id,person_id,capture_path,yaw,pitch,roll,quality,bin,ts"

    @staticmethod
    def _face_view_row(r: tuple) -> dict:
        return {
            "id": r[0], "person_id": r[1], "capture_path": r[2], "yaw": r[3],
            "pitch": r[4], "roll": r[5], "quality": r[6], "bin": r[7], "ts": r[8],
        }

    async def upsert_face_view(
        self,
        *,
        person_id: str,
        capture_path: str,
        bin_name: str,
        yaw: float | None = None,
        pitch: float | None = None,
        roll: float | None = None,
        quality: float = 0.0,
        ts: float | None = None,
    ) -> tuple[int, bool]:
        """Keep only the best-quality view per (person, bin).

        Returns ``(row_id, replaced)`` — ``replaced`` is False when the
        incoming view lost to the one already stored (nothing was written).
        """
        now = float(ts if ts is not None else time.time())
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT id, quality FROM face_views WHERE person_id=? AND bin=?",
                (person_id, bin_name),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is not None:
                if float(row[1] or 0.0) >= float(quality):
                    return int(row[0]), False
                await self.conn.execute(
                    "UPDATE face_views SET capture_path=?,yaw=?,pitch=?,roll=?,"
                    "quality=?,ts=? WHERE id=?",
                    (capture_path, yaw, pitch, roll, float(quality), now, row[0]),
                )
                await self.conn.commit()
                return int(row[0]), True
            cur = await self.conn.execute(
                "INSERT INTO face_views(person_id,capture_path,yaw,pitch,roll,"
                "quality,bin,ts) VALUES (?,?,?,?,?,?,?,?)",
                (person_id, capture_path, yaw, pitch, roll, float(quality), bin_name, now),
            )
            fid = cur.lastrowid
            await cur.close()
            await self.conn.commit()
        return int(fid or 0), True

    async def face_views_for(self, person_id: str) -> list[dict]:
        rows = await self._fetchall(
            f"SELECT {self._FACE_VIEW_COLS} FROM face_views WHERE person_id=? "
            "ORDER BY bin ASC",
            (person_id,),
        )
        return [self._face_view_row(r) for r in rows]

    async def clear_face_views(self, person_id: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "DELETE FROM face_views WHERE person_id=?", (person_id,)
            )
            await self.conn.commit()

    # ================= fitted head models =================
    #
    # One row per person recording the last build and, crucially, *what it was
    # built from*: without that, "would a rebuild change anything?" can only be
    # guessed at, and the auto-refresh would either rebuild constantly or never.

    _FACE_MODEL_DDL = (
        "CREATE TABLE IF NOT EXISTS face_models ("
        "  person_id TEXT PRIMARY KEY,"
        "  last_built REAL,"
        "  last_attempt REAL,"
        "  content_hash TEXT,"
        "  view_ids TEXT,"
        "  built_from TEXT,"
        "  glb_path TEXT,"
        "  model_json TEXT"
        ")"
    )

    #: Set of connection ids whose face_models table has been ensured. The DDL
    #: is idempotent and cheap, but this keeps it off every single call.
    _face_model_ready: set[int] = set()

    async def ensure_face_model_table(self) -> None:
        """Create ``face_models`` if it is not there yet.

        Uses the shared :func:`backend.persons.db.migrate` helper, so a genuine
        failure (locked DB, disk full, typo) is logged and re-raised rather
        than swallowed into a silently missing table.
        """
        key = id(self.conn)
        if key in self._face_model_ready:
            return
        from ..persons.db import migrate

        async with self._lock:
            await migrate(self.conn, self._FACE_MODEL_DDL, expect_duplicate=True)
            await self.conn.commit()
        self._face_model_ready.add(key)

    async def get_face_model(self, person_id: str) -> dict | None:
        await self.ensure_face_model_table()
        row = await self._fetchone(
            "SELECT person_id,last_built,last_attempt,content_hash,view_ids,"
            "built_from,glb_path,model_json FROM face_models WHERE person_id=?",
            (person_id,),
        )
        if row is None:
            return None
        return {
            "person_id": row[0],
            "last_built": row[1],
            "last_attempt": row[2],
            "content_hash": row[3],
            "view_ids": _json_load(row[4], []),
            "built_from": _json_load(row[5], {}),
            "glb_path": row[6],
            "model": _json_load(row[7], None),
        }

    async def save_face_model(
        self,
        *,
        person_id: str,
        content_hash: str,
        built_from: dict,
        view_ids: Sequence[Any],
        glb_path: str | None,
        model: dict | None,
        ts: float | None = None,
    ) -> None:
        await self.ensure_face_model_table()
        now = float(ts if ts is not None else time.time())
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO face_models(person_id,last_built,last_attempt,"
                "content_hash,view_ids,built_from,glb_path,model_json) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(person_id) DO UPDATE SET "
                "last_built=excluded.last_built,last_attempt=excluded.last_attempt,"
                "content_hash=excluded.content_hash,view_ids=excluded.view_ids,"
                "built_from=excluded.built_from,glb_path=excluded.glb_path,"
                "model_json=excluded.model_json",
                (
                    person_id, now, now, content_hash, _json_dump(list(view_ids)),
                    _json_dump(built_from), glb_path, _json_dump(model),
                ),
            )
            await self.conn.commit()

    async def touch_face_model_attempt(
        self, person_id: str, ts: float | None = None
    ) -> None:
        """Record that a refresh was *attempted*, whatever came of it.

        Written before the work starts, so a build that crashes still burns the
        cooldown instead of being retried on every single capture.
        """
        await self.ensure_face_model_table()
        now = float(ts if ts is not None else time.time())
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO face_models(person_id,last_attempt) VALUES (?,?) "
                "ON CONFLICT(person_id) DO UPDATE SET last_attempt=excluded.last_attempt",
                (person_id, now),
            )
            await self.conn.commit()

    async def clear_face_model(self, person_id: str) -> None:
        await self.ensure_face_model_table()
        async with self._lock:
            await self.conn.execute(
                "DELETE FROM face_models WHERE person_id=?", (person_id,)
            )
            await self.conn.commit()

    # ================= mode history =================

    async def add_mode_change(
        self,
        *,
        mode: str,
        source: str = "user",
        note: str | None = None,
        ts: float | None = None,
    ) -> int:
        if source not in MODE_SOURCES:
            raise ValueError(f"bad mode source {source!r}; expected one of {MODE_SOURCES}")
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO mode_history(ts,mode,source,note) VALUES (?,?,?,?)",
                (float(ts if ts is not None else time.time()), mode, source, note),
            )
            mid = cur.lastrowid
            await cur.close()
            await self.conn.commit()
        return int(mid or 0)

    async def recent_mode_history(self, limit: int = 200) -> list[dict]:
        rows = await self._fetchall(
            "SELECT id,ts,mode,source,note FROM mode_history ORDER BY ts DESC LIMIT ?",
            (int(limit),),
        )
        return [
            {"id": r[0], "ts": r[1], "mode": r[2], "source": r[3], "note": r[4]}
            for r in rows
        ]

    async def current_mode(self) -> dict | None:
        rows = await self.recent_mode_history(limit=1)
        return rows[0] if rows else None
