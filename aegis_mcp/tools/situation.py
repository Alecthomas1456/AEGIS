"""Situational awareness: what is happening right now, and on which camera."""
from typing import Any

from mcp.server.fastmcp import FastMCP

from ..client import AegisClient, is_error
from ..images import to_image


def register(mcp: FastMCP, api: AegisClient) -> None:

    @mcp.tool()
    async def get_status() -> dict:
        """Overall health of the AEGIS installation.

        Call this first in any new session. Tells you which cameras are live,
        which subsystems are available, and whether anything is broken.
        """
        health = await api.get("/health", tool="get_status")
        caps = await api.get("/api/capabilities", tool="get_status")
        mode = await api.get("/api/mode", tool="get_status")
        agent = await api.get("/api/agent", tool="get_status")
        return {
            "ok": not is_error(health),
            "health": health,
            "capabilities": caps,
            "security_mode": mode.get("mode") if isinstance(mode, dict) else None,
            "other_agents": agent,
        }

    @mcp.tool()
    async def run_self_test() -> dict:
        """Check every subsystem and report exactly what is broken and how to fix it.

        Use this when the user says something is not working, before guessing.
        """
        return await api.get("/api/self-test", tool="run_self_test")

    @mcp.tool()
    async def get_scene() -> dict:
        """Everyone AEGIS can see right now, across every camera and WiFi sensor.

        Each person carries their track id, identity (if recognised), position,
        zone, floor and threat score. `scene_age_s` tells you how fresh this is
        — anything above ~10 seconds means the cameras are not producing frames.
        """
        return await api.get("/api/scene", tool="get_scene")

    @mcp.tool()
    async def list_cameras() -> dict:
        """Every configured camera: id, friendly name, room, placement and whether
        it is currently running."""
        return {"cameras": await api.get("/api/cameras", tool="list_cameras")}

    @mcp.tool()
    async def get_camera_snapshot(camera_id: str) -> list[Any]:
        """Look at what a camera sees *right now*.

        Returns the current frame as an image you can examine directly. Use
        this before making any claim about what is happening on a camera.
        """
        data = await api.get_bytes(f"/api/snapshots/{camera_id}.jpg",
                                   tool="get_camera_snapshot")
        if isinstance(data, dict):
            return [data]
        img = to_image(data)
        if img is None:
            return [{"ok": False, "error": f"camera {camera_id} has no current frame",
                     "hint": "the camera may be stopped — check list_cameras"}]
        return [f"Live frame from {camera_id}", img]

    @mcp.tool()
    async def get_live_view(max_cameras: int = 6) -> list[Any]:
        """Look at every camera at once — a visual sweep of the whole property.

        The fastest way to answer "is anyone there?" with your own eyes rather
        than trusting the detector.
        """
        cams = await api.get("/api/cameras", tool="get_live_view")
        if is_error(cams):
            return [cams]
        out: list[Any] = []
        listed = cams if isinstance(cams, list) else cams.get("cameras", [])
        for cam in listed[:max(1, min(max_cameras, 12))]:
            cid = cam.get("cam_id") or cam.get("id") or cam.get("camera_id")
            if not cid:
                continue
            data = await api.get_bytes(f"/api/snapshots/{cid}.jpg", tool="get_live_view")
            if isinstance(data, dict):
                out.append(f"{cid}: no current frame")
                continue
            img = to_image(data)
            if img:
                out.append(f"{cam.get('name') or cid} ({cam.get('zone') or 'unplaced'})")
                out.append(img)
        if not out:
            return [{"ok": False, "error": "no camera produced a frame",
                     "hint": "run_self_test will say why"}]
        return out

    @mcp.tool()
    async def list_events(limit: int = 50, kind: str = "") -> dict:
        """Recent events from the log: detections, zone entries, alerts, notes.

        Lower-level and noisier than incidents. Use incidents for "what needs
        my attention" and events for "what happened, in detail".
        """
        events = await api.get("/api/events", params={"limit": max(1, min(limit, 500))},
                               tool="list_events")
        if is_error(events) or not kind:
            return {"events": events}
        rows = events if isinstance(events, list) else events.get("events", [])
        return {"events": [e for e in rows if e.get("kind") == kind]}

    @mcp.tool()
    async def get_stats() -> dict:
        """Aggregate numbers: people known, visits, events, busiest hours and zones."""
        return await api.get("/api/stats", tool="get_stats")

    @mcp.tool()
    async def get_security_mode() -> dict:
        """The active security mode, what it escalates, and any routine AEGIS has
        learned from the household's habits.

        Severity depends entirely on this — the same stranger is 'medium' in
        Home and 'critical' in Sleep.
        """
        return await api.get("/api/mode", tool="get_security_mode")

    @mcp.tool()
    async def set_security_mode(mode: str, note: str = "") -> dict:
        """Change the security mode.

        One of: disarmed, home, away, sleep, vacation. This materially changes
        what wakes the user, so confirm with them unless they asked for it or a
        standing instruction covers it.
        """
        valid = {"disarmed", "home", "away", "sleep", "vacation"}
        if mode not in valid:
            return {"ok": False, "error": f"unknown mode {mode!r}",
                    "hint": f"expected one of: {', '.join(sorted(valid))}"}
        return await api.post("/api/mode", json={"mode": mode, "note": note},
                              tool="set_security_mode")

    @mcp.tool()
    async def get_capabilities() -> dict:
        """What this install can actually do, and what needs installing.

        Check this before promising the user a capability — several features
        (audio transcription, plate OCR, 3D reconstruction) depend on optional
        packages that may not be present.
        """
        return await api.get("/api/capabilities", tool="get_capabilities")
