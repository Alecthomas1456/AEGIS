"""WiFi sensing and the spatial model of the home.

WiFi CSI sees through walls and in the dark, where cameras cannot. It reports
presence, coarse position, breathing and motion — not identity. Everything it
produces is an estimate and is labelled as such; report it that way.
"""
from mcp.server.fastmcp import FastMCP

from ..client import AegisClient


def register(mcp: FastMCP, api: AegisClient) -> None:

    @mcp.tool()
    async def get_room_counts() -> dict:
        """How many people are in each room, from WiFi sensing.

        Works in the dark, through walls, with no camera. Counts come from
        distinct breathing signatures, so a still person still registers.
        Each room carries a confidence — do not report a low-confidence count
        as fact.
        """
        return await api.get("/api/sensors/people", tool="get_room_counts")

    @mcp.tool()
    async def locate_people_wifi() -> dict:
        """Where people are in the house according to radio sensing.

        Positions are estimates derived from how bodies disturb the radio links
        between sensor nodes. Accuracy depends on how many nodes are placed and
        how well spread they are — `confidence` and `evidence` tell you how much
        to trust each one.
        """
        return await api.get("/api/sensors/rti", tool="locate_people_wifi")

    @mcp.tool()
    async def get_occupancy() -> dict:
        """Which rooms are normally occupied at this time of day, learned from
        history — and whether current occupancy is unusual."""
        return await api.get("/api/sensors/occupancy", tool="get_occupancy")

    @mcp.tool()
    async def list_sensors() -> dict:
        """Every WiFi sensing node: room, online state, signal, firmware, vitals."""
        result = await api.get("/api/sensors", tool="list_sensors")
        if isinstance(result, list):
            # Wrap the bare array: an empty list serialises to no content at
            # all, which reads to an agent as a failed call rather than
            # "no sensors are configured".
            return {"count": len(result), "sensors": result,
                    "note": None if result else
                    "No WiFi sensing nodes are configured on this install."}
        return result

    @mcp.tool()
    async def get_sensor_calibration() -> dict:
        """How far along the sensing layer's automatic self-calibration is.

        There is no manual calibration step. This reports progress and, when
        something is blocking, says in plain language exactly what is needed.
        """
        result = await api.get("/api/sensors/calibration", tool="get_sensor_calibration")
        if isinstance(result, dict) and result.get("ok") is False:
            # Older builds exposed this under /learning.
            return await api.get("/api/sensors/learning", tool="get_sensor_calibration")
        return result

    @mcp.tool()
    async def get_heatmap(floor: int = 0) -> dict:
        """Where people spend time on a floor, accumulated over the system's life."""
        return await api.get("/api/heatmap", params={"floor": floor}, tool="get_heatmap")

    # ------------------------------------------------------------ the world

    @mcp.tool()
    async def get_world_config() -> dict:
        """The spatial model of the home: floors, rooms, zone polygons, and where
        every camera and sensor is placed."""
        return await api.get("/api/world/config", tool="get_world_config")

    @mcp.tool()
    async def get_floorplan() -> dict:
        """Floors and zones in a compact form — the map you should reason about
        when someone asks where a person is or could go next."""
        cfg = await api.get("/api/world/config", tool="get_floorplan")
        if not isinstance(cfg, dict) or cfg.get("ok") is False:
            return cfg
        world = cfg.get("config", cfg)
        return {
            "floors": world.get("floors", []),
            "zones": [
                {
                    "id": z.get("id"), "name": z.get("name"), "floor": z.get("floor"),
                    "is_exterior": z.get("is_exterior", False),
                    "vertices": len(z.get("polygon", []) or []),
                }
                for z in world.get("zones", [])
            ],
            "cameras": [
                {"id": c.get("cam_id"), "name": c.get("name"),
                 "zone": c.get("zone"), "floor": c.get("floor"),
                 "placement": c.get("placement")}
                for c in world.get("cameras", [])
            ],
            "sensors": [
                {"id": s.get("node_id"), "room": s.get("room"), "floor": s.get("floor")}
                for s in world.get("sensors", [])
            ],
        }

    @mcp.tool()
    async def list_spaces() -> dict:
        """Every home ('space') configured — layout, 3D scan state and address."""
        return await api.get("/api/spaces", tool="list_spaces")

    @mcp.tool()
    async def activate_space(space_id: str) -> dict:
        """Switch the active home. Changes the whole spatial model and camera set."""
        return await api.post(f"/api/spaces/{space_id}/activate", tool="activate_space")
