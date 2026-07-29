"""SQLite schema + lifecycle. Single async connection, serialized writes."""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import aiosqlite

log = logging.getLogger("aegis.db")


SCHEMA = """
CREATE TABLE IF NOT EXISTS persons (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('known','unknown','repeat_unknown','watchlist')),
  embedding BLOB NOT NULL,
  gait_features BLOB,
  clothing_hist BLOB,
  visit_count INTEGER NOT NULL DEFAULT 0,
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  notes TEXT NOT NULL DEFAULT '',
  flagged INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_persons_status ON persons(status);
CREATE INDEX IF NOT EXISTS idx_persons_last_seen ON persons(last_seen);

CREATE TABLE IF NOT EXISTS screenshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id TEXT NOT NULL,
  path TEXT NOT NULL,
  ts REAL NOT NULL,
  confidence REAL,
  camera_id TEXT,
  deleted_ts REAL,  -- NULL = active, else moment soft-deleted
  FOREIGN KEY (person_id) REFERENCES persons(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_screens_person ON screenshots(person_id, ts);

CREATE TABLE IF NOT EXISTS visits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id TEXT NOT NULL,
  started_at REAL NOT NULL,
  ended_at REAL,
  camera_id TEXT,
  max_threat REAL,
  FOREIGN KEY (person_id) REFERENCES persons(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_visits_person ON visits(person_id, started_at);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  level TEXT NOT NULL,
  kind TEXT NOT NULL,
  person_id TEXT,
  camera_id TEXT,
  text TEXT,
  meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);


-- Phase 2: spatial intelligence (additive, safe on existing DBs) --
CREATE TABLE IF NOT EXISTS heatmap_cells (
  floor INTEGER NOT NULL,
  grid_x INTEGER NOT NULL,
  grid_z INTEGER NOT NULL,
  count INTEGER NOT NULL DEFAULT 0,
  last_updated REAL NOT NULL,
  PRIMARY KEY (floor, grid_x, grid_z)
);

CREATE TABLE IF NOT EXISTS zone_visits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id TEXT,
  zone TEXT NOT NULL,
  floor INTEGER NOT NULL DEFAULT 0,
  entered_at REAL NOT NULL,
  exited_at REAL,
  dwell_seconds REAL,
  camera_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_zone_visits_person ON zone_visits(person_id, entered_at);
CREATE INDEX IF NOT EXISTS idx_zone_visits_zone ON zone_visits(zone, entered_at);

-- Multi-embedding face gallery: several embeddings per person so we can
-- recognize them across angles / hoodies / lighting. The persons.embedding
-- column stays as the primary; this table holds the extras.
CREATE TABLE IF NOT EXISTS face_embeddings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id TEXT NOT NULL,
  embedding BLOB NOT NULL,
  ts REAL NOT NULL,
  FOREIGN KEY (person_id) REFERENCES persons(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_face_emb_person ON face_embeddings(person_id, ts);

-- Alert clips: a short flipbook of frames saved when an alert fires.
CREATE TABLE IF NOT EXISTS clips (
  id TEXT PRIMARY KEY,
  ts REAL NOT NULL,
  camera_id TEXT,
  label TEXT,
  person_id TEXT,
  frames INTEGER NOT NULL DEFAULT 0,
  fps REAL NOT NULL DEFAULT 4
);
CREATE INDEX IF NOT EXISTS idx_clips_ts ON clips(ts);

-- Per-person time-of-day visit histogram. Feeds the anomaly detector that
-- flags a known person showing up at a time they're never normally here.
CREATE TABLE IF NOT EXISTS behavior_baseline (
  person_id TEXT NOT NULL,
  hour INTEGER NOT NULL,        -- 0..23 local time
  dow INTEGER NOT NULL,         -- 0..6, Mon=0
  count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (person_id, hour, dow),
  FOREIGN KEY (person_id) REFERENCES persons(id) ON DELETE CASCADE
);

-- ===================================================================
-- v2 intelligence layer (backend/intel/) — see docs/AEGIS_V2_SPEC.md 3.5
-- All additive; safe to run against an existing Phase-2 database.
-- Deliberately NO foreign keys to persons(id): intel rows are evidence and
-- must survive a person profile being deleted or merged away.
-- ===================================================================

-- The incident bus (spec 3.3). One row per raised incident.
CREATE TABLE IF NOT EXISTS incidents (
  id TEXT PRIMARY KEY,          -- inc_<epoch>_<hex6>
  ts REAL NOT NULL,
  kind TEXT NOT NULL,           -- unknown_person | masked_person | watchlist | ...
  severity TEXT NOT NULL,       -- info | low | medium | high | critical
  title TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '',
  camera_id TEXT,
  person_ids TEXT,              -- json list[str]
  clip_id TEXT,
  zone TEXT,
  floor INTEGER,
  mode TEXT,                    -- security mode at time of raise
  evidence TEXT,                -- json list[str] of capture/clip relative paths
  status TEXT NOT NULL DEFAULT 'open',  -- open | acknowledged | resolved | dismissed
  agent_notes TEXT,             -- json list[dict] appended by the MCP agent
  meta_json TEXT                -- json dict
);
CREATE INDEX IF NOT EXISTS idx_incidents_ts ON incidents(ts);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status);
CREATE INDEX IF NOT EXISTS idx_incidents_kind ON incidents(kind);

-- Local speech-to-text output (backend/intel/audio.py).
CREATE TABLE IF NOT EXISTS transcripts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  camera_id TEXT,
  source TEXT,                  -- mic id / device name
  text TEXT NOT NULL DEFAULT '',
  confidence REAL,
  speaker_person_id TEXT,
  duration_s REAL,
  audio_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_transcripts_ts ON transcripts(ts);

-- "my name is X" style evidence. Never auto-applied — it is a suggestion.
CREATE TABLE IF NOT EXISTS name_evidence (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  person_id TEXT,
  name TEXT NOT NULL,
  source TEXT,                  -- speech | manual | import
  confidence REAL,
  transcript_id INTEGER,
  note TEXT
);
CREATE INDEX IF NOT EXISTS idx_name_evidence_person ON name_evidence(person_id, ts);

-- Per-sighting visual attributes (backend/intel/attributes.py).
CREATE TABLE IF NOT EXISTS appearance (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  person_id TEXT,
  camera_id TEXT,
  track_id INTEGER,
  upper_color TEXT,
  lower_color TEXT,
  upper_lab TEXT,               -- json [L, a, b]
  lower_lab TEXT,               -- json [L, a, b]
  height_m REAL,
  face_covered INTEGER NOT NULL DEFAULT 0,
  covering_kind TEXT,
  accessories TEXT,             -- json list[str]
  meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_appearance_person ON appearance(person_id, ts);

CREATE TABLE IF NOT EXISTS vehicles (
  id TEXT PRIMARY KEY,
  first_seen REAL NOT NULL,
  last_seen REAL NOT NULL,
  plate TEXT,
  plate_confidence REAL,
  make TEXT,
  model TEXT,
  color TEXT,
  body_type TEXT,
  notes TEXT NOT NULL DEFAULT '',
  flagged INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_vehicles_last_seen ON vehicles(last_seen);
CREATE INDEX IF NOT EXISTS idx_vehicles_plate ON vehicles(plate);

CREATE TABLE IF NOT EXISTS vehicle_sightings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  vehicle_id TEXT,
  camera_id TEXT,
  clip_id TEXT,
  capture_path TEXT,
  plate_text TEXT,
  plate_confidence REAL,
  meta_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_vehicle_sightings_vehicle ON vehicle_sightings(vehicle_id, ts);
CREATE INDEX IF NOT EXISTS idx_vehicle_sightings_ts ON vehicle_sightings(ts);

-- Best face crop per yaw/pitch bin (backend/intel/face3d.py).
CREATE TABLE IF NOT EXISTS face_views (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id TEXT NOT NULL,
  capture_path TEXT NOT NULL,
  yaw REAL,
  pitch REAL,
  roll REAL,
  quality REAL,
  bin TEXT,                     -- frontal | left | right | up | down | profile_l | profile_r
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_face_views_person_bin ON face_views(person_id, bin);

-- Security-mode transitions (spec 3.4) — the ScheduleLearner's raw data.
CREATE TABLE IF NOT EXISTS mode_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  mode TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'user',  -- user | schedule | agent | api
  note TEXT
);
CREATE INDEX IF NOT EXISTS idx_mode_history_ts ON mode_history(ts);
"""


