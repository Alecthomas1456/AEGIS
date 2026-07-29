"""Identity: who these people are, and everything AEGIS has learned about them."""
from typing import Any

from mcp.server.fastmcp import FastMCP

from ..client import AegisClient, is_error
from ..images import to_image


def register(mcp: FastMCP, api: AegisClient) -> None:

    @mcp.tool()
    async def list_people(status: str = "") -> dict:
        """Everyone AEGIS knows about.

        `status` filters to known | unknown | repeat_unknown | watchlist.
        Unknowns are auto-created profiles for faces that have been seen but
        not named — naming one is how the user teaches the system.
        """
        people = await api.get("/api/persons", tool="list_people")
        if is_error(people):
            return people
        rows = people if isinstance(people, list) else people.get("persons", [])
        if status:
            rows = [p for p in rows if p.get("status") == status]
        return {"count": len(rows), "people": rows}

    @mcp.tool()
    async def get_person(person_id: str) -> dict:
        """One person's profile: name, status, visit count, first/last seen."""
        return await api.get(f"/api/persons/{person_id}", tool="get_person")

    @mcp.tool()
    async def get_person_dossier(person_id: str) -> dict:
        """Everything AEGIS knows about someone, assembled into one picture.

        Appearances over time, which cameras and rooms, typical hours, clothing
        history, quotes attributed to them, associated vehicles, who they arrive
        with, and any incidents involving them.

        Every number carries its sample count, and thin evidence is marked
        `insufficient_data` rather than being dressed up as a conclusion —
        respect that when you report it to the user.
        """
        return await api.get(f"/api/intel/dossier/{person_id}",
                             tool="get_person_dossier", timeout=45.0)

    @mcp.tool()
    async def get_person_images(person_id: str, max_images: int = 5) -> list[Any]:
        """Look at the best saved photographs of someone.

        Ranked by sharpness, so these are the most identifiable views AEGIS has.
        """
        shots = await api.get(f"/api/persons/{person_id}/screenshots",
                              tool="get_person_images")
        if is_error(shots):
            return [shots]
        rows = shots if isinstance(shots, list) else shots.get("screenshots", [])
        if not rows:
            return [{"ok": False, "error": f"no saved images for {person_id}"}]

        out: list[Any] = [f"{len(rows)} saved image(s) for {person_id}"]
        for shot in rows[:max(1, min(max_images, 12))]:
            url = shot.get("full_url") or shot.get("url")
            if not url:
                continue
            data = await api.get_bytes(url, tool="get_person_images")
            if isinstance(data, dict):
                continue
            img = to_image(data)
            if img:
                out.append(
                    f"{shot.get('kind', 'capture')} on {shot.get('camera_id', '?')}"
                    f" (sharpness {shot.get('sharpness', 0):.0f})"
                )
                out.append(img)
        return out

    @mcp.tool()
    async def rename_person(person_id: str, name: str) -> dict:
        """Give a person a name. This promotes an unknown profile to a known one,
        so AEGIS stops treating them as a stranger.

        Only do this when you are confident. A wrong name poisons every future
        recognition of that face.
        """
        return await api.post(f"/api/persons/{person_id}/rename",
                              data={"name": name}, tool="rename_person")

    @mcp.tool()
    async def set_person_status(person_id: str, status: str) -> dict:
        """Set a person's status: known, unknown, repeat_unknown or watchlist."""
        valid = {"known", "unknown", "repeat_unknown", "watchlist"}
        if status not in valid:
            return {"ok": False, "error": f"unknown status {status!r}",
                    "hint": f"expected one of: {', '.join(sorted(valid))}"}
        return await api.post(f"/api/persons/{person_id}/status",
                              data={"status": status}, tool="set_person_status")

    @mcp.tool()
    async def add_to_watchlist(person_id: str, reason: str = "") -> dict:
        """Flag someone. Every future sighting escalates to a high-severity
        incident regardless of mode."""
        result = await api.post(f"/api/persons/{person_id}/promote",
                                tool="add_to_watchlist")
        if reason and not is_error(result):
            await api.post("/api/incidents",
                           json={"kind": "manual", "title": f"Watchlisted {person_id}",
                                 "detail": reason, "severity": "info",
                                 "person_ids": [person_id]},
                           tool="add_to_watchlist")
        return result

    @mcp.tool()
    async def set_family(person_id: str, is_family: bool = True) -> dict:
        """Mark someone as household. Family suppresses routine alerts — they
        are supposed to be here."""
        return await api.post(f"/api/persons/{person_id}/family",
                              data={"is_family": str(bool(is_family)).lower()},
                              tool="set_family")

    @mcp.tool()
    async def merge_people(source_id: str, target_id: str) -> dict:
        """Merge two profiles that are the same person.

        The source is absorbed into the target: captures, embeddings and history
        move across. Irreversible — verify with get_person_images first.
        """
        if source_id == target_id:
            return {"ok": False, "error": "cannot merge a person into themselves"}
        return await api.post(f"/api/persons/{source_id}/merge",
                              data={"into": target_id}, tool="merge_people")

    @mcp.tool()
    async def delete_person(person_id: str) -> dict:
        """Delete a profile and everything attached to it. Irreversible."""
        return await api.delete(f"/api/persons/{person_id}", tool="delete_person")

    @mcp.tool()
    async def find_person_by_description(
        clothing_color: str = "", zone: str = "",
        seen_within_hours: float = 24.0, status: str = "",
    ) -> dict:
        """Search people by what they looked like and where they were.

        Useful when the user describes someone ("who was the guy in the red
        jacket by the garage yesterday?") rather than naming them.
        """
        params: dict[str, Any] = {"hours": max(0.1, seen_within_hours)}
        if clothing_color:
            params["color"] = clothing_color
        if zone:
            params["zone"] = zone
        if status:
            params["status"] = status
        return await api.get("/api/intel/search/people", params=params,
                             tool="find_person_by_description", timeout=45.0)

    @mcp.tool()
    async def get_person_timeline(person_id: str, days: int = 7) -> dict:
        """Where this person has been and when, zone by zone."""
        return await api.get(f"/api/stats/timeline/{person_id}",
                             params={"days": max(1, min(days, 90))},
                             tool="get_person_timeline")
