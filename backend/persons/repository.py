"""CRUD + business rules over the persons SQLite DB."""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Iterable

import aiosqlite
import numpy as np

from ..schemas import EventLevel, PersonProfile
from .db import open_db
from .models import PersonRecord

log = logging.getLogger("aegis.repo")


def _emb_to_bytes(emb: np.ndarray) -> bytes:
    return emb.astype(np.float32).tobytes()


def _bytes_to_emb(b: bytes) -> np.ndarray:
    return np.frombuffer(b, dtype=np.float32)


class PersonRepository:
    """Holds the DB connection and an asyncio.Lock for write serialization."""

    def __init__(self, conn: aiosqlite.Connection):
        self.conn = conn
        # Row supports BOTH integer indexing (what the existing tuple-unpacking
        # queries below rely on) and name access (what the newer subsystems
        # use), so turning it on is backwards compatible.
        self.conn.row_factory = aiosqlite.Row
        self._lock = asyncio.Lock()

    @classmethod
    async def create(cls, db_path: Path) -> "PersonRepository":
        conn = await open_db(db_path)
        return cls(conn)

    async def close(self) -> None:
        await self.conn.close()

    # --- Generic access -------------------------------------------------
    # Subsystems that own their own tables (incidents, intel, transcripts)
    # share this connection and lock rather than opening their own, so there
    # is exactly one writer path into the database.

    async def query(self, sql: str, args: tuple = ()) -> list:
        """Read rows. Returns aiosqlite.Row objects (mapping access by name)."""
        cur = await self.conn.execute(sql, args)
        rows = await cur.fetchall()
        await cur.close()
        return list(rows)

    async def query_one(self, sql: str, args: tuple = ()):
        rows = await self.query(sql, args)
        return rows[0] if rows else None

    async def execute_write(self, sql: str, args: tuple = ()) -> int:
        """Run a write under the shared lock. Returns lastrowid."""
        async with self._lock:
            cur = await self.conn.execute(sql, args)
            await self.conn.commit()
            rowid = cur.lastrowid
            await cur.close()
            return rowid or 0

    async def execute_many(self, sql: str, rows: list[tuple]) -> None:
        if not rows:
            return
        async with self._lock:
            await self.conn.executemany(sql, rows)
            await self.conn.commit()

    # --- Persons ---

    async def all_persons(self) -> list[PersonRecord]:
        cur = await self.conn.execute(
            "SELECT id,name,status,embedding,visit_count,first_seen,last_seen,flagged,notes FROM persons"
        )
        rows = await cur.fetchall()
        await cur.close()
        out = []
        for r in rows:
            out.append(
                PersonRecord(
                    id=r[0],
                    name=r[1],
                    status=r[2],
                    embedding=_bytes_to_emb(r[3]),
                    visit_count=r[4],
                    first_seen=r[5],
                    last_seen=r[6],
                    flagged=bool(r[7]),
                    notes=r[8],
                )
            )
        return out

    async def get(self, person_id: str) -> PersonRecord | None:
        cur = await self.conn.execute(
            "SELECT id,name,status,embedding,visit_count,first_seen,last_seen,flagged,notes FROM persons WHERE id=?",
            (person_id,),
        )
        r = await cur.fetchone()
        await cur.close()
        if not r:
            return None
        return PersonRecord(
            id=r[0],
            name=r[1],
            status=r[2],
            embedding=_bytes_to_emb(r[3]),
            visit_count=r[4],
            first_seen=r[5],
            last_seen=r[6],
            flagged=bool(r[7]),
            notes=r[8],
        )

    async def upsert_known(self, name: str, embedding: np.ndarray, status: str = "known") -> str:
        """Idempotent insert of a labelled person from /known_persons or /watchlist."""
        person_id = f"{status[:3]}_{name.lower().replace(' ', '_')}"
        now = time.time()
        async with self._lock:
            cur = await self.conn.execute("SELECT id FROM persons WHERE id=?", (person_id,))
            existing = await cur.fetchone()
            await cur.close()
            if existing:
                await self.conn.execute(
                    "UPDATE persons SET embedding=?, status=?, name=? WHERE id=?",
                    (_emb_to_bytes(embedding), status, name, person_id),
                )
            else:
                await self.conn.execute(
                    "INSERT INTO persons(id,name,status,embedding,visit_count,first_seen,last_seen) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (person_id, name, status, _emb_to_bytes(embedding), 0, now, now),
                )
            await self.conn.commit()
        return person_id

    async def create_unknown(self, embedding: np.ndarray) -> str:
        person_id = f"unk_{uuid.uuid4().hex[:8]}"
        now = time.time()
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO persons(id,name,status,embedding,visit_count,first_seen,last_seen) "
                "VALUES (?,?,?,?,?,?,?)",
                (person_id, f"UNKNOWN_{person_id[-4:].upper()}", "unknown",
                 _emb_to_bytes(embedding), 1, now, now),
            )
            await self.conn.commit()
        return person_id

    async def purge_faceless_unknowns(self) -> dict:
        """Delete unknown profiles that never had a face.

        These were created by an older rule that turned any body crop into a
        person when no face was available. The person detector's false
        positives — carpet, walls, worktops — all became "people" that way,
        and a record with no face is not an identity: nothing can ever match
        it, so it can only ever be noise.

        Deliberately conservative. A profile is only removed when ALL of these
        hold, so nothing the user has touched or that carries real evidence is
        ever lost:
          * status is 'unknown' (never household or watchlist)
          * it still has its auto-generated UNKNOWN_xxxx name — renaming is the
            user saying "this is a real person", and `rename` does not change
            status, so checking status alone would delete named people
          * it is not flagged and not marked family
          * its primary embedding is the all-zero placeholder
          * it has no face embeddings and no face captures
        """
        rows = await self.query(
            """
            SELECT p.id, p.name, p.embedding
            FROM persons p
            WHERE p.status = 'unknown'
              AND COALESCE(p.flagged, 0) = 0
              AND COALESCE(p.is_family, 0) = 0
              AND (p.name IS NULL OR p.name = '' OR p.name LIKE 'UNKNOWN|_%' ESCAPE '|')
              AND NOT EXISTS (SELECT 1 FROM face_embeddings f WHERE f.person_id = p.id)
              AND NOT EXISTS (
                    SELECT 1 FROM screenshots s
                    WHERE s.person_id = p.id AND s.kind = 'face'
              )
            """
        )
        removed: list[dict] = []
        for row in rows:
            emb = _bytes_to_emb(row["embedding"]) if row["embedding"] else None
            if emb is None or emb.size == 0 or float(np.abs(emb).max()) > 0.0:
                # Has a real primary embedding — a genuine face was seen once.
                continue
            paths = await self.query(
                "SELECT path FROM screenshots WHERE person_id = ?", (row["id"],)
            )
            removed.append({
                "id": row["id"],
                "name": row["name"],
                "paths": [p["path"] for p in paths],
            })

        for entry in removed:
            async with self._lock:
                await self.conn.execute(
                    "DELETE FROM screenshots WHERE person_id = ?", (entry["id"],)
                )
                await self.conn.execute(
                    "DELETE FROM persons WHERE id = ?", (entry["id"],)
                )
                await self.conn.commit()

        if removed:
            log.info("purged %d faceless unknown profile(s)", len(removed))
        return {"removed": len(removed), "profiles": removed}

    async def create_unknown_blank(self) -> str:
        """Create an unknown profile with NO usable face embedding — for
        fully-masked encounters where we only have body evidence. They show in
        People as evidence; they don't participate in face matching.

        The `embedding` column is BLOB NOT NULL, so we store a ZERO vector
        rather than NULL (the old NULL insert raised a NOT NULL constraint
        error on every masked person, spamming the log and leaking the staged
        buffer). A zero vector reads back fine and cosine-matches to 0 against
        any real face, so it can never be falsely recognised."""
        person_id = f"unk_{uuid.uuid4().hex[:8]}"
        now = time.time()
        blank = np.zeros(512, dtype=np.float32)
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO persons(id,name,status,embedding,visit_count,first_seen,last_seen) "
                "VALUES (?,?,?,?,?,?,?)",
                (person_id, f"UNKNOWN_{person_id[-4:].upper()}", "unknown",
                 _emb_to_bytes(blank), 1, now, now),
            )
            await self.conn.commit()
        return person_id

    async def touch(self, person_id: str, *, embedding: np.ndarray | None = None) -> None:
        """Bump last_seen. The ``embedding`` arg is intentionally ignored — a
        person's primary embedding is immutable after creation; live faces
        only ever enrich the separate (conservative) gallery, never the
        primary. Blending the primary per-frame drifted identities."""
        async with self._lock:
            await self.conn.execute(
                "UPDATE persons SET last_seen=? WHERE id=?", (time.time(), person_id)
            )
            await self.conn.commit()

    async def register_visit(self, person_id: str) -> int:
        """Increment visit_count; return new count. Promotes to repeat_unknown at 2+ for unknowns."""
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE persons SET visit_count=visit_count+1, last_seen=? WHERE id=? RETURNING visit_count, status",
                (time.time(), person_id),
            )
            row = await cur.fetchone()
            await cur.close()
            if row is None:
                await self.conn.commit()
                return 0
            count, status = row[0], row[1]
            if status == "unknown" and count >= 2:
                await self.conn.execute(
                    "UPDATE persons SET status='repeat_unknown', flagged=1 WHERE id=?",
                    (person_id,),
                )
            await self.conn.commit()
            return int(count)

    async def promote_watchlist(self, person_id: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE persons SET status='watchlist', flagged=1 WHERE id=?", (person_id,)
            )
            await self.conn.commit()

    # --- Face embedding gallery (multi-embedding per person) ---

    async def add_embedding(
        self, person_id: str, emb: np.ndarray, max_per_person: int = 14
    ) -> None:
        """Append an embedding to a person's gallery, capped to the newest N.
        Near-identical embeddings are skipped so the gallery stays diverse."""
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT embedding FROM face_embeddings WHERE person_id=?",
                (person_id,),
            )
            existing = await cur.fetchall()
            await cur.close()
            for (blob,) in existing:
                ev = _bytes_to_emb(blob)
                if ev.shape == emb.shape:
                    na = float(np.linalg.norm(ev)) or 1.0
                    nb = float(np.linalg.norm(emb)) or 1.0
                    if float(np.dot(ev, emb) / (na * nb)) > 0.97:
                        return  # redundant — skip
            await self.conn.execute(
                "INSERT INTO face_embeddings(person_id,embedding,ts) VALUES (?,?,?)",
                (person_id, _emb_to_bytes(emb), time.time()),
            )
            await self.conn.execute(
                "DELETE FROM face_embeddings WHERE person_id=? AND id NOT IN ("
                "  SELECT id FROM face_embeddings WHERE person_id=? "
                "  ORDER BY ts DESC LIMIT ?)",
                (person_id, person_id, max_per_person),
            )
            await self.conn.commit()

    async def embedding_gallery(self) -> list[tuple[str, np.ndarray]]:
        """All extra embeddings as (person_id, vector) for matching."""
        cur = await self.conn.execute(
            "SELECT person_id, embedding FROM face_embeddings"
        )
        rows = await cur.fetchall()
        await cur.close()
        return [(r[0], _bytes_to_emb(r[1])) for r in rows]

    async def embedding_count(self, person_id: str) -> int:
        cur = await self.conn.execute(
            "SELECT COUNT(*) FROM face_embeddings WHERE person_id=?", (person_id,)
        )
        r = await cur.fetchone()
        await cur.close()
        return int(r[0] or 0)

    async def merge_persons(self, source_id: str, target_id: str) -> None:
        """Fold ``source_id`` into ``target_id``: move embeddings, screenshots,
        events, zone-visits, then delete the source. Used to combine duplicate
        profiles of the same person."""
        if source_id == target_id:
            return
        async with self._lock:
            # The source's primary embedding becomes a gallery entry on target.
            cur = await self.conn.execute(
                "SELECT embedding FROM persons WHERE id=?", (source_id,)
            )
            row = await cur.fetchone()
            await cur.close()
            if row:
                await self.conn.execute(
                    "INSERT INTO face_embeddings(person_id,embedding,ts) VALUES (?,?,?)",
                    (target_id, row[0], time.time()),
                )
            await self.conn.execute(
                "UPDATE face_embeddings SET person_id=? WHERE person_id=?",
                (target_id, source_id),
            )
            await self.conn.execute(
                "UPDATE screenshots SET person_id=? WHERE person_id=?",
                (target_id, source_id),
            )
            await self.conn.execute(
                "UPDATE events SET person_id=? WHERE person_id=?",
                (target_id, source_id),
            )
            await self.conn.execute(
                "UPDATE zone_visits SET person_id=? WHERE person_id=?",
                (target_id, source_id),
            )
            await self.conn.execute(
                "UPDATE persons SET visit_count = visit_count + "
                "(SELECT visit_count FROM persons WHERE id=?) WHERE id=?",
                (source_id, target_id),
            )
            await self.conn.execute("DELETE FROM persons WHERE id=?", (source_id,))
            # Cap the merged gallery.
            await self.conn.execute(
                "DELETE FROM face_embeddings WHERE person_id=? AND id NOT IN ("
                "  SELECT id FROM face_embeddings WHERE person_id=? "
                "  ORDER BY ts DESC LIMIT 12)",
                (target_id, target_id),
            )
            await self.conn.commit()

    async def rename(self, person_id: str, name: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE persons SET name=? WHERE id=?", (name, person_id)
            )
            await self.conn.commit()

    # --- Data management (Settings tab) ---

    async def clear_events(self) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM events")
            await self.conn.commit()

    async def clear_heatmap(self) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM heatmap_cells")
            await self.conn.execute("DELETE FROM zone_visits")
            await self.conn.commit()

    # --- Alert clips ---

    async def add_clip(
        self,
        clip_id: str,
        camera_id: str,
        label: str,
        person_id: str | None,
        frames: int,
        fps: float,
        person_ids: list[str] | None = None,
    ) -> None:
        ids_json = json.dumps(person_ids or [])
        async with self._lock:
            await self.conn.execute(
                "INSERT OR REPLACE INTO clips(id,ts,camera_id,label,person_id,frames,fps,person_ids) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (clip_id, time.time(), camera_id, label, person_id, frames, fps, ids_json),
            )
            await self.conn.commit()

    async def recent_clips(self, limit: int = 40) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT id,ts,camera_id,label,person_id,frames,fps,person_ids FROM clips "
            "WHERE deleted_ts IS NULL ORDER BY ts DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [
            {
                "id": r[0],
                "ts": r[1],
                "camera_id": r[2],
                "label": r[3],
                "person_id": r[4],
                "frames": r[5],
                "fps": r[6],
                "person_ids": _safe_json(r[7]),
            }
            for r in rows
        ]

    async def clips_for_person(self, person_id: str, limit: int = 20) -> list[dict]:
        """Recent clips that contain this person (substring match on the
        JSON person_ids column — fast enough at our scale)."""
        like = f'%"{person_id}"%'
        cur = await self.conn.execute(
            "SELECT id,ts,camera_id,label,person_id,frames,fps,person_ids "
            "FROM clips WHERE deleted_ts IS NULL AND person_ids LIKE ? "
            "ORDER BY ts DESC LIMIT ?",
            (like, limit),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [
            {"id": r[0], "ts": r[1], "camera_id": r[2], "label": r[3],
             "person_id": r[4], "frames": r[5], "fps": r[6],
             "person_ids": _safe_json(r[7])}
            for r in rows
        ]

    async def soft_delete_clip(self, clip_id: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE clips SET deleted_ts=? WHERE id=?",
                (time.time(), clip_id),
            )
            await self.conn.commit()

    async def clip_by_id(self, clip_id: str) -> dict | None:
        row = await self.query_one(
            "SELECT id,ts,camera_id,label,person_id,frames,fps,person_ids,deleted_ts "
            "FROM clips WHERE id=?",
            (clip_id,),
        )
        if row is None:
            return None
        return {k: row[k] for k in row.keys()}

    async def purge_clip(self, clip_id: str) -> int:
        """Permanently remove exactly one clip row.

        Deliberately narrow: the previous "delete permanently" path reused the
        bulk purge with a cutoff of `now`, which emptied the entire recycle bin
        as a side effect of deleting a single clip.
        """
        async with self._lock:
            cur = await self.conn.execute("DELETE FROM clips WHERE id=?", (clip_id,))
            await self.conn.commit()
            count = cur.rowcount or 0
            await cur.close()
            return count

    async def recycled_clips(self, limit: int = 100) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT id,ts,camera_id,label,deleted_ts,frames,fps "
            "FROM clips WHERE deleted_ts IS NOT NULL "
            "ORDER BY deleted_ts DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [
            {"id": r[0], "ts": r[1], "camera_id": r[2], "label": r[3],
             "deleted_ts": r[4], "frames": r[5], "fps": r[6]}
            for r in rows
        ]

    async def purge_recycled_clips(self, older_than_days: float = 0) -> list[str]:
        """Permanently remove soft-deleted clips older than N days. Returns
        the clip_ids removed so the caller can rm -rf the frame folders."""
        cutoff = time.time() - max(0.0, older_than_days) * 86400
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT id FROM clips WHERE deleted_ts IS NOT NULL AND deleted_ts <= ?",
                (cutoff,),
            )
            rows = await cur.fetchall()
            await cur.close()
            await self.conn.execute(
                "DELETE FROM clips WHERE deleted_ts IS NOT NULL AND deleted_ts <= ?",
                (cutoff,),
            )
            await self.conn.commit()
            return [r[0] for r in rows]

    async def clear_clips(self) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM clips")
            await self.conn.commit()

    async def merge_unknowns_into_knowns(
        self, threshold: float = 0.30
    ) -> dict:
        """Scan every unknown profile and, if its embedding strongly matches
        a known profile, merge the unknown into that known. Cleans up the
        case where a fast/far visit became an UNKNOWN profile that's actually
        a person we already know."""
        recs = await self.all_persons()
        unknowns = [r for r in recs if r.status == "unknown" and r.embedding is not None]
        knowns = [r for r in recs if r.status != "unknown" and r.embedding is not None]
        if not unknowns or not knowns:
            return {"merged": 0, "scanned": len(unknowns)}
        # Stack known embeddings for fast cosine compare.
        kE = np.stack([k.embedding for k in knowns]).astype(np.float32)
        kE /= (np.linalg.norm(kE, axis=1, keepdims=True) + 1e-9)
        merged = 0
        for u in unknowns:
            v = u.embedding.astype(np.float32)
            v /= (float(np.linalg.norm(v)) + 1e-9)
            sims = kE @ v
            best = int(np.argmax(sims))
            if float(sims[best]) >= threshold:
                target = knowns[best].id
                try:
                    await self.merge_persons(u.id, target)
                    merged += 1
                except Exception:  # noqa: BLE001
                    pass
        return {"merged": merged, "scanned": len(unknowns)}

    async def clear_gallery(self) -> None:
        """Drop all auto-learned gallery embeddings. Each person keeps their
        primary embedding (from manual capture/upload), so recognition is
        reset to a clean baseline — undoes any contamination."""
        async with self._lock:
            await self.conn.execute("DELETE FROM face_embeddings")
            await self.conn.commit()

    async def set_primary_embedding(self, person_id: str, emb: np.ndarray) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE persons SET embedding=? WHERE id=?",
                (_emb_to_bytes(emb), person_id),
            )
            await self.conn.commit()

    async def rebuild_from_photos(self, face_matcher, captures_root) -> dict:
        """Self-healing recognition rebuild. For every person, re-embed their
        saved capture photos (un-blended real images) with the CURRENT face
        model, pick the sharpest as the new primary and add the rest as the
        gallery. Photos that no longer hold a face are skipped. This both
        undoes embedding contamination and migrates cleanly between face
        models — no manual reset required."""
        import cv2
        from pathlib import Path as _P

        recs = await self.all_persons()
        await self.clear_gallery()
        rebuilt = 0
        skipped = 0
        for rec in recs:
            shots = await self.screenshots_full(rec.id, limit=40)
            scored: list[tuple[float, np.ndarray]] = []
            for s in shots:
                p = _P(s["path"])
                if not p.exists():
                    # capture-serving stores files by name; try any folder
                    cand = list(_P(captures_root).glob(f"*/{p.name}"))
                    if cand:
                        p = cand[0]
                    else:
                        continue
                img = cv2.imread(str(p))
                if img is None:
                    continue
                emb, q = face_matcher.embed(img)
                if emb is not None:
                    scored.append((float(q), emb))
            if not scored:
                skipped += 1
                continue
            scored.sort(key=lambda t: t[0], reverse=True)
            await self.set_primary_embedding(rec.id, scored[0][1])
            for _q, emb in scored[1:13]:
                await self.add_embedding(rec.id, emb)
            rebuilt += 1
        return {"rebuilt": rebuilt, "skipped": skipped, "total": len(recs)}

    # --- Screenshot reassignment (repair misfiled captures) ---

    async def screenshots_full(self, person_id: str, limit: int = 60) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT id,path,ts,confidence,camera_id FROM screenshots WHERE person_id=? "
            "AND deleted_ts IS NULL ORDER BY ts DESC LIMIT ?",
            (person_id, limit),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [
            {"id": r[0], "path": r[1], "ts": r[2],
             "confidence": r[3], "camera_id": r[4]}
            for r in rows
        ]

    async def soft_delete_screenshot(self, screenshot_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE screenshots SET deleted_ts=? WHERE id=?",
                (time.time(), screenshot_id),
            )
            await self.conn.commit()

    async def restore_screenshot(self, screenshot_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE screenshots SET deleted_ts=NULL WHERE id=?",
                (screenshot_id,),
            )
            await self.conn.commit()

    async def list_recycled(self, limit: int = 200) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT s.id, s.path, s.ts, s.deleted_ts, s.person_id, "
            "  COALESCE(p.name, '?') "
            "FROM screenshots s LEFT JOIN persons p ON p.id = s.person_id "
            "WHERE s.deleted_ts IS NOT NULL "
            "ORDER BY s.deleted_ts DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
        await cur.close()
        from pathlib import Path as _P

        return [
            {
                "id": r[0], "path": r[1], "ts": r[2], "deleted_ts": r[3],
                "person_id": r[4], "person_name": r[5],
                "url": f"/api/captures/{r[4]}/{_P(r[1]).name}",
            }
            for r in rows
        ]

    async def purge_recycled(self, older_than_days: float = 0) -> list[str]:
        """Permanently remove soft-deleted screenshots older than N days
        (0 = purge everything currently in the bin). Returns file paths."""
        cutoff = time.time() - max(0.0, older_than_days) * 86400
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT path FROM screenshots "
                "WHERE deleted_ts IS NOT NULL AND deleted_ts <= ?",
                (cutoff,),
            )
            rows = await cur.fetchall()
            await cur.close()
            await self.conn.execute(
                "DELETE FROM screenshots "
                "WHERE deleted_ts IS NOT NULL AND deleted_ts <= ?",
                (cutoff,),
            )
            await self.conn.commit()
            return [r[0] for r in rows]

    async def add_screenshot_full(
        self,
        person_id: str,
        path: str,
        confidence: float,
        camera_id: str,
        *,
        soft_deleted: bool = False,
        sharpness: float | None = None,
        kind: str | None = None,
    ) -> int:
        """Like add_screenshot but optionally inserts as already soft-deleted
        (used when migrating a 'safety' first-shot that didn't match the
        confirmed identity — kept as evidence but not in the active profile).
        ``sharpness``/``kind`` let the avatar picker prefer sharp real faces."""
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO screenshots(person_id,path,ts,confidence,camera_id,deleted_ts,sharpness,kind) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (person_id, path, time.time(), confidence, camera_id,
                 time.time() if soft_deleted else None, sharpness, kind),
            )
            sid = cur.lastrowid
            await cur.close()
            await self.conn.commit()
            return int(sid or 0)

    async def move_screenshot(self, screenshot_id: int, to_person: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE screenshots SET person_id=? WHERE id=?",
                (to_person, screenshot_id),
            )
            await self.conn.commit()

    async def screenshot_path(self, screenshot_id: int) -> str | None:
        cur = await self.conn.execute(
            "SELECT path FROM screenshots WHERE id=?", (screenshot_id,)
        )
        r = await cur.fetchone()
        await cur.close()
        return r[0] if r else None

    async def delete_screenshot(self, screenshot_id: int) -> str | None:
        """Delete a capture row; returns its file path so it can be unlinked."""
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT path FROM screenshots WHERE id=?", (screenshot_id,)
            )
            r = await cur.fetchone()
            await cur.close()
            await self.conn.execute(
                "DELETE FROM screenshots WHERE id=?", (screenshot_id,)
            )
            await self.conn.commit()
            return r[0] if r else None

    async def prune_old_screenshots(self, max_age_days: float) -> list[str]:
        """Delete screenshot rows older than N days. Returns the file paths
        that were removed so the caller can unlink them from disk."""
        if max_age_days <= 0:
            return []
        cutoff = time.time() - max_age_days * 86400
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT path FROM screenshots WHERE ts < ?", (cutoff,)
            )
            rows = await cur.fetchall()
            await cur.close()
            await self.conn.execute(
                "DELETE FROM screenshots WHERE ts < ?", (cutoff,)
            )
            await self.conn.commit()
            return [r[0] for r in rows]

    async def clear_people(self) -> None:
        """Wipe all identities + their faces/screenshots/visits."""
        async with self._lock:
            for tbl in ("face_embeddings", "screenshots", "visits", "zone_visits", "persons"):
                await self.conn.execute(f"DELETE FROM {tbl}")
            await self.conn.commit()

    async def set_status(self, person_id: str, status: str) -> None:
        if status not in ("known", "unknown", "repeat_unknown", "watchlist"):
            raise ValueError(f"bad status {status!r}")
        flagged = 1 if status == "watchlist" else 0
        async with self._lock:
            await self.conn.execute(
                "UPDATE persons SET status=?, flagged=? WHERE id=?",
                (status, flagged, person_id),
            )
            await self.conn.commit()

    async def delete(self, person_id: str) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM persons WHERE id=?", (person_id,))
            await self.conn.commit()

    # --- Screenshots ---

    async def add_screenshot(
        self, person_id: str, path: str, confidence: float, camera_id: str
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO screenshots(person_id,path,ts,confidence,camera_id) VALUES (?,?,?,?,?)",
                (person_id, path, time.time(), confidence, camera_id),
            )
            await self.conn.commit()

    async def screenshots_for(self, person_id: str, limit: int = 20) -> list[str]:
        """ACTIVE (non-deleted) captures, newest first. Deleted captures must
        never resurface here — they live in the recycle bin only."""
        cur = await self.conn.execute(
            "SELECT path FROM screenshots WHERE person_id=? AND deleted_ts IS NULL "
            "ORDER BY ts DESC LIMIT ?",
            (person_id, limit),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [r[0] for r in rows]

    # Quality score for avatar ranking: a real FACE outranks a body/evidence
    # crop, sharpness breaks ties so the avatar is crisp + frontal, confidence
    # (face det-score) finishes it. NULLs on legacy rows fall back gracefully.
    _QUALITY_ORDER = (
        "(COALESCE(confidence,0) "
        " + 0.004 * COALESCE(sharpness,0) "
        " + (CASE WHEN kind='face' THEN 1.0 "
        "         WHEN kind='manual' THEN 1.2 "
        "         WHEN kind='body' THEN -1.0 ELSE 0 END)) DESC, ts DESC"
    )

    async def best_screenshot(self, person_id: str) -> str | None:
        """The single best ACTIVE capture for the profile avatar — the sharpest
        real FACE we have. Returns None when there are no active captures."""
        cur = await self.conn.execute(
            "SELECT path FROM screenshots WHERE person_id=? AND deleted_ts IS NULL "
            f"ORDER BY {self._QUALITY_ORDER} LIMIT 1",
            (person_id,),
        )
        r = await cur.fetchone()
        await cur.close()
        return r[0] if r else None

    async def screenshots_ranked(self, person_id: str, limit: int = 40) -> list[str]:
        """ACTIVE captures ordered best-first so the profile's primary
        thumbnail is always the sharpest real face we have."""
        cur = await self.conn.execute(
            "SELECT path FROM screenshots WHERE person_id=? AND deleted_ts IS NULL "
            f"ORDER BY {self._QUALITY_ORDER} LIMIT ?",
            (person_id, limit),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [r[0] for r in rows]

    async def best_face_quality(self, person_id: str) -> float:
        """Quality score of the person's current best ACTIVE capture — the bar
        a fresh 'upgrade selfie' must beat to be worth keeping."""
        cur = await self.conn.execute(
            "SELECT COALESCE(confidence,0) + 0.004*COALESCE(sharpness,0) "
            "  + (CASE WHEN kind='face' THEN 1.0 WHEN kind='manual' THEN 1.2 "
            "          WHEN kind='body' THEN -1.0 ELSE 0 END) "
            "FROM screenshots WHERE person_id=? AND deleted_ts IS NULL "
            f"ORDER BY {self._QUALITY_ORDER} LIMIT 1",
            (person_id,),
        )
        r = await cur.fetchone()
        await cur.close()
        return float(r[0]) if r and r[0] is not None else 0.0

    async def trim_active_faces(self, person_id: str, keep: int = 8) -> list[str]:
        """Soft-delete all but the best ``keep`` ACTIVE captures (by quality).
        Returns the paths that were binned. Keeps profiles tidy as fresh
        upgrade selfies accumulate, without losing the evidence."""
        cur = await self.conn.execute(
            "SELECT id FROM screenshots WHERE person_id=? AND deleted_ts IS NULL "
            f"ORDER BY {self._QUALITY_ORDER}",
            (person_id,),
        )
        rows = await cur.fetchall()
        await cur.close()
        extra = [r[0] for r in rows[keep:]]
        if not extra:
            return []
        async with self._lock:
            for sid in extra:
                await self.conn.execute(
                    "UPDATE screenshots SET deleted_ts=? WHERE id=?",
                    (time.time(), sid),
                )
            await self.conn.commit()
        return [str(s) for s in extra]

    # --- Events ---

    async def log_event(
        self,
        level: EventLevel,
        kind: str,
        text: str,
        person_id: str | None = None,
        camera_id: str | None = None,
        meta: dict | None = None,
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO events(ts,level,kind,person_id,camera_id,text,meta_json) VALUES (?,?,?,?,?,?,?)",
                (
                    time.time(),
                    level,
                    kind,
                    person_id,
                    camera_id,
                    text,
                    json.dumps(meta) if meta else None,
                ),
            )
            await self.conn.commit()

    async def recent_events(self, limit: int = 100) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT ts,level,kind,person_id,camera_id,text FROM events ORDER BY ts DESC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [
            {"ts": r[0], "level": r[1], "kind": r[2], "person_id": r[3], "camera_id": r[4], "text": r[5]}
            for r in rows
        ]

    async def events_for(self, person_id: str, days: int = 7) -> list[dict]:
        since = time.time() - days * 86400
        cur = await self.conn.execute(
            "SELECT ts,level,kind,camera_id,text FROM events WHERE person_id=? AND ts>=? ORDER BY ts DESC",
            (person_id, since),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [
            {"ts": r[0], "level": r[1], "kind": r[2], "camera_id": r[3], "text": r[4]}
            for r in rows
        ]

    # --- Profile aggregate ---

    # --- Heatmap (Phase 2) ---

    async def bump_heatmap_cell(
        self, floor: int, gx: int, gz: int, amount: int = 1
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO heatmap_cells(floor,grid_x,grid_z,count,last_updated) "
                "VALUES (?,?,?,?,?) "
                "ON CONFLICT(floor,grid_x,grid_z) DO UPDATE SET "
                "count=count+excluded.count, last_updated=excluded.last_updated",
                (int(floor), int(gx), int(gz), int(amount), time.time()),
            )
            await self.conn.commit()

    async def bump_heatmap_cells(
        self, cells: list[tuple[int, int, int, int]]
    ) -> None:
        """Batch flush: list of (floor, gx, gz, amount)."""
        if not cells:
            return
        now = time.time()
        async with self._lock:
            await self.conn.executemany(
                "INSERT INTO heatmap_cells(floor,grid_x,grid_z,count,last_updated) "
                "VALUES (?,?,?,?,?) "
                "ON CONFLICT(floor,grid_x,grid_z) DO UPDATE SET "
                "count=count+excluded.count, last_updated=excluded.last_updated",
                [(int(f), int(x), int(z), int(a), now) for (f, x, z, a) in cells],
            )
            await self.conn.commit()

    async def heatmap_for_floor(self, floor: int) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT grid_x,grid_z,count FROM heatmap_cells WHERE floor=? AND count>0",
            (int(floor),),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [{"gx": r[0], "gz": r[1], "count": r[2]} for r in rows]

    async def heatmap_floors(self) -> list[int]:
        cur = await self.conn.execute("SELECT DISTINCT floor FROM heatmap_cells")
        rows = await cur.fetchall()
        await cur.close()
        return [r[0] for r in rows]

    # --- Zone visits (Phase 2) ---

    async def start_zone_visit(
        self,
        person_id: str | None,
        zone: str,
        floor: int,
        camera_id: str,
        entered_at: float,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO zone_visits(person_id,zone,floor,entered_at,camera_id) "
                "VALUES (?,?,?,?,?)",
                (person_id, zone, int(floor), float(entered_at), camera_id),
            )
            await self.conn.commit()
            return int(cur.lastrowid)

    async def end_zone_visit(
        self, person_id: str | None, zone: str, exited_at: float, dwell_seconds: float
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE zone_visits SET exited_at=?, dwell_seconds=? "
                "WHERE id=(SELECT id FROM zone_visits "
                "WHERE person_id IS ? AND zone=? AND exited_at IS NULL "
                "ORDER BY entered_at DESC LIMIT 1)",
                (float(exited_at), float(dwell_seconds), person_id, zone),
            )
            await self.conn.commit()

    async def zone_timeline_for(self, person_id: str, limit: int = 100) -> list[dict]:
        cur = await self.conn.execute(
            "SELECT zone,floor,entered_at,exited_at,dwell_seconds,camera_id "
            "FROM zone_visits WHERE person_id=? ORDER BY entered_at DESC LIMIT ?",
            (person_id, limit),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [
            {
                "zone": r[0],
                "floor": r[1],
                "entered_at": r[2],
                "exited_at": r[3],
                "dwell_seconds": r[4],
                "camera_id": r[5],
            }
            for r in rows
        ]

    async def zone_history(self, zone: str, hours: float = 24.0) -> list[dict]:
        since = time.time() - hours * 3600
        cur = await self.conn.execute(
            "SELECT person_id,floor,entered_at,exited_at,dwell_seconds,camera_id "
            "FROM zone_visits WHERE zone=? AND entered_at>=? ORDER BY entered_at DESC",
            (zone, since),
        )
        rows = await cur.fetchall()
        await cur.close()
        return [
            {
                "person_id": r[0],
                "floor": r[1],
                "entered_at": r[2],
                "exited_at": r[3],
                "dwell_seconds": r[4],
                "camera_id": r[5],
            }
            for r in rows
        ]

    # --- Stats aggregates (Phase 2) ---

    async def stats_aggregates(self) -> dict:
        now = time.time()
        day = now - 86400
        week = now - 7 * 86400
        month = now - 30 * 86400

        async def _count(sql, args=()):
            cur = await self.conn.execute(sql, args)
            r = await cur.fetchone()
            await cur.close()
            return int(r[0] or 0)

        events_today = await _count("SELECT COUNT(*) FROM events WHERE ts>=?", (day,))
        events_week = await _count("SELECT COUNT(*) FROM events WHERE ts>=?", (week,))
        events_month = await _count("SELECT COUNT(*) FROM events WHERE ts>=?", (month,))

        total_persons = await _count("SELECT COUNT(*) FROM persons")
        known = await _count("SELECT COUNT(*) FROM persons WHERE status='known'")
        unknown = await _count(
            "SELECT COUNT(*) FROM persons WHERE status IN ('unknown','repeat_unknown','watchlist')"
        )
        unknown_rate = (unknown / total_persons) if total_persons else 0.0

        cur = await self.conn.execute(
            "SELECT zone, COUNT(*) c FROM zone_visits WHERE entered_at>=? "
            "GROUP BY zone ORDER BY c DESC LIMIT 1",
            (week,),
        )
        r = await cur.fetchone()
        await cur.close()
        most_active_zone = r[0] if r else None

        cur = await self.conn.execute(
            "SELECT AVG(dwell_seconds) FROM zone_visits WHERE dwell_seconds IS NOT NULL"
        )
        r = await cur.fetchone()
        await cur.close()
        avg_dwell = float(r[0] or 0.0)

        # 24-bin hourly histogram of events over the last 24h.
        cur = await self.conn.execute(
            "SELECT ts FROM events WHERE ts>=?", (day,)
        )
        rows = await cur.fetchall()
        await cur.close()
        hourly = [0] * 24
        for (ts,) in rows:
            hourly[time.localtime(ts).tm_hour] += 1

        cur = await self.conn.execute(
            "SELECT zone, COUNT(*) c FROM zone_visits WHERE entered_at>=? "
            "GROUP BY zone ORDER BY c DESC LIMIT 8",
            (week,),
        )
        zrows = await cur.fetchall()
        await cur.close()
        zone_counts = [{"zone": z, "count": c} for (z, c) in zrows]

        return {
            "events_today": events_today,
            "events_week": events_week,
            "events_month": events_month,
            "total_persons": total_persons,
            "known": known,
            "unknown": unknown,
            "unknown_rate": round(unknown_rate, 3),
            "most_active_zone": most_active_zone,
            "avg_dwell_seconds": round(avg_dwell, 1),
            "hourly": hourly,
            "zone_counts": zone_counts,
        }

    async def profile(self, person_id: str) -> PersonProfile | None:
        rec = await self.get(person_id)
        if not rec:
            return None
        # Best face first so screenshots[0] is always a good avatar.
        shots = await self.screenshots_ranked(person_id)
        fam = False
        try:
            fam = await self.is_family(person_id)
        except Exception:  # noqa: BLE001
            pass
        return PersonProfile(
            id=rec.id,
            name=rec.name,
            status=rec.status,  # type: ignore[arg-type]
            visit_count=rec.visit_count,
            first_seen=rec.first_seen,
            last_seen=rec.last_seen,
            flagged=rec.flagged,
            is_family=fam,
            screenshots=shots,
            notes=rec.notes,
        )

    # --- Phase 2: behavior baseline + family tag -----------------------

    async def bump_behavior(self, person_id: str, ts: float | None = None) -> None:
        """Increment the (hour, day-of-week) cell for this person — one bump
        per confirmed visit, not per frame."""
        import time as _t
        from datetime import datetime as _dt
        when = _dt.fromtimestamp(ts or _t.time())
        hour = when.hour
        dow = when.weekday()  # Mon=0..Sun=6
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO behavior_baseline(person_id,hour,dow,count) "
                "VALUES (?,?,?,1) "
                "ON CONFLICT(person_id,hour,dow) DO UPDATE SET count=count+1",
                (person_id, hour, dow),
            )
            await self.conn.commit()

    async def baseline_for(self, person_id: str) -> dict:
        """Return {total, cells:[{hour,dow,count}...]} for a person."""
        cur = await self.conn.execute(
            "SELECT hour,dow,count FROM behavior_baseline WHERE person_id=?",
            (person_id,),
        )
        rows = await cur.fetchall()
        await cur.close()
        cells = [{"hour": r[0], "dow": r[1], "count": r[2]} for r in rows]
        total = sum(c["count"] for c in cells)
        return {"total": total, "cells": cells}

    async def baseline_count(self, person_id: str, hour: int, dow: int) -> int:
        cur = await self.conn.execute(
            "SELECT count FROM behavior_baseline WHERE person_id=? AND hour=? AND dow=?",
            (person_id, hour, dow),
        )
        r = await cur.fetchone()
        await cur.close()
        return int(r[0]) if r else 0

    async def set_family(self, person_id: str, is_family: bool) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE persons SET is_family=? WHERE id=?",
                (1 if is_family else 0, person_id),
            )
            await self.conn.commit()

    async def is_family(self, person_id: str) -> bool:
        cur = await self.conn.execute(
            "SELECT is_family FROM persons WHERE id=?", (person_id,)
        )
        r = await cur.fetchone()
        await cur.close()
        return bool(r and r[0])


def _safe_json(s):
    try:
        return json.loads(s) if s else []
    except Exception:  # noqa: BLE001
        return []
