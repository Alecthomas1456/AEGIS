"""Configuring AEGIS, and reaching the user.

These tools change how the system behaves. Prefer asking before using them
unless the user has given a standing instruction — an agent that silently
retunes someone's home security is worse than one that asks twice.
"""
from typing import Any

from mcp.server.fastmcp import FastMCP

from ..client import AegisClient, is_error


def register(mcp: FastMCP, api: AegisClient) -> None:

    @mcp.tool()
    async def notify_user(title: str, body: str = "", urgency: str = "normal",
                          image_path: str = "") -> dict:
        """Reach the user: desktop banner, configured alerter, and the event log.

        `urgency="critical"` overrides quiet hours — reserve it for genuine
        emergencies (intruder, weapon, fall). Anything else respects the user's
        notification settings, which is the correct default.

        Say what happened and what you concluded, in one line. "Unknown man in
        a dark hood at the back door, 03:12, still there" beats "Alert:
        incident detected".
        """
        payload: dict[str, Any] = {"title": title, "body": body, "urgency": urgency}
        if image_path:
            payload["image_path"] = image_path
        return await api.post("/api/notify", json=payload, tool="notify_user")

    @mcp.tool()
    async def send_report(title: str, markdown: str) -> dict:
        """Write a report the user can read later — a nightly summary, an
        investigation write-up. Saved to disk and surfaced in the UI."""
        return await api.post("/api/report", json={"title": title, "markdown": markdown},
                              tool="send_report")

    @mcp.tool()
    async def list_reports() -> dict:
        """Every report written so far, newest first.

        Check here before writing a nightly summary so you do not repeat one
        the user has already read.
        """
        return await api.get("/api/reports", tool="list_reports")

    @mcp.tool()
    async def get_settings() -> dict:
        """Every runtime setting, with its current value."""
        return await api.get("/api/settings", tool="get_settings")

    @mcp.tool()
    async def update_settings(settings: dict) -> dict:
        """Change runtime settings.

        Pass only the keys you intend to change, e.g.
        `{"motion_record": true, "quiet_hours_start": 23}`.
        Call get_settings first to see what exists and what it is now.
        """
        if not isinstance(settings, dict) or not settings:
            return {"ok": False, "error": "pass a non-empty object of settings to change"}
        return await api.post("/api/settings", json=settings, tool="update_settings")

    @mcp.tool()
    async def add_camera(source: str, name: str = "", zone: str = "",
                         floor: int = 0, placement: str = "inside") -> dict:
        """Add a camera.

        `source` is a device or stream URI: `cv://0` for the first local camera,
        `rtsp://user:pass@host/stream` for an IP camera.
        """
        payload = {"source": source, "name": name or source, "zone": zone,
                   "floor": floor, "placement": placement}
        return await api.post("/api/cameras/add", data=payload, tool="add_camera")

    @mcp.tool()
    async def remove_camera(cam_id: str) -> dict:
        """Remove a camera permanently, along with its placement in the house.

        Recorded clips and person records are kept. To stop a camera
        temporarily, use toggle_camera instead.
        """
        return await api.delete(f"/api/cameras/{cam_id}", tool="remove_camera")

    @mcp.tool()
    async def toggle_camera(cam_id: str) -> dict:
        """Start or stop a camera without removing it.

        A stopped camera records nothing and produces no frames — check
        list_cameras for its current state before assuming which way this
        will flip it.
        """
        return await api.post(f"/api/cameras/{cam_id}/toggle", tool="toggle_camera")

    @mcp.tool()
    async def get_setup_state() -> dict:
        """What is set up and what is still outstanding.

        Use this to walk a user through finishing configuration — it names the
        remaining steps rather than making you infer them.
        """
        auth = await api.get("/api/auth/status", tool="get_setup_state")
        caps = await api.get("/api/capabilities", tool="get_setup_state")
        world = await api.get("/api/world/config", tool="get_setup_state")
        cams = await api.get("/api/cameras", tool="get_setup_state")
        spaces = await api.get("/api/spaces", tool="get_setup_state")

        cfg = world.get("config", world) if isinstance(world, dict) else {}
        camera_list = cams if isinstance(cams, list) else []
        space_list = spaces.get("spaces", []) if isinstance(spaces, dict) else []

        outstanding: list[str] = []
        if isinstance(auth, dict) and auth.get("setup_required"):
            outstanding.append("No passcode set — this install is unsecured.")
        if not camera_list:
            outstanding.append("No cameras configured.")
        if not cfg.get("zones"):
            outstanding.append("No rooms mapped, so events cannot be located.")
        if not any(s.get("has_splat") or s.get("has_model") for s in space_list):
            outstanding.append("No 3D scan of the home yet.")
        if isinstance(caps, dict):
            intel = caps.get("intel") or {}
            for feature, info in intel.items():
                if isinstance(info, dict) and info.get("available") is False and info.get("hint"):
                    outstanding.append(f"{feature} unavailable: {info['hint']}")

        return {
            "complete": not outstanding,
            "outstanding": outstanding,
            "cameras": len(camera_list),
            "zones": len(cfg.get("zones", [])),
            "spaces": len(space_list),
            "authenticated": not (isinstance(auth, dict) and auth.get("setup_required")),
        }

    @mcp.tool()
    async def get_agent_activity(limit: int = 30) -> dict:
        """What agents (including you) have recently done through this API.

        Useful for handing over, or checking whether another agent is already
        on duty before you start waiting for incidents.
        """
        return await api.get("/api/agent/activity",
                             params={"limit": max(1, min(limit, 200))},
                             tool="get_agent_activity")

    @mcp.tool()
    async def acknowledge_all_incidents(max_count: int = 20) -> dict:
        """Acknowledge every open incident at once — a way to clear a backlog
        after reviewing it. Say what you reviewed in a note first."""
        listing = await api.get("/api/incidents", params={"status": "open",
                                                          "limit": max_count},
                                tool="acknowledge_all_incidents")
        if is_error(listing):
            return listing
        ids = [i["id"] for i in listing.get("incidents", [])]
        for iid in ids:
            await api.post(f"/api/incidents/{iid}/status",
                           json={"status": "acknowledged"},
                           tool="acknowledge_all_incidents")
        return {"ok": True, "acknowledged": len(ids), "ids": ids}
