"""The AEGIS MCP server.

Exposes an entire home-security system as tools an external agent can drive:
see the cameras, review recorded video frame by frame, read the dossier on a
person, locate people through walls by radio, change the security mode, and —
crucially — *be woken* by an incident at three in the morning.

Run it with `python -m aegis_mcp`. It speaks stdio, so any MCP client
(Claude Code, Hermes, anything else) can attach.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from .client import AegisClient
from .tools import control, incidents, media, people, sensing, situation

log = logging.getLogger("aegis.mcp")

INSTRUCTIONS = """\
You are connected to AEGIS, a local home-security system. It watches cameras,
recognises faces, senses people through walls over WiFi, records motion, and
transcribes audio. It has no reasoning of its own — you are its judgement.

How to work with it:

1. `get_status` first in a new session. It tells you what is live and what is
   broken. `get_capabilities` says which optional features are installed.

2. `wait_for_incident` is how you get triggered. Call it in a loop. It blocks
   until something happens and returns immediately when it does. This is what
   lets you be on duty overnight without polling.

3. When an incident arrives, LOOK before you conclude. `get_incident_evidence`
   returns the actual images. `get_clip_frames` walks the recorded video.
   `get_camera_snapshot` shows the live view. Never characterise an event you
   have not looked at.

4. Then place it in context: `get_person_dossier` for who they are and whether
   they have been here before, `get_room_counts` and `locate_people_wifi` for
   where they are in the house now, `analyze_appearance` for what they look
   like, `detect_license_plates` for a vehicle.

5. Report with `notify_user`, and record your reasoning with
   `add_incident_note`, then `resolve_incident` or `dismiss_incident`.

Judgement matters more than thoroughness. Waking someone at 3am for a cat is a
failure; missing a person at their back door is a worse one. Severity is
already mode-aware — the same stranger is routine in Home and critical in
Sleep — so trust the severity AEGIS assigns and use your own eyes to confirm
or downgrade it.

Be honest about uncertainty. Confidence values in this system are real. A
license plate read at 0.4 confidence is a guess; say so. A WiFi position is an
estimate, not a fix. Never present an inference as an observation.
"""


def build_server(api: AegisClient | None = None) -> FastMCP:
    api = api or AegisClient()
    mcp = FastMCP("aegis", instructions=INSTRUCTIONS)

    situation.register(mcp, api)
    incidents.register(mcp, api)
    people.register(mcp, api)
    media.register(mcp, api)
    sensing.register(mcp, api)
    control.register(mcp, api)

    _register_resources(mcp, api)
    _register_prompts(mcp)
    return mcp


def _register_resources(mcp: FastMCP, api: AegisClient) -> None:
    guides = Path(__file__).parent / "guides"

    @mcp.resource("aegis://status", mime_type="application/json")
    async def status_resource() -> str:
        import json
        return json.dumps(await api.get("/health"), indent=2)

    @mcp.resource("aegis://incidents/open", mime_type="application/json")
    async def open_incidents() -> str:
        import json
        return json.dumps(
            await api.get("/api/incidents", params={"status": "open", "limit": 25}),
            indent=2, default=str,
        )

    @mcp.resource("aegis://people", mime_type="application/json")
    async def people_resource() -> str:
        import json
        return json.dumps(await api.get("/api/persons"), indent=2, default=str)

    @mcp.resource("aegis://world", mime_type="application/json")
    async def world_resource() -> str:
        import json
        return json.dumps(await api.get("/api/world/config"), indent=2, default=str)

    @mcp.resource("aegis://guide/investigation", mime_type="text/markdown")
    def investigation_guide() -> str:
        path = guides / "investigation.md"
        return path.read_text() if path.exists() else "Guide not installed."

    @mcp.resource("aegis://guide/setup", mime_type="text/markdown")
    def setup_guide() -> str:
        path = guides / "setup.md"
        return path.read_text() if path.exists() else "Guide not installed."


def _register_prompts(mcp: FastMCP) -> None:

    @mcp.prompt()
    def stand_watch(min_severity: str = "low") -> str:
        """Go on duty: wait for incidents and investigate each one."""
        return f"""\
Go on watch over AEGIS.

