"""Everything the system knows about one person, assembled from SQL only.

No models, no inference, no network — :class:`DossierBuilder` reads the
existing ``persons``/``screenshots``/``zone_visits``/``events``/``clips``
tables plus the v2 ``appearance``/``transcripts``/``name_evidence``/
``vehicle_sightings``/``incidents`` tables and reports what is actually
recorded.

Two rules run through the whole module:

1. **Every number carries its sample count.** A "favourite zone" from two
   visits is not the same claim as one from two hundred, and the caller must
   be able to tell them apart.
2. **Thin data says so.** Sections below their minimum sample threshold set
   ``"insufficient_data": true`` and still return the raw counts, rather than
   emitting a percentage that reads as authoritative.

All methods are async (aiosqlite); nothing here belongs in an executor.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any, Sequence

log = logging.getLogger("aegis.intel.dossier")

# --- Minimum samples before a derived statistic is worth reporting ----------
MIN_SIGHTINGS_FOR_RHYTHM = 5      # hour-of-day / weekday histograms
MIN_HEIGHT_SAMPLES = 3            # stature mean
MIN_OUTFIT_SAMPLES = 2            # "most frequent outfit"
MIN_ASSOCIATE_COOCCURRENCES = 2   # before calling someone an associate

# --- Correlation windows ---------------------------------------------------
ASSOCIATE_WINDOW_S = 60.0         # same camera, this close in time
VEHICLE_WINDOW_S = 120.0          # a vehicle sighting near a person sighting
TIMELINE_DAYS = 30

#: Event kinds counted as behavioural anomalies. Kept explicit so the number
#: is auditable rather than a magic total.
ANOMALY_EVENT_KINDS = ("occupancy_anomaly", "anomaly", "loitering", "fall")

WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _safe_json(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _day_key(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


class DossierBuilder:
    """Builds the rich per-person record used by the UI and the MCP tools."""

    def __init__(self, repo, store=None) -> None:
        self.repo = repo
        self.conn = repo.conn
        self.store = store

    async def _rows(self, sql: str, args: Sequence[Any] = ()) -> list[tuple]:
        cur = await self.conn.execute(sql, tuple(args))
        rows = await cur.fetchall()
        await cur.close()
        return list(rows)

    async def _one(self, sql: str, args: Sequence[Any] = ()) -> tuple | None:
        cur = await self.conn.execute(sql, tuple(args))
        row = await cur.fetchone()
        await cur.close()
        return row

    # ===================================================================
    # public API
    # ===================================================================

    async def build(self, person_id: str) -> dict:
        """The full dossier. Returns ``{"found": False, ...}`` for an unknown id."""
        rec = await self.repo.get(person_id)
        if rec is None:
            return {
                "found": False,
                "person_id": person_id,
                "error": "no such person",
            }

        sightings = await self._sightings(person_id)
        return {
            "found": True,
            "schema": "aegis.dossier/1",
            "person_id": person_id,
            "generated_at": time.time(),
            "identity": await self._identity(rec),
            "timeline": await self._timeline(rec, sightings),
            "presence": await self._presence(person_id, sightings),
            "appearance": await self._appearance(person_id),
            "speech": await self._speech(person_id),
            "vehicles": await self._vehicles(person_id, sightings),
            "associates": await self._associates(person_id, sightings),
            "media": await self._media(person_id),
            "risk": await self._risk(rec),
        }

    async def summarize(self, person_id: str) -> dict:
        """Compact form for an MCP tool response — the headline facts only."""
        full = await self.build(person_id)
        if not full.get("found"):
            return full
        ident = full["identity"]
        tl = full["timeline"]
        pres = full["presence"]
        app = full["appearance"]
        risk = full["risk"]
        return {
            "found": True,
            "person_id": person_id,
            "name": ident["name"],
            "name_confidence": ident["name_confidence"],
            "name_source": ident["name_source"],
            "status": ident["status"],
            "is_family": ident["is_family"],
            "flagged": ident["flagged"],
            "first_seen": tl["first_seen"],
            "last_seen": tl["last_seen"],
            "visit_count": tl["visit_count"],
            "sightings": tl["sighting_count"],
            "favourite_zone": pres["favourite_zone"],
            "cameras": [c["camera_id"] for c in pres["cameras"]],
            "usual_outfit": app["most_frequent_outfit"],
            "height_m": app["height"]["value"],
            "height_samples": app["height"]["samples"],
            "face_covering_incidents": app["face_covering"]["count"],
            "open_incidents": risk["open_incidents"],
            "anomaly_count": risk["anomaly_count"],
            "quotes": full["speech"]["quote_count"],
            "associates": [
                {"person_id": a["person_id"], "name": a["name"], "count": a["count"]}
                for a in full["associates"]["people"][:3]
            ],
        }

    # ===================================================================
    # sections
    # ===================================================================

    async def _identity(self, rec) -> dict:
        """Who we think this is, how sure we are, and where the name came from."""
        is_family = False
        try:
            is_family = await self.repo.is_family(rec.id)
        except Exception as exc:  # noqa: BLE001 - reported, not hidden
            log.warning("is_family lookup failed for %s: %s", rec.id, exc)

        evidence = await self._rows(
            "SELECT name,source,confidence,ts,note FROM name_evidence "
            "WHERE person_id=? ORDER BY confidence DESC, ts DESC LIMIT 20",
            (rec.id,),
        )
        auto_named = rec.name.startswith("UNKNOWN_")
        best = evidence[0] if evidence else None

        if not auto_named and rec.status in ("known", "watchlist"):
            # A human (or an import) set this name.
            name_conf, name_src = 1.0, "manual"
        elif best is not None:
            name_conf, name_src = float(best[2] or 0.0), f"speech:{best[1]}"
        else:
            name_conf, name_src = 0.0, "placeholder"

        return {
            "id": rec.id,
            "name": rec.name,
            "status": rec.status,
            "is_family": is_family,
            "flagged": bool(rec.flagged),
            "notes": rec.notes,
            "name_confidence": round(name_conf, 3),
            "name_source": name_src,
            "name_is_placeholder": auto_named,
            "name_evidence": [
                {"name": e[0], "source": e[1], "confidence": e[2], "ts": e[3], "note": e[4]}
                for e in evidence
            ],
            "name_evidence_count": len(evidence),
        }

    async def _timeline(self, rec, sightings: list[dict]) -> dict:
        cutoff = time.time() - TIMELINE_DAYS * 86400
        per_day: dict[str, int] = {}
        for s in sightings:
            if s["ts"] >= cutoff:
                per_day[_day_key(s["ts"])] = per_day.get(_day_key(s["ts"]), 0) + 1
        return {
            "first_seen": rec.first_seen,
            "last_seen": rec.last_seen,
            "visit_count": rec.visit_count,
            "sighting_count": len(sightings),
            "days_known": round(max(0.0, (rec.last_seen - rec.first_seen) / 86400.0), 2),
            "per_day": [
                {"date": d, "count": c} for d, c in sorted(per_day.items())
            ],
            "per_day_window_days": TIMELINE_DAYS,
            "active_days_in_window": len(per_day),
            "insufficient_data": len(sightings) == 0,
        }

    async def _presence(self, person_id: str, sightings: list[dict]) -> dict:
        cam_counts: dict[str, int] = {}
        hours = [0] * 24
        weekdays = [0] * 7
        for s in sightings:
            cid = s.get("camera_id")
            if cid:
                cam_counts[cid] = cam_counts.get(cid, 0) + 1
            when = datetime.fromtimestamp(s["ts"])
            hours[when.hour] += 1
            weekdays[when.weekday()] += 1

        zone_rows = await self._rows(
            "SELECT zone, COUNT(*), COALESCE(SUM(dwell_seconds),0), "
            "       COUNT(dwell_seconds) "
            "FROM zone_visits WHERE person_id=? GROUP BY zone ORDER BY 2 DESC",
            (person_id,),
        )
        zones = [
            {
                "zone": r[0],
                "visits": int(r[1]),
                "dwell_seconds_total": round(float(r[2]), 1),
                "dwell_samples": int(r[3]),
                "dwell_seconds_mean": (
                    round(float(r[2]) / int(r[3]), 1) if int(r[3]) else None
                ),
            }
            for r in zone_rows
        ]
        enough = len(sightings) >= MIN_SIGHTINGS_FOR_RHYTHM
        return {
            "cameras": [
                {"camera_id": c, "count": n}
                for c, n in sorted(cam_counts.items(), key=lambda kv: -kv[1])
            ],
            "camera_count": len(cam_counts),
            "zones": zones,
            "favourite_zone": zones[0]["zone"] if zones else None,
            "favourite_zone_visits": zones[0]["visits"] if zones else 0,
            "typical_hours": hours if enough else [0] * 24,
            "typical_weekdays": (
                [{"day": WEEKDAY_NAMES[i], "count": weekdays[i]} for i in range(7)]
                if enough else []
            ),
            "rhythm_samples": len(sightings),
            "rhythm_min_samples": MIN_SIGHTINGS_FOR_RHYTHM,
            "insufficient_data": not enough,
            "insufficient_data_note": (
                None if enough else
                f"{len(sightings)} sighting(s) — need {MIN_SIGHTINGS_FOR_RHYTHM} "
                "before an hour-of-day pattern means anything"
            ),
        }

    async def _appearance(self, person_id: str) -> dict:
        rows = await self._rows(
            "SELECT ts,upper_color,lower_color,height_m,face_covered,covering_kind,"
            "accessories,camera_id FROM appearance WHERE person_id=? ORDER BY ts DESC",
            (person_id,),
        )
        history: list[dict] = []
        outfit_counts: dict[tuple[str | None, str | None], int] = {}
        heights: list[float] = []
        coverings: list[dict] = []
        accessory_counts: dict[str, int] = {}
        for r in rows:
            ts, up, low, hm, covered, ckind, acc, cam = r
            history.append(
                {
                    "ts": ts,
                    "date": _day_key(ts),
                    "upper_color": up,
                    "lower_color": low,
                    "camera_id": cam,
                }
            )
            if up or low:
                key = (up, low)
                outfit_counts[key] = outfit_counts.get(key, 0) + 1
            if hm is not None:
                heights.append(float(hm))
            if covered:
                coverings.append({"ts": ts, "date": _day_key(ts), "kind": ckind,
                                  "camera_id": cam})
            for a in _safe_json(acc, []):
                key_a = a.get("kind") if isinstance(a, dict) else str(a)
                if key_a:
                    accessory_counts[key_a] = accessory_counts.get(key_a, 0) + 1

        outfits = [
            {"upper_color": k[0], "lower_color": k[1], "count": v}
            for k, v in sorted(outfit_counts.items(), key=lambda kv: -kv[1])
        ]
        best_outfit = (
            outfits[0] if outfits and outfits[0]["count"] >= MIN_OUTFIT_SAMPLES else None
        )

        if len(heights) >= MIN_HEIGHT_SAMPLES:
            mean = sum(heights) / len(heights)
            var = sum((h - mean) ** 2 for h in heights) / len(heights)
            spread = var ** 0.5
            # Confidence falls off as the estimates disagree: ±3 cm is a tight
            # agreement, ±15 cm means the geometry is unreliable.
            conf = max(0.0, min(0.85, 0.85 - (spread / 0.15) * 0.6))
            height = {
                "value": round(mean, 3),
                "confidence": round(conf, 3),
                "stdev_m": round(spread, 3),
                "samples": len(heights),
                "insufficient_data": False,
            }
        else:
            height = {
                "value": None,
                "confidence": 0.0,
                "stdev_m": None,
                "samples": len(heights),
                "insufficient_data": True,
                "note": (
                    f"{len(heights)} height estimate(s) — need "
                    f"{MIN_HEIGHT_SAMPLES} before averaging is meaningful"
                ),
            }

        return {
            "clothing_history": history[:200],
            "clothing_samples": len(rows),
            "outfits": outfits,
            "most_frequent_outfit": best_outfit,
            "most_frequent_outfit_note": (
                None if best_outfit else
                f"no outfit seen {MIN_OUTFIT_SAMPLES}+ times yet"
            ),
            "height": height,
            "face_covering": {
                "count": len(coverings),
                "incidents": coverings[:50],
                "kinds": sorted({c["kind"] for c in coverings if c["kind"]}),
            },
            "accessories": [
                {"kind": k, "count": v}
                for k, v in sorted(accessory_counts.items(), key=lambda kv: -kv[1])
            ],
            "insufficient_data": len(rows) == 0,
        }

    async def _speech(self, person_id: str) -> dict:
        quotes = await self._rows(
            "SELECT id,ts,text,confidence,duration_s FROM transcripts "
            "WHERE speaker_person_id=? ORDER BY ts DESC LIMIT 100",
            (person_id,),
        )
        evidence = await self._rows(
            "SELECT id,ts,name,source,confidence,transcript_id,note FROM name_evidence "
            "WHERE person_id=? ORDER BY ts DESC LIMIT 50",
            (person_id,),
        )
        return {
            "quotes": [
                {"transcript_id": q[0], "ts": q[1], "date": _day_key(q[1]),
                 "text": q[2], "confidence": q[3], "duration_s": q[4]}
                for q in quotes
            ],
            "quote_count": len(quotes),
            "name_evidence": [
                {"id": e[0], "ts": e[1], "name": e[2], "source": e[3],
                 "confidence": e[4], "transcript_id": e[5], "note": e[6]}
                for e in evidence
            ],
            "name_evidence_count": len(evidence),
            "insufficient_data": not quotes and not evidence,
            "note": (
                "attribution is only as good as who was on camera when the "
                "utterance was captured; quotes are never auto-attributed "
                "when more than one person was present"
            ),
        }

    async def _vehicles(self, person_id: str, sightings: list[dict]) -> dict:
        """Vehicles seen on the same camera within ±120 s of this person.

        This is co-occurrence, not ownership. The window and the hit count are
        both reported so the caller can judge the claim.
        """
        if not sightings:
            return {
                "vehicles": [], "method": "co-occurrence", "window_s": VEHICLE_WINDOW_S,
                "insufficient_data": True,
                "note": "no sightings of this person to correlate against",
            }
        lo = min(s["ts"] for s in sightings) - VEHICLE_WINDOW_S
        hi = max(s["ts"] for s in sightings) + VEHICLE_WINDOW_S
        rows = await self._rows(
            "SELECT vs.id, vs.ts, vs.vehicle_id, vs.camera_id, vs.plate_text, "
            "       v.plate, v.color, v.make, v.model, v.body_type "
            "FROM vehicle_sightings vs LEFT JOIN vehicles v ON v.id = vs.vehicle_id "
            "WHERE vs.ts BETWEEN ? AND ? ORDER BY vs.ts",
            (lo, hi),
        )
        by_vehicle: dict[str, dict] = {}
        for r in rows:
            _sid, ts, vid, cam, plate_text, plate, color, make, model, body = r
            if not vid:
                continue
            hit = any(
                s.get("camera_id") == cam and abs(s["ts"] - ts) <= VEHICLE_WINDOW_S
                for s in sightings
            )
            if not hit:
                continue
            entry = by_vehicle.setdefault(
                vid,
                {
                    "vehicle_id": vid, "plate": plate or plate_text, "color": color,
                    "make": make, "model": model, "body_type": body,
                    "count": 0, "first_ts": ts, "last_ts": ts, "cameras": set(),
                },
            )
            entry["count"] += 1
            entry["first_ts"] = min(entry["first_ts"], ts)
            entry["last_ts"] = max(entry["last_ts"], ts)
            if cam:
                entry["cameras"].add(cam)
        out = []
        for e in sorted(by_vehicle.values(), key=lambda d: -d["count"]):
            e["cameras"] = sorted(e["cameras"])
            out.append(e)
        return {
            "vehicles": out,
            "method": "co-occurrence",
            "window_s": VEHICLE_WINDOW_S,
            "candidates_scanned": len(rows),
            "insufficient_data": not out,
            "note": (
                "co-occurrence on the same camera within the window — this is "
                "not proof of ownership"
            ),
        }

    async def _associates(self, person_id: str, sightings: list[dict]) -> dict:
        if not sightings:
            return {
                "people": [], "window_s": ASSOCIATE_WINDOW_S,
                "min_cooccurrences": MIN_ASSOCIATE_COOCCURRENCES,
                "insufficient_data": True,
                "note": "no sightings of this person to correlate against",
            }
        lo = min(s["ts"] for s in sightings) - ASSOCIATE_WINDOW_S
        hi = max(s["ts"] for s in sightings) + ASSOCIATE_WINDOW_S
        rows = await self._rows(
            "SELECT person_id, ts, camera_id FROM screenshots "
            "WHERE person_id != ? AND ts BETWEEN ? AND ? "
            "UNION ALL "
            "SELECT person_id, ts, camera_id FROM appearance "
            "WHERE person_id IS NOT NULL AND person_id != ? AND ts BETWEEN ? AND ?",
            (person_id, lo, hi, person_id, lo, hi),
        )
        counts: dict[str, dict] = {}
        for other_id, ts, cam in rows:
            if not other_id:
                continue
            if not any(
                s.get("camera_id") == cam and abs(s["ts"] - ts) <= ASSOCIATE_WINDOW_S
                for s in sightings
            ):
                continue
            e = counts.setdefault(
                other_id,
                {"person_id": other_id, "count": 0, "cameras": set(),
                 "first_ts": ts, "last_ts": ts},
            )
            e["count"] += 1
            e["cameras"].add(cam)
            e["first_ts"] = min(e["first_ts"], ts)
            e["last_ts"] = max(e["last_ts"], ts)

        people: list[dict] = []
        for e in sorted(counts.values(), key=lambda d: -d["count"]):
            rec = await self.repo.get(e["person_id"])
            people.append(
                {
                    "person_id": e["person_id"],
                    "name": rec.name if rec else None,
                    "status": rec.status if rec else None,
                    "count": e["count"],
                    "cameras": sorted(c for c in e["cameras"] if c),
                    "first_ts": e["first_ts"],
                    "last_ts": e["last_ts"],
                    "confident": e["count"] >= MIN_ASSOCIATE_COOCCURRENCES,
                }
            )
        confident = [p for p in people if p["confident"]]
        return {
            "people": people[:25],
            "confident_count": len(confident),
            "window_s": ASSOCIATE_WINDOW_S,
            "min_cooccurrences": MIN_ASSOCIATE_COOCCURRENCES,
            "candidates_scanned": len(rows),
            "insufficient_data": not confident,
            "note": (
                "co-occurrence on the same camera inside the window; a single "
                "co-occurrence is a coincidence, not an association"
            ),
        }

    async def _media(self, person_id: str) -> dict:
        shots = await self._rows(
            "SELECT id,path,ts,confidence,camera_id,sharpness,kind FROM screenshots "
            "WHERE person_id=? AND deleted_ts IS NULL "
            "ORDER BY COALESCE(sharpness,0) DESC, COALESCE(confidence,0) DESC, ts DESC "
            "LIMIT 40",
            (person_id,),
        )
        clips = await self._rows(
            "SELECT id,ts,camera_id,label,frames,fps FROM clips "
            "WHERE deleted_ts IS NULL AND (person_id=? OR person_ids LIKE ?) "
            "ORDER BY ts DESC LIMIT 40",
            (person_id, f'%"{person_id}"%'),
        )
        views = await self._rows(
            "SELECT bin,capture_path,quality,yaw,pitch,ts FROM face_views "
            "WHERE person_id=? ORDER BY bin",
            (person_id,),
        )
        scored = sum(1 for s in shots if s[5] is not None)
        return {
            "captures": [
                {"id": s[0], "path": s[1], "ts": s[2], "confidence": s[3],
                 "camera_id": s[4], "sharpness": s[5], "kind": s[6]}
                for s in shots
            ],
            "capture_count": len(shots),
            "captures_with_sharpness": scored,
            "captures_ranked_by": "variance of Laplacian (sharpness), then detector score",
            "clips": [
                {"id": c[0], "ts": c[1], "camera_id": c[2], "label": c[3],
                 "frames": c[4], "fps": c[5]}
                for c in clips
            ],
            "clip_ids": [c[0] for c in clips],
            "face_views": [
                {"bin": v[0], "path": v[1], "quality": v[2], "yaw": v[3],
                 "pitch": v[4], "ts": v[5]}
                for v in views
            ],
            "insufficient_data": not shots,
        }

    async def _risk(self, rec) -> dict:
        incidents: list[dict] = []
        if self.store is not None:
            incidents = await self.store.incidents_for_person(rec.id, limit=50)
        else:
            rows = await self._rows(
                "SELECT id,ts,kind,severity,title,status FROM incidents "
                "WHERE person_ids LIKE ? ORDER BY ts DESC LIMIT 50",
                (f'%"{rec.id}"%',),
            )
            incidents = [
                {"id": r[0], "ts": r[1], "kind": r[2], "severity": r[3],
                 "title": r[4], "status": r[5]}
                for r in rows
            ]
        placeholders = ",".join("?" for _ in ANOMALY_EVENT_KINDS)
        anomaly_rows = await self._rows(
            f"SELECT kind, COUNT(*) FROM events WHERE person_id=? "
            f"AND kind IN ({placeholders}) GROUP BY kind",
            (rec.id, *ANOMALY_EVENT_KINDS),
        )
        by_kind = {r[0]: int(r[1]) for r in anomaly_rows}
        by_severity: dict[str, int] = {}
        for inc in incidents:
            sev = inc.get("severity") or "unknown"
            by_severity[sev] = by_severity.get(sev, 0) + 1
        return {
            "status": rec.status,
            "on_watchlist": rec.status == "watchlist",
            "flagged": bool(rec.flagged),
            "incidents": [
                {"id": i["id"], "ts": i["ts"], "kind": i["kind"],
                 "severity": i["severity"], "title": i.get("title"),
                 "status": i.get("status")}
                for i in incidents
            ],
            "incident_count": len(incidents),
            "open_incidents": sum(
                1 for i in incidents if i.get("status") == "open"
            ),
            "incidents_by_severity": by_severity,
            "anomaly_count": sum(by_kind.values()),
            "anomalies_by_kind": by_kind,
            "anomaly_kinds_counted": list(ANOMALY_EVENT_KINDS),
        }

    # ===================================================================
    # helpers
    # ===================================================================

    async def _sightings(self, person_id: str, limit: int = 2000) -> list[dict]:
        """Every timestamped observation of this person, from all sources.

        ``screenshots`` is the broadest (one row per saved capture), plus
        ``appearance`` rows and ``zone_visits`` entries so a person tracked
        without a capture still registers.
        """
        rows = await self._rows(
            "SELECT ts, camera_id, 'capture' FROM screenshots WHERE person_id=? "
            "UNION ALL "
            "SELECT ts, camera_id, 'appearance' FROM appearance WHERE person_id=? "
            "UNION ALL "
            "SELECT entered_at, camera_id, 'zone' FROM zone_visits WHERE person_id=? "
            "ORDER BY 1 DESC LIMIT ?",
            (person_id, person_id, person_id, int(limit)),
        )
        return [{"ts": float(r[0]), "camera_id": r[1], "source": r[2]} for r in rows]


def capability() -> dict:
    """Dossiers are pure SQL — always available."""
    return {"available": True, "reason": None, "hint": None}