# Migration statements applied after SCHEMA on every open. ALTER TABLE ADD
# COLUMN is the only safe in-place sqlite migration; every one of these is
# expected to be a no-op ("duplicate column name") on an already-migrated DB.
MIGRATIONS: tuple[str, ...] = (
    "ALTER TABLE screenshots ADD COLUMN deleted_ts REAL",
    "CREATE INDEX IF NOT EXISTS idx_screens_deleted ON screenshots(deleted_ts)",
    # Phase 2
    "ALTER TABLE persons ADD COLUMN is_family INTEGER DEFAULT 0",
    "ALTER TABLE clips ADD COLUMN person_ids TEXT",
    "ALTER TABLE clips ADD COLUMN deleted_ts REAL",
    "CREATE INDEX IF NOT EXISTS idx_clips_deleted ON clips(deleted_ts)",
    # Capture quality: sharpness (var-of-Laplacian) + kind (face|body|manual)
    # so the avatar can be the sharpest real FACE, not just a high det-score
    # partial crop. NULL on old rows = unknown (ranked below scored faces).
    "ALTER TABLE screenshots ADD COLUMN sharpness REAL",
    "ALTER TABLE screenshots ADD COLUMN kind TEXT",
)

# Substrings sqlite uses for "this change is already present". Matched
# case-insensitively against the exception text.
_DUPLICATE_MARKERS = ("duplicate column name", "already exists")


