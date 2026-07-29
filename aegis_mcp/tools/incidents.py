"""Incidents — the wake-up path.

`wait_for_incident` is the single most important tool in this server. An agent
that parks on it is woken the instant AEGIS sees something, at any hour,
without polling.
"""
from typing import Any

from mcp.server.fastmcp import FastMCP

from ..client import AegisClient, is_error
from ..images import to_image


def register(mcp: FastMCP, api: AegisClient) -> None:

    @mcp.tool()
    async def wait_for_incident(timeout_s: float = 55.0,
                                min_severity: str = "") -> dict:
        """Block until AEGIS sees something worth waking you for.

        THIS IS HOW YOU GET TRIGGERED. Call it, and it returns either as soon
        as an incident is raised, or empty after `timeout_s`. An empty result
        is normal and means nothing happened — call it again immediately to
        keep watching. A loop of these calls is how you stay on duty overnight.

        `min_severity` (info|low|medium|high|critical) filters what is worth
        waking for; leave empty to be woken by everything.

        When one arrives, investigate before reporting: pull the evidence
        images, check the dossier, then notify the user with a verdict.
        """
        params: dict[str, Any] = {"timeout": max(5.0, min(timeout_s, 55.0))}
        if min_severity:
            params["min_severity"] = min_severity
        # Give the HTTP layer headroom beyond the server-side long-poll window
        # so a normal timeout comes back as an empty result, not a read error.
        result = await api.get("/api/incidents/wait", params=params,
                               tool="wait_for_incident",
                               timeout=params["timeout"] + 20.0)
        if is_error(result):
            return result
        incidents = result.get("incidents", [])
        return {
            "woken": bool(incidents),
            "incidents": incidents,
            "next_step": (
                "Investigate: get_incident_evidence, get_clip_frames, "
                "get_person_dossier — then notify_user and add_incident_note."
                if incidents else
                "Nothing happened. Call wait_for_incident again to keep watching."
            ),
        }

    @mcp.tool()
    async def list_incidents(status: str = "open", limit: int = 25,
                             kind: str = "", min_severity: str = "") -> dict:
        """Recent incidents. `status` is open | acknowledged | resolved | dismissed,
        or empty for all."""
        params: dict[str, Any] = {"limit": max(1, min(limit, 200))}
        if status:
            params["status"] = status
        if kind:
            params["kind"] = kind
        if min_severity:
            params["min_severity"] = min_severity
        return await api.get("/api/incidents", params=params, tool="list_incidents")

    @mcp.tool()
    async def get_incident(incident_id: str) -> dict:
        """Full detail of one incident, including any notes previously added."""
        return await api.get(f"/api/incidents/{incident_id}", tool="get_incident")

    @mcp.tool()
    async def get_incident_evidence(incident_id: str, max_images: int = 8) -> list[Any]:
        """Look at the pictures attached to an incident.

        Pulls the saved captures plus frames from the clip recorded at the time.
        Do this before forming any opinion about what happened.
        """
        inc = await api.get(f"/api/incidents/{incident_id}", tool="get_incident_evidence")
        if is_error(inc):
            return [inc]

        out: list[Any] = [
            f"Incident {inc.get('id')}: {inc.get('title')} "
            f"[{inc.get('kind')}/{inc.get('severity')}] in mode "
            f"{inc.get('mode')} on camera {inc.get('camera_id') or 'n/a'}"
        ]
        budget = max(1, min(max_images, 16))

        for rel in (inc.get("evidence") or [])[:budget]:
            data = await api.get_bytes(_capture_url(rel), tool="get_incident_evidence")
            if not isinstance(data, dict):
                img = to_image(data)
                if img:
                    out.append(f"Evidence: {rel}")
                    out.append(img)
                    budget -= 1

        clip_id = inc.get("clip_id")
        if clip_id and budget > 0:
            frames = await api.get(f"/api/clips/{clip_id}/frames",
                                   params={"count": budget},
                                   tool="get_incident_evidence")
            if not is_error(frames):
                out.append(f"Clip {clip_id}: {frames.get('total_frames', 0)} frames total")
                for f in frames.get("frames", []):
                    data = await api.get_bytes(f["url"], tool="get_incident_evidence")
                    if isinstance(data, dict):
                        continue
                    img = to_image(data)
                    if img:
                        out.append(f"frame {f['index']}")
                        out.append(img)

        if len(out) == 1:
            out.append("No imagery is attached to this incident.")
        return out

    @mcp.tool()
    async def acknowledge_incident(incident_id: str) -> dict:
        """Mark an incident as being worked on. It stays in the open list."""
        return await api.post(f"/api/incidents/{incident_id}/status",
                              json={"status": "acknowledged"},
                              tool="acknowledge_incident")

    @mcp.tool()
    async def resolve_incident(incident_id: str, note: str = "") -> dict:
        """Close an incident. Add a note saying what it turned out to be —
        that note is what the user reads later."""
        if note:
            await api.post(f"/api/incidents/{incident_id}/note", json={"text": note},
                           tool="resolve_incident")
        return await api.post(f"/api/incidents/{incident_id}/status",
                              json={"status": "resolved"}, tool="resolve_incident")

    @mcp.tool()
    async def dismiss_incident(incident_id: str, reason: str) -> dict:
        """Dismiss an incident as a false alarm. A reason is required — it is
        how the user learns which detections are not worth keeping."""
        await api.post(f"/api/incidents/{incident_id}/note",
                       json={"text": f"dismissed: {reason}"}, tool="dismiss_incident")
        return await api.post(f"/api/incidents/{incident_id}/status",
                              json={"status": "dismissed"}, tool="dismiss_incident")

    @mcp.tool()
    async def add_incident_note(incident_id: str, text: str) -> dict:
        """Record what you found and why you concluded it. This is the audit
        trail — write it as if the user will read it tomorrow, because they will."""
        return await api.post(f"/api/incidents/{incident_id}/note",
                              json={"text": text}, tool="add_incident_note")

    @mcp.tool()
    async def raise_incident(title: str, detail: str = "", kind: str = "manual",
                             severity: str = "", camera_id: str = "") -> dict:
        """Raise an incident yourself, for something AEGIS did not flag.

        Use when you spot something in footage the detectors missed. It goes
        into the same feed and notifies according to the current mode.
        """
        payload: dict[str, Any] = {"title": title, "detail": detail, "kind": kind}
        if severity:
            payload["severity"] = severity
        if camera_id:
            payload["camera_id"] = camera_id
        return await api.post("/api/incidents", json=payload, tool="raise_incident")


def _capture_url(rel: str) -> str:
    """Map a stored evidence path to its serving URL."""
    rel = rel.lstrip("/")
    if rel.startswith("api/") or rel.startswith("clips/"):
        return "/" + rel
    if rel.startswith("captures/"):
        return "/api/" + rel
    return f"/api/captures/{rel}"
