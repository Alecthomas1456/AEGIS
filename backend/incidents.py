"""The incident bus — how AEGIS wakes an agent.

v1 nudged a local LLM through an `asyncio.Event`. v2 has no LLM. Instead every
noteworthy detection becomes an **Incident**: a persisted, addressable record
with evidence attached. Incidents are

* broadcast to the UI over ``/ws/stream``,
* pushed to the notification gate (macOS banner / Telegram),
* optionally POSTed to a webhook, and
* **awaited** by any number of long-polling MCP clients.

That last one is the important one. An external agent parks on
``wait_for_incident`` and is woken the moment something happens — including at
3am — then uses the rest of the MCP toolset to look at the footage and decide
what to do.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable

from .modes import Severity, severity_at_least

log = logging.getLogger("aegis.incidents")

INCIDENT_KINDS = (
    "person_detected", "unknown_person", "masked_person", "watchlist",
    "loitering", "perimeter", "forced_entry", "weapon", "vehicle",
    "fall", "occupancy_anomaly", "audio_alarm", "manual", "agent",
)

_OPEN_STATUSES = ("open", "acknowledged")


@dataclass
class Incident:
    id: str
    ts: float
    kind: str
    severity: Severity
    title: str
    detail: str = ""
    camera_id: str | None = None
    person_ids: list[str] = field(default_factory=list)
    clip_id: str | None = None
    zone: str | None = None
    floor: int | None = None
    mode: str = "home"
    evidence: list[str] = field(default_factory=list)
    status: str = "open"
    agent_notes: list[dict] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_row(cls, row) -> "Incident":
        return cls(
            id=row["id"],
            ts=row["ts"],
            kind=row["kind"],
            severity=row["severity"],
            title=row["title"],
            detail=row["detail"] or "",
            camera_id=row["camera_id"],
            person_ids=_load_json(row["person_ids"], []),
            clip_id=row["clip_id"],
            zone=row["zone"],
            floor=row["floor"],
            mode=row["mode"] or "home",
            evidence=_load_json(row["evidence"], []),
            status=row["status"] or "open",
            agent_notes=_load_json(row["agent_notes"], []),
            meta=_load_json(row["meta_json"], {}),
        )


def _load_json(raw: str | None, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except ValueError:
        log.warning("incident field held invalid JSON; using default")
        return default


def new_incident_id() -> str:
    return f"inc_{int(time.time())}_{secrets.token_hex(3)}"


class IncidentBus:
    """Persist, broadcast and await incidents.

    All DB access goes through the shared `aiosqlite` connection owned by
    `PersonRepository`, so there is exactly one writer path and one lock.
    """

    def __init__(self, repo, *, hub=None, gate=None, mode_manager=None) -> None:
        self.repo = repo
        self.hub = hub
        self.gate = gate
        self.modes = mode_manager
        self._waiters: set[asyncio.Queue] = set()
        self._webhook_url: str = ""
        self._webhook_failures = 0
        # De-duplication: (kind, camera, person) seen within this window is
        # folded into the existing open incident rather than raising a new one.
        # Without this a person standing in frame produces one incident per
        # detection tick and buries the user in noise.
        self._dedupe_window_s = 90.0
        self._recent: dict[tuple, tuple[str, float]] = {}

    # ------------------------------------------------------------- config

    def set_webhook(self, url: str) -> None:
        self._webhook_url = (url or "").strip()
        self._webhook_failures = 0

    # -------------------------------------------------------------- raise

    async def raise_incident(
        self,
        kind: str,
        *,
        title: str,
        severity: Severity | None = None,
        detail: str = "",
        camera_id: str | None = None,
        person_ids: list[str] | None = None,
        clip_id: str | None = None,
        zone: str | None = None,
        floor: int | None = None,
        evidence: list[str] | None = None,
        meta: dict | None = None,
        known_person: bool = False,
        indoors: bool = True,
        face_covered: bool = False,
        armed_zone: bool = False,
    ) -> Incident | None:
        """Create (or fold into) an incident. Returns None when deduplicated."""
        if kind not in INCIDENT_KINDS:
            log.warning("unknown incident kind %r — recording as 'manual'", kind)
            kind = "manual"

        mode = self.modes.mode if self.modes else "home"
        if severity is None and self.modes is not None:
            severity = self.modes.policy.severity_for(
                kind,
                known_person=known_person,
                indoors=indoors,
                face_covered=face_covered,
                armed_zone=armed_zone,
            )
        severity = severity or "info"

        pids = list(person_ids or [])
        # The title is part of the key on purpose. Keying on (kind, camera,
        # person) alone folded two genuinely different manual incidents into
        # one — and worse, swallowed the second silently, so an agent raising a
        # follow-up found it had vanished. A *recurring* detection repeats its
        # title; two distinct events do not.
        key = (kind, camera_id or "", pids[0] if pids else "", title.strip().lower())
        now = time.time()
        prior = self._recent.get(key)
        if prior and now - prior[1] < self._dedupe_window_s:
            inc_id, _ = prior
            self._recent[key] = (inc_id, now)
            await self._append_note(inc_id, "system", f"recurred at {time.strftime('%H:%M:%S')}")
            log.debug("incident %s deduplicated (%s)", inc_id, kind)
            return None

        inc = Incident(
            id=new_incident_id(),
            ts=now,
            kind=kind,
            severity=severity,
            title=title,
            detail=detail,
            camera_id=camera_id,
            person_ids=pids,
            clip_id=clip_id,
            zone=zone,
            floor=floor,
            mode=mode,
            evidence=list(evidence or []),
            meta=dict(meta or {}),
        )
        self._recent[key] = (inc.id, now)
        self._prune_recent(now)

        await self._persist(inc)
        log.info("incident %s [%s/%s] %s", inc.id, inc.kind, inc.severity, inc.title)

        await self._broadcast(inc)
        await self._notify(inc)
        self._wake_waiters(inc)
        self._fire_webhook(inc)
        return inc

    def _prune_recent(self, now: float) -> None:
        stale = [k for k, (_, ts) in self._recent.items()
                 if now - ts > self._dedupe_window_s * 4]
        for k in stale:
            self._recent.pop(k, None)

    # ------------------------------------------------------------ storage

    async def _persist(self, inc: Incident) -> None:
        await self.repo.execute_write(
            """INSERT INTO incidents
               (id, ts, kind, severity, title, detail, camera_id, person_ids,
                clip_id, zone, floor, mode, evidence, status, agent_notes, meta_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (inc.id, inc.ts, inc.kind, inc.severity, inc.title, inc.detail,
             inc.camera_id, json.dumps(inc.person_ids), inc.clip_id, inc.zone,
             inc.floor, inc.mode, json.dumps(inc.evidence), inc.status,
             json.dumps(inc.agent_notes), json.dumps(inc.meta)),
        )

    async def get(self, incident_id: str) -> Incident | None:
        rows = await self.repo.query("SELECT * FROM incidents WHERE id = ?", (incident_id,))
        return Incident.from_row(rows[0]) if rows else None

    async def list(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        min_severity: Severity | None = None,
        since: float | None = None,
        limit: int = 50,
    ) -> list[Incident]:
        sql = "SELECT * FROM incidents WHERE 1=1"
        args: list = []
        if status == "open":
            sql += f" AND status IN ({','.join('?' * len(_OPEN_STATUSES))})"
            args.extend(_OPEN_STATUSES)
        elif status:
            sql += " AND status = ?"
            args.append(status)
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        if since is not None:
            sql += " AND ts >= ?"
            args.append(since)
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(max(1, min(500, limit)))

        rows = await self.repo.query(sql, tuple(args))
        out = [Incident.from_row(r) for r in rows]
        if min_severity:
            out = [i for i in out if severity_at_least(i.severity, min_severity)]
        return out

    async def set_status(self, incident_id: str, status: str, *, by: str = "user") -> Incident | None:
        if status not in ("open", "acknowledged", "resolved", "dismissed"):
            raise ValueError(f"invalid incident status {status!r}")
        await self.repo.execute_write(
            "UPDATE incidents SET status = ? WHERE id = ?", (status, incident_id)
        )
        await self._append_note(incident_id, by, f"status → {status}")
        inc = await self.get(incident_id)
        if inc:
            await self._broadcast(inc)
        return inc

    async def add_note(self, incident_id: str, author: str, text: str) -> Incident | None:
        await self._append_note(incident_id, author, text)
        inc = await self.get(incident_id)
        if inc:
            await self._broadcast(inc)
        return inc

    async def _append_note(self, incident_id: str, author: str, text: str) -> None:
        rows = await self.repo.query(
            "SELECT agent_notes FROM incidents WHERE id = ?", (incident_id,)
        )
        if not rows:
            return
        notes = _load_json(rows[0]["agent_notes"], [])
        notes.append({"ts": time.time(), "author": author, "text": text})
        await self.repo.execute_write(
            "UPDATE incidents SET agent_notes = ? WHERE id = ?",
            (json.dumps(notes[-100:]), incident_id),
        )

    async def attach_evidence(self, incident_id: str, paths: list[str]) -> None:
        rows = await self.repo.query(
            "SELECT evidence FROM incidents WHERE id = ?", (incident_id,)
        )
        if not rows:
            return
        ev = _load_json(rows[0]["evidence"], [])
        for p in paths:
            if p not in ev:
                ev.append(p)
        await self.repo.execute_write(
            "UPDATE incidents SET evidence = ? WHERE id = ?",
            (json.dumps(ev[-50:]), incident_id),
        )

    # ------------------------------------------------------ wake-up path

    async def wait(self, *, since: float | None = None, timeout: float = 60.0,
                   min_severity: Severity | None = None) -> list[Incident]:
        """Long-poll for incidents. This is the agent's wake-up call.

        Returns immediately with anything already newer than `since`; otherwise
        blocks up to `timeout` seconds for the next one. An empty list means
        "nothing happened", which is a normal, expected answer.
        """
        if since is not None:
            backlog = await self.list(since=since + 1e-6, limit=50, min_severity=min_severity)
            if backlog:
                return list(reversed(backlog))

        q: asyncio.Queue = asyncio.Queue(maxsize=32)
        self._waiters.add(q)
        try:
            deadline = time.monotonic() + max(1.0, min(600.0, timeout))
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                try:
                    inc = await asyncio.wait_for(q.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    return []
                if min_severity and not severity_at_least(inc.severity, min_severity):
                    continue
                return [inc]
        finally:
            self._waiters.discard(q)

    def _wake_waiters(self, inc: Incident) -> None:
        for q in list(self._waiters):
            try:
                q.put_nowait(inc)
            except asyncio.QueueFull:
                # A waiter that is not draining is a waiter that has gone away;
                # it will time out and clean itself up.
                log.debug("incident waiter queue full — dropping notification")

    @property
    def waiter_count(self) -> int:
        return len(self._waiters)

    # ------------------------------------------------------------ fan-out

    async def _broadcast(self, inc: Incident) -> None:
        if self.hub is None:
            return
        try:
            await self.hub.broadcast("stream", {"type": "incident", **inc.to_dict()})
        except Exception as e:  # noqa: BLE001 - broadcast failure must not lose the incident
            log.warning("incident broadcast failed: %s", e, exc_info=True)

    async def _notify(self, inc: Incident) -> None:
        if self.gate is None:
            return
        policy = self.modes.policy if self.modes else None
        if policy and not policy.should_notify(inc.severity):
            return
        try:
            body = inc.detail or inc.title
            photo = inc.evidence[0] if inc.evidence else None
            await self.gate.fire(
                f"{inc.title} — {body}" if body != inc.title else inc.title,
                photo,
                kind=inc.kind,
                # The gate only lets severity="high" through quiet hours, which
                # is exactly what we want for high/critical incidents: a masked
                # stranger at 3am must not be silenced by the sleep schedule.
                severity="high" if inc.severity in ("high", "critical") else "medium",
            )
        except Exception as e:  # noqa: BLE001
            log.warning("incident notification failed: %s", e, exc_info=True)

    def _fire_webhook(self, inc: Incident) -> None:
        if not self._webhook_url or self._webhook_failures >= 5:
            return
        asyncio.get_running_loop().create_task(self._post_webhook(inc))

    async def _post_webhook(self, inc: Incident) -> None:
        import httpx
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.post(self._webhook_url, json=inc.to_dict())
                r.raise_for_status()
            self._webhook_failures = 0
        except Exception as e:  # noqa: BLE001
            self._webhook_failures += 1
            log.warning("incident webhook failed (%d/5): %s", self._webhook_failures, e)
            if self._webhook_failures >= 5:
                log.error("incident webhook disabled after 5 consecutive failures: %s",
                          self._webhook_url)


IncidentRaiser = Callable[..., Awaitable[Incident | None]]
