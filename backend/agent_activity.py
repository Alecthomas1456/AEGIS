"""A record of what the connected agent actually did.

The UI needs to show this. When AEGIS wakes Hermes at 3am and it spends ninety
seconds pulling clip frames and dossiers, the user should be able to see that
sequence afterwards rather than just the verdict.

Activity is captured automatically: every authenticated request made with an
API token is logged, and the MCP server tags its calls with an `X-Aegis-Tool`
header so entries are named after tools rather than URLs.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

log = logging.getLogger("aegis.agent")

_MAX_ENTRIES = 300


@dataclass
class ActivityEntry:
    ts: float
    agent: str
    tool: str
    path: str
    method: str
    ok: bool
    status: int
    duration_ms: float
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class AgentActivityLog:
    def __init__(self, hub=None) -> None:
        self.hub = hub
        self._entries: deque[ActivityEntry] = deque(maxlen=_MAX_ENTRIES)
        self._first_seen: dict[str, float] = {}
        self._last_seen: dict[str, float] = {}

    def record(
        self,
        *,
        agent: str,
        tool: str,
        path: str,
        method: str,
        status: int,
        duration_ms: float,
        detail: dict | None = None,
    ) -> ActivityEntry:
        entry = ActivityEntry(
            ts=time.time(),
            agent=agent,
            tool=tool,
            path=path,
            method=method,
            ok=200 <= status < 400,
            status=status,
            duration_ms=round(duration_ms, 1),
            detail=detail or {},
        )
        self._entries.append(entry)
        self._first_seen.setdefault(agent, entry.ts)
        self._last_seen[agent] = entry.ts
        self._broadcast(entry)
        return entry

    def _broadcast(self, entry: ActivityEntry) -> None:
        if self.hub is None:
            return
        import asyncio
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        # Fire-and-forget, but keep a reference so the task is not garbage
        # collected mid-flight (a real bug found elsewhere in this codebase).
        task = loop.create_task(
            self.hub.broadcast("stream", {"type": "agent_activity", **entry.to_dict()})
        )
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)

    def recent(self, limit: int = 50) -> list[dict]:
        items = list(self._entries)[-max(1, min(limit, _MAX_ENTRIES)):]
        return [e.to_dict() for e in reversed(items)]

    def agents(self) -> list[dict]:
        now = time.time()
        return [
            {
                "name": name,
                "first_seen": self._first_seen.get(name),
                "last_seen": ts,
                "idle_s": round(now - ts, 1),
                # An agent that has called something in the last two minutes is
                # live; anything older is probably parked on a long poll or gone.
                "connected": (now - ts) < 120,
            }
            for name, ts in sorted(self._last_seen.items(), key=lambda kv: -kv[1])
        ]

    def summary(self) -> dict:
        agents = self.agents()
        return {
            "connected": any(a["connected"] for a in agents),
            "agents": agents,
            "call_count": len(self._entries),
            "recent": self.recent(15),
        }