def _is_duplicate(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in _DUPLICATE_MARKERS)


async def migrate(
    conn: aiosqlite.Connection, sql: str, *, expect_duplicate: bool = True
) -> bool:
    """Run one migration statement with real error handling.

    Returns ``True`` when the statement applied, ``False`` when it was a
    benign no-op because the column/index already existed.

    The old code wrapped every migration in a bare ``except Exception: pass``,
    which made a genuinely broken migration (typo, missing table, disk full,
    locked DB) indistinguishable from the expected "column already exists"
    case — the schema would silently drift and the failure only surfaced much
    later as a confusing query error. Now only the duplicate case is
    swallowed, and only when the caller expects it; everything else is logged
    at ERROR and re-raised.
    """
    try:
        await conn.execute(sql)
        return True
    except sqlite3.OperationalError as exc:
        if expect_duplicate and _is_duplicate(exc):
            log.debug("migration already applied: %s", sql)
            return False
        log.error("migration failed: %s -- %s: %s", sql, type(exc).__name__, exc)
        raise
    except Exception as exc:  # noqa: BLE001 - logged and re-raised, never hidden
        log.error("migration failed: %s -- %s: %s", sql, type(exc).__name__, exc)
        raise


# Back-compat alias for the private name used in the spec text.
_migrate = migrate


async def open_db(path: Path) -> aiosqlite.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(str(path))
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA foreign_keys=ON")
    await conn.executescript(SCHEMA)
    applied = 0
    for stmt in MIGRATIONS:
        if await migrate(conn, stmt):
            applied += 1
    await conn.commit()
    log.info("SQLite ready at %s (%d migration(s) applied)", path, applied)
    return conn
