"""Recorded video and forensic extraction from it."""
from typing import Any

from mcp.server.fastmcp import FastMCP

from ..client import AegisClient, is_error
from ..images import to_image


def register(mcp: FastMCP, api: AegisClient) -> None:

    @mcp.tool()
    async def list_clips(limit: int = 20) -> dict:
        """Recorded motion clips, newest first.

        Every clip is a frame-by-frame recording that starts at first motion
        and ends once motion stops.
        """
        clips = await api.get("/api/clips", params={"limit": max(1, min(limit, 200))},
                              tool="list_clips")
        if is_error(clips):
            return clips
        rows = clips if isinstance(clips, list) else clips.get("clips", [])
        return {
            "count": len(rows),
            "clips": [
                {k: v for k, v in c.items() if k != "frame_urls"} for c in rows
            ],
        }

    @mcp.tool()
    async def get_clip_info(clip_id: str) -> dict:
        """Length, camera, timestamp and which people appear in a clip."""
        frames = await api.get(f"/api/clips/{clip_id}/frames", params={"count": 1},
                               tool="get_clip_info")
        clips = await api.get("/api/clips", params={"limit": 200}, tool="get_clip_info")
        rows = clips if isinstance(clips, list) else []
        meta = next((c for c in rows if c.get("id") == clip_id), None)
        return {"clip_id": clip_id, "meta": meta, "frames": frames}

    @mcp.tool()
    async def get_clip_frames(clip_id: str, count: int = 8,
                              start: float = 0.0, end: float = 1.0) -> list[Any]:
        """WATCH a clip: returns frames spread evenly across it as images.

        This is how you review footage. Frames are sampled across the whole
        clip rather than from the beginning, because the moment that matters is
        rarely in the first second.

        Narrow in with `start`/`end` (0.0-1.0 fractions of the clip) once you
        know roughly when something happened, and raise `count` for detail.
        """
        listing = await api.get(
            f"/api/clips/{clip_id}/frames",
            params={"count": max(1, min(count, 24)), "start": start, "end": end},
            tool="get_clip_frames",
        )
        if is_error(listing):
            return [listing]
        frames = listing.get("frames", [])
        if not frames:
            return [{"ok": False, "error": f"clip {clip_id} has no frames"}]

        out: list[Any] = [
            f"Clip {clip_id}: {listing.get('total_frames')} frames total, "
            f"showing {len(frames)} sampled across {start:.0%}-{end:.0%}"
        ]
        for f in frames:
            data = await api.get_bytes(f["url"], tool="get_clip_frames")
            if isinstance(data, dict):
                continue
            img = to_image(data)
            if img:
                out.append(f"frame {f['index']}")
                out.append(img)
        return out

    @mcp.tool()
    async def get_clip_video(clip_id: str) -> dict:
        """Render the clip to an MP4 and return its path, for playback or sharing.

        Requires ffmpeg. The first call encodes; later calls are instant.
        """
        head = await api.request("GET", f"/api/clips/{clip_id}/video.mp4",
                                 tool="get_clip_video", raw=True, timeout=180.0)
        if isinstance(head, dict) and head.get("ok") is False:
            return head
        return {
            "ok": True,
            "clip_id": clip_id,
            "url": f"{api.base_url}/api/clips/{clip_id}/video.mp4",
            "bytes": len(head) if isinstance(head, (bytes, bytearray)) else None,
        }

    @mcp.tool()
    async def search_clips(person_id: str = "", camera_id: str = "",
                           hours: float = 24.0, limit: int = 20) -> dict:
        """Find clips by who is in them, which camera, or how recent."""
        if person_id:
            clips = await api.get(f"/api/clips/for-person/{person_id}",
                                  params={"limit": limit}, tool="search_clips")
        else:
            clips = await api.get("/api/clips", params={"limit": 200},
                                  tool="search_clips")
        if is_error(clips):
            return clips
        rows = clips if isinstance(clips, list) else []
        import time
        cutoff = time.time() - max(0.1, hours) * 3600
        rows = [c for c in rows if c.get("ts", 0) >= cutoff]
        if camera_id:
            rows = [c for c in rows if c.get("camera_id") == camera_id]
        return {
            "count": len(rows[:limit]),
            "clips": [{k: v for k, v in c.items() if k != "frame_urls"}
                      for c in rows[:limit]],
        }

    @mcp.tool()
    async def delete_clip(clip_id: str, permanent: bool = False) -> dict:
        """Delete a clip. Soft by default (recoverable from the bin)."""
        return await api.delete(f"/api/clips/{clip_id}",
                               params={"permanent": str(permanent).lower()},
                               tool="delete_clip")

    # ------------------------------------------------------------ forensics

    @mcp.tool()
    async def extract_faces(clip_id: str = "", camera_id: str = "",
                            max_faces: int = 6) -> list[Any]:
        """Pull every distinct face out of a clip or a live camera frame.

        Returns cropped, upscaled faces you can examine, plus whichever
        identity AEGIS matched them to.
        """
        payload: dict[str, Any] = {"max_faces": max(1, min(max_faces, 16))}
        if clip_id:
            payload["clip_id"] = clip_id
        elif camera_id:
            payload["camera_id"] = camera_id
        else:
            return [{"ok": False, "error": "give either clip_id or camera_id"}]

        result = await api.post("/api/intel/faces/extract", json=payload,
                                tool="extract_faces", timeout=120.0)
        if is_error(result):
            return [result]

        out: list[Any] = [
            f"{len(result.get('faces', []))} face(s) found "
            f"({result.get('frames_scanned', 0)} frames scanned)"
        ]
        for face in result.get("faces", []):
            note = (f"quality {face.get('quality', 0):.2f}, "
                    f"identity: {face.get('person_name') or face.get('person_id') or 'unrecognised'}")
            data = await api.get_bytes(face["url"], tool="extract_faces") if face.get("url") else None
            out.append(note)
            if isinstance(data, (bytes, bytearray)):
                img = to_image(data, max_edge=512)
                if img:
                    out.append(img)
        return out

    @mcp.tool()
    async def analyze_appearance(person_id: str = "", clip_id: str = "") -> dict:
        """What someone was wearing and physically looked like.

        Clothing colours (measured in Lab space, not guessed), estimated height
        with its confidence, whether their face was covered and how, and any
        carried items. Confidence values are real — treat a low one as "we do
        not know" rather than a weak yes.
        """
        params: dict[str, Any] = {}
        if person_id:
            params["person_id"] = person_id
        if clip_id:
            params["clip_id"] = clip_id
        if not params:
            return {"ok": False, "error": "give either person_id or clip_id"}
        return await api.get("/api/intel/appearance", params=params,
                             tool="analyze_appearance", timeout=90.0)

    @mcp.tool()
    async def build_face_model(person_id: str) -> dict:
        """Assemble a multi-view face record for someone, toward a 3D model.

        Collects the best view of their face from each angle (frontal, left,
        right, up, down), aligns them, and reports coverage — including exactly
        which angle is still missing so the user knows what is needed.

        Read the `mesh_available` field honestly when reporting: without a
        3D morphable-model basis installed this produces an aligned multi-view
        atlas and landmark point set, not a photoreal mesh.
        """
        return await api.post(f"/api/intel/face-model/{person_id}",
                              tool="build_face_model", timeout=180.0)

    @mcp.tool()
    async def get_face_coverage(person_id: str) -> dict:
        """Which angles of someone's face AEGIS has, and what is still missing."""
        return await api.get(f"/api/intel/face-model/{person_id}/coverage",
                             tool="get_face_coverage")

    @mcp.tool()
    async def detect_license_plates(clip_id: str = "", camera_id: str = "") -> dict:
        """Read license plates from a clip or a live camera frame.

        Returns plate text with a confidence per read. Never report a plate to
        the user without its confidence — OCR on a moving vehicle at night is
        frequently wrong, and a wrong plate is worse than none.
        """
        payload: dict[str, Any] = {}
        if clip_id:
            payload["clip_id"] = clip_id
        elif camera_id:
            payload["camera_id"] = camera_id
        else:
            return {"ok": False, "error": "give either clip_id or camera_id"}
        return await api.post("/api/intel/plates", json=payload,
                              tool="detect_license_plates", timeout=120.0)

    @mcp.tool()
    async def list_vehicles(hours: float = 168.0) -> dict:
        """Vehicles AEGIS has seen, with plates, colours and sighting counts."""
        return await api.get("/api/intel/vehicles", params={"hours": hours},
                             tool="list_vehicles")

    @mcp.tool()
    async def get_vehicle(vehicle_id: str) -> dict:
        """One vehicle: every sighting, plate reads and which people it arrived with."""
        return await api.get(f"/api/intel/vehicles/{vehicle_id}", tool="get_vehicle")

    # --------------------------------------------------------------- audio

    @mcp.tool()
    async def transcribe_recent_audio(minutes: float = 10.0) -> dict:
        """What has been said near the microphone recently, transcribed locally.

        Audio never leaves the machine. Returns nothing if audio capture is
        disabled — check `get_capabilities` first.
        """
        return await api.get("/api/intel/transcripts",
                             params={"minutes": max(0.5, min(minutes, 1440))},
                             tool="transcribe_recent_audio", timeout=60.0)

    @mcp.tool()
    async def search_transcripts(query: str, days: float = 7.0) -> dict:
        """Search everything that has been said for a word or phrase."""
        return await api.get("/api/intel/transcripts/search",
                             params={"q": query, "days": days},
                             tool="search_transcripts", timeout=60.0)

    @mcp.tool()
    async def get_name_suggestions() -> dict:
        """Names AEGIS overheard that may belong to unidentified people.

        When someone says "I'm Dave" on camera, this pairs that with whoever was
        present. These are SUGGESTIONS with confidence — confirm with the user
        before calling rename_person.
        """
        return await api.get("/api/intel/name-suggestions", tool="get_name_suggestions")