Loop indefinitely:
1. Call `wait_for_incident` with timeout_s=55 and min_severity="{min_severity}".
2. If it returns empty, call it again immediately. That is normal.
3. If an incident arrives:
   a. `get_incident_evidence` — look at the images before forming a view.
   b. If a clip is attached, `get_clip_frames` across the whole clip.
   c. If a person is involved, `get_person_dossier`.
   d. `get_room_counts` and `get_scene` to see whether they are still present.
   e. Decide: real threat, benign, or unclear.
   f. `notify_user` — one clear line, `urgency="critical"` only for a genuine
      emergency. Attach the most informative image path if you have one.
   g. `add_incident_note` with what you saw and why you concluded it.
   h. `resolve_incident` or `dismiss_incident` with a reason.

Do not wake the user for pets, weather, passing cars on the street, or family
members. Do wake them for anyone unrecognised inside the house, any covered
face, any forced entry, any weapon, and any fall.
"""

    @mcp.prompt()
    def investigate_incident(incident_id: str) -> str:
        """Investigate one specific incident thoroughly."""
        return f"""\
Investigate AEGIS incident {incident_id}.

1. `get_incident` for the record.
2. `get_incident_evidence` — look at every attached image.
3. If a clip is attached, `get_clip_frames` with count=12 across the full clip,
   then narrow with start/end around the moment of interest and pull more.
4. `extract_faces` on the clip if a face is visible but unidentified.
5. `analyze_appearance` for clothing, height and whether the face was covered.
6. `detect_license_plates` if a vehicle appears.
7. `get_person_dossier` for anyone identified — have they been here before?
8. `get_scene` and `get_room_counts` — is the person still in the house?

Then write up what you found with `add_incident_note`, tell the user with
`notify_user`, and set the incident's status.

State plainly what you could not determine. An honest "I could not see their
face" is more useful than a confident guess.
"""

    @mcp.prompt()
    def nightly_report() -> str:
        """Summarise the last 24 hours."""
        return """\
Write the user a summary of the last 24 hours at their home.

Gather: `get_stats`, `list_incidents` (status="", limit=50),
`list_events` (limit=200), `list_clips`, `get_room_counts`, `get_security_mode`.

Report:
- Anything that needed attention, and how it resolved.
- Who came and went, and when. Name people where AEGIS knows them.
- Anything unusual against the household's normal pattern.
- Any part of the system that is not working (`run_self_test`).

Keep it short and concrete. Use `send_report` for the write-up and
`notify_user` for a one-line headline. No filler, no restating the obvious.
"""

    @mcp.prompt()
    def identify_unknown_person(person_id: str) -> str:
        """Work out who an unidentified person is."""
        return f"""\
Try to identify AEGIS person {person_id}.

1. `get_person` and `get_person_images` — look at every saved capture.
2. `get_person_dossier` — when do they come, how often, which door, who with?
3. `get_face_coverage` — do we have enough angles to be sure it is one person?
4. `search_clips` with person_id to see them in motion.
5. `get_name_suggestions` — did anyone say a name while they were present?
6. `list_people` — could this be a duplicate of an existing profile? Compare
   images before suggesting `merge_people`.

Pattern is often the answer: someone arriving every Tuesday at 09:00 by the
front door is a cleaner or a delivery, not an intruder.

Present your conclusion with the evidence for it and ask the user to confirm
before you `rename_person`. Do not name someone on a guess — a wrong name
corrupts every future recognition of that face.
"""

    @mcp.prompt()
    def setup_walkthrough() -> str:
        """Help the user finish setting AEGIS up."""
        return """\
Help the user finish setting up AEGIS.

Start with `get_setup_state` and `run_self_test`. Work through what is
outstanding one item at a time, most important first — security before
features. For each: say what it does for them in one sentence, then do what you
can with the tools (`add_camera`, `update_settings`, `set_security_mode`) and
tell them precisely what they must do themselves.

If something needs an install, give the exact command. Do not skip an item
silently, and do not present an unfinished step as done.
"""

    @mcp.prompt()
    def find_person(description: str) -> str:
        """Find someone from a plain description."""
        return f"""\
The user is looking for: {description}

Work it out with `find_person_by_description`, `list_people`, `search_clips`
and `list_events`. When you have candidates, pull `get_person_images` and look
at them before answering. Show the user the images alongside your answer, and
say how confident you are.
"""


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("AEGIS_MCP_LOG", "WARNING").upper(),
        # stdio is the MCP transport — logs must go to stderr or they corrupt it.
        format="%(levelname)s %(name)s: %(message)s",
    )
    build_server().run(transport="stdio")
