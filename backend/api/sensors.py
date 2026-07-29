"""Runtime WiFi-sensor management: list, add, edit, remove, toggle, calibrate.

Same shape as ``api/cameras.py``. Each mutation broadcasts a WorldConfigMsg so
every open client updates the 3D house + Signals tab live.
"""
from __future__ import annotations

import logging
import time
from typing import Callable

from fastapi import APIRouter, Form, HTTPException
from pydantic import BaseModel

from ..schemas import WorldConfigMsg
from ..world import SensorSpec, WorldStore, sensor_id_for_source

try:
    from ..onboarding.flasher import CURRENT_FW as _CURRENT_FW
except Exception:  # noqa: BLE001
    _CURRENT_FW = "esp32s3-1.5"

log = logging.getLogger("aegis.api.sensors")



class AddSensorRequest(BaseModel):
    source: str = ""          # mocksensor://N, csiws://<id>, mmwave://<id>
    name: str = ""
    zone: str = ""
    room: str = ""
    floor: int = 0
    role: str = "presence"
    kind: str = "csi"


def make_sensors_router(
    state,
    store: WorldStore,
    hub,
    start_sensor: Callable[[str], bool],
    stop_sensor: Callable[[str], bool],
) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/sensors", tags=["sensors"])

    @router.get("")
    async def list_sensors():
        cfg = store.get()
        scene = getattr(state, "latest_sensor_scene", {}) or {}
        live = getattr(state, "sensor_ingest_live", {}) or {}
        health = getattr(state, "sensor_health", {}) or {}
        _ota_psks = getattr(state, "ota_psks", None)
        out = []
        now = time.time()
        ppv = getattr(state, "per_person_vitals", {}) or {}
        node_sig = getattr(state, "node_signal", {}) or {}
        srcs = getattr(state, "sensor_sources", {}) or {}
        for s in cfg.sensors:
            snap = scene.get(s.node_id, {})
            # Multi-person: count by distinct heartbeats (per-person vitals).
            pv = ppv.get(s.node_id)
            pv_fresh = bool(pv) and (now - float(pv.get("ts", 0)) < 8.0)
            heartbeats = [p.get("heart_bpm") for p in pv["people"]] if pv_fresh else []
            # ONLINE = the board is connected (its ingest WebSocket is live) OR,
            # for mock/demo nodes, fresh data exists. This makes a connected
            # board (green LED) always read online even if CSI momentarily gaps.
            streaming = bool(snap) and (now - float(snap.get("ts", 0)) < 8.0)
            ent = live.get(s.node_id)
            ws_live = bool(ent) and (now - float(ent.get("ts", 0))) < 15.0
            online = ws_live or streaming
            hb = health.get(s.node_id, {})
            out.append(
                {
                    "node_id": s.node_id,
                    "source": s.source,
                    "name": s.name or s.node_id,
                    "kind": s.kind,
                    "role": s.role,
                    "zone": s.zone,
                    "room": s.room,
                    "floor": s.floor,
                    "coverage_radius": s.coverage_radius,
                    "paired_camera": s.paired_camera,
                    "world_position": list(s.world_position),
                    # "unplaced" = still at (near) the world origin → the user
                    # hasn't dragged it to its real spot yet, so localization
                    # can't place people correctly. Drives a setup nudge in the UI.
                    "unplaced": (abs(s.world_position[0]) < 0.4 and abs(s.world_position[2]) < 0.4),
                    "online": online,
                    "streaming": streaming,   # CSI data actively flowing
                    # Live readings (present iff a frame has been produced).
                    "present": snap.get("present", False),
                    "motion": snap.get("motion", "none"),
                    "occupancy": snap.get("occupancy", 0),
                    # People counted by DISTINCT heartbeats in this board's room,
                    # plus each person's heart rate. Falls back to presence(1/0).
                    "people_count": (pv["count"] if pv_fresh else (1 if snap.get("present") else 0)),
                    "heartbeats": heartbeats,
                    "breathing_bpm": snap.get("breathing_bpm"),
                    "heart_bpm": snap.get("heart_bpm"),
                    "rssi": snap.get("rssi", hb.get("rssi", s.rssi)),
                    # Sensing strength → signal bars (0-4): how strongly THIS
                    # board detects a person (lock consistency + signal above its
                    # empty level). Near board = 4 bars, far/clear = low. This is
                    # the meaningful "signal" the bars should show — not WiFi RSSI.
                    "signal_bars": int(node_sig.get(s.node_id, {}).get("bars", 0)),
                    "sensing_strength": float(node_sig.get(s.node_id, {}).get("signal", 0.0)),
                    # Demo/mock nodes: what scenario they're simulating (so the UI
                    # can show a scenario dropdown). Empty string for real boards.
                    "is_mock": s.source.startswith("mocksensor://"),
                    "scenario": getattr(srcs.get(s.node_id), "scenario", ""),
                    # Board health from heartbeats (for the node card + support).
                    "fw": hb.get("fw", ""),
                    "uptime_s": hb.get("uptime", 0),
                    "ip": hb.get("ip", ""),       # LAN IP (enables OTA over WiFi)
                    # OTA only works if the board has a provisioned PSK (flashed
                    # via the PSK-aware flow). Else we show the USB "Update".
                    "ota_ready": (
                        bool(hb.get("ip"))
                        and s.firmware == "ruview"
                        and bool(_ota_psks and _ota_psks.get(s.node_id))
                    ),
                    # Firmware currency: only nag AEGIS-firmware nodes that are
                    # behind. RuView nodes ARE on the target firmware — no nag.
                    "current_fw": _CURRENT_FW,
                    "needs_update": (
                        s.firmware == "aegis"
                        and bool(hb.get("fw"))
                        and hb.get("fw") != _CURRENT_FW
                    ),
                }
            )
        return out

    @router.post("/add")
    async def add_sensor(req: AddSensorRequest):
        cfg = store.get()
        # Default to the next free mock source so the UI "+ Demo node" button
        # works with no body.
        source = req.source.strip()
        if not source:
            used = {
                int(s.source.removeprefix("mocksensor://"))
                for s in cfg.sensors
                if s.source.startswith("mocksensor://")
            }
            nxt = next(i for i in range(100) if i not in used)
            source = f"mocksensor://{nxt}"
        if any(s.source == source for s in cfg.sensors):
            raise HTTPException(409, "a sensor with that source already exists")
        node_id = sensor_id_for_source(source)
        spec = SensorSpec(
            node_id=node_id,
            source=source,
            name=req.name or node_id,
            kind="mmwave" if source.startswith("mmwave://") else req.kind,
            zone=req.zone,
            room=req.room,
            floor=req.floor,
            role=req.role,
        )
        cfg.sensors.append(spec)
        new = store.set(cfg)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        started = start_sensor(source)
        return {"ok": True, "node_id": node_id, "online": started}

    @router.post("/{node_id}/edit")
    async def edit_sensor(
        node_id: str,
        name: str = Form(""),
        room: str = Form(""),
        zone: str = Form(""),
        role: str = Form(""),
        floor: str = Form(""),
        paired_camera: str = Form(""),
    ):
        cfg = store.get()
        if not any(s.node_id == node_id for s in cfg.sensors):
            raise HTTPException(404, "sensor not found")
        patch: dict = {}
        if name != "":
            patch["name"] = name.strip()
        if room != "":
            patch["room"] = room.strip()
        if zone != "":
            patch["zone"] = zone.strip()
        if role in ("presence", "anchor", "vitals"):
            patch["role"] = role
        if floor != "":
            try:
                patch["floor"] = int(floor)
            except ValueError:
                pass
        if paired_camera != "":
            patch["paired_camera"] = paired_camera.strip()
        new = store.update_sensor(node_id, patch)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        return {"ok": True}

    @router.post("/remove-all")
    async def remove_all():
        """Wipe every WiFi node (and stop their pipelines) — one-click cleanup
        for when duplicates pile up. Mock/demo nodes return on Testing mode."""
        cfg = store.get()
        scene = getattr(state, "latest_sensor_scene", {})
        for s in list(cfg.sensors):
            stop_sensor(s.source)
            scene.pop(s.node_id, None)
        n = len(cfg.sensors)
        cfg.sensors = []
        new = store.set(cfg)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        return {"ok": True, "removed": n}

    @router.get("/discovered")
    async def discovered():
        """Boards that are flashed + on WiFi + streaming, but NOT added to AEGIS
        (e.g. a deleted node whose board still has the firmware). The UI offers
        a one-click 'Reconnect' for these — no re-plugging needed."""
        unk = getattr(state, "unknown_ruview_nodes", {}) or {}
        cfg = store.get()
        mapped = {s.ruview_node_id for s in cfg.sensors if s.firmware == "ruview"}
        now = time.time()
        out = []
        for rid, info in list(unk.items()):
            # Only currently-broadcasting + not-already-mapped boards.
            if rid in mapped:
                unk.pop(rid, None)
                continue
            if now - float(info.get("ts", 0)) > 15.0:
                continue
            out.append({
                "ruview_node_id": rid,
                "ip": info.get("ip", ""),
                "present": info.get("present", False),
                "breathing_bpm": info.get("breathing_bpm"),
                "rssi": info.get("rssi", 0),
            })
        return out

    @router.post("/adopt")
    async def adopt(body: dict):
        """Re-add a broadcasting board with one click — creates its node and it
        comes online immediately (its UDP already flows). No re-plug/re-flash."""
        rid = int((body or {}).get("ruview_node_id", 0))
        name = (body or {}).get("name", "") or f"WiFi node {rid}"
        cfg = store.get()
        if any(s.ruview_node_id == rid and s.firmware == "ruview" for s in cfg.sensors):
            return {"ok": True, "already": True}
        node_id = f"esp32_{rid:02x}{int(time.time()) % 256:02x}"
        spec = SensorSpec(
            node_id=node_id, source=f"ruview://{rid}", name=name,
            kind="csi", role="presence", firmware="ruview", ruview_node_id=rid,
        )
        cfg.sensors.append(spec)
        new = store.set(cfg)
        start_sensor(spec.source)
        unk = getattr(state, "unknown_ruview_nodes", {})
        unk.pop(rid, None)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        return {"ok": True, "node_id": node_id}

    @router.delete("/{node_id}")
    async def remove_sensor(node_id: str):
        cfg = store.get()
        spec = next((s for s in cfg.sensors if s.node_id == node_id), None)
        if spec is None:
            raise HTTPException(404, "sensor not found")
        stop_sensor(spec.source)
        cfg.sensors = [s for s in cfg.sensors if s.node_id != node_id]
        new = store.set(cfg)
        scene = getattr(state, "latest_sensor_scene", {})
        scene.pop(node_id, None)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        return {"ok": True}

    @router.post("/{node_id}/toggle")
    async def toggle_sensor(node_id: str):
        cfg = store.get()
        spec = next((s for s in cfg.sensors if s.node_id == node_id), None)
        if spec is None:
            raise HTTPException(404, "sensor not found")
        running = (
            spec.source in state.sensor_tasks
            and not state.sensor_tasks[spec.source].done()
        )
        if running:
            stop_sensor(spec.source)
            scene = getattr(state, "latest_sensor_scene", {})
            scene.pop(node_id, None)
            return {"ok": True, "online": False}
        ok = start_sensor(spec.source)
        return {"ok": ok, "online": ok}

    @router.get("/occupancy")
    async def occupancy():
        """Phase A — what AEGIS has learned about normal per-room activity, and
        whether each room is currently within its normal pattern. Powers the
        'is this normal?' answer for the UI and the connected agent."""
        bl = getattr(state, "occupancy_baseline", None)
        if bl is None:
            return {"learning": True, "zones": {}}
        snap = bl.snapshot()
        learning = not any(z.get("mature") for z in snap.values())
        return {"learning": learning, "zones": snap}

    @router.get("/people")
    async def people():
        """Authoritative per-room / whole-house people count + each person's
        vitals + activity (distinct-heartbeat clustering across boards). This is
        the 'how many people, where, doing what' answer for the UI and the agent."""
        rp = getattr(state, "room_people", None)
        if not isinstance(rp, dict) or not rp:
            return {"ts": time.time(), "total": 0, "approx": False,
                    "floors": {}, "rooms": []}
        return {
            "ts": rp.get("ts", time.time()),
            "total": rp.get("total", 0),
            "approx": rp.get("approx", False),
            "floors": rp.get("floors", {}),
            "rooms": rp.get("rooms", []),
        }

    @router.get("/learning")
    async def learning():
        """Unified 'House' status: how well AEGIS has learned the empty house
        (per-board noise baseline) + the board-to-board triangulation state. This
        is the learn-your-house / filter-the-noise model the user can watch."""
        from ..runtime import get_runtime

        hl = dict(getattr(state, "house_learning", {}) or {})
        if not hl:
            hl = {"state": "waiting", "learned_pct": 0, "adapting": False,
                  "message": "Waiting for the WiFi sensors.", "nodes": []}
        tr = getattr(state, "rti_tracker", None)
        rti_enabled = bool(getattr(get_runtime(), "wifi_rti_enabled", False))
        if tr is not None and rti_enabled:
            ts = tr.status()
            hl["triangulation"] = {
                "state": ts.get("state"),
                "nodes": ts.get("nodes_known", 0),
                "links": ts.get("links_live", 0),
                "calibration_pct": ts.get("calibration_pct", 0),
                "live": ts.get("state") == "live",
            }
        else:
            hl["triangulation"] = {"state": "off", "live": False}
        return hl

    @router.get("/rti")
    async def rti():
        """Board-to-board triangulation status — what the boards' link mesh is
        doing right now, in plain English for the UI."""
        from ..runtime import get_runtime

        tr = getattr(state, "rti_tracker", None)
        enabled = bool(getattr(get_runtime(), "wifi_rti_enabled", False))
        if tr is None:
            return {"enabled": enabled, "state": "off", "message": "Triangulation off."}
        st = tr.status()
        st["enabled"] = enabled
        st["packets"] = getattr(state, "ruview_packet_stats", {})
        if not enabled:
            st["state"] = "off"
            st["message"] = "Board-to-board triangulation is off (enable in Settings)."
        return st

    @router.post("/rti/autoposition")
    async def rti_autoposition():
        """Estimate board geometry from live link RSSI and persist it.

        The estimate is relative, then aligned to the user's current House
        placement so semantic labels/rooms remain stable while bad distances are
        corrected from the live radio mesh.
        """
        tr = getattr(state, "rti_tracker", None)
        if tr is None:
            raise HTTPException(404, "triangulation tracker not available")
        cfg = store.get()
        node_pos: dict[int, tuple[float, float]] = {}
        for s in cfg.sensors:
            if s.firmware == "ruview" and s.ruview_node_id:
                node_pos[int(s.ruview_node_id)] = (
                    float(s.world_position[0]),
                    float(s.world_position[2]),
                )
        if len(node_pos) < 3:
            raise HTTPException(422, "need at least 3 placed RuView boards")
        xs = [p[0] for p in node_pos.values()]
        zs = [p[1] for p in node_pos.values()]
        tr.set_layout(node_pos, (min(xs) - 3, max(xs) + 3, min(zs) - 3, max(zs) + 3))
        est = tr.estimate_geometry()
        if not est.get("ok"):
            raise HTTPException(422, est.get("reason", "could not estimate board geometry"))
        positions = est["positions"]
        for s in cfg.sensors:
            rid = int(s.ruview_node_id or 0)
            if rid in positions:
                x, z = positions[rid]
                s.world_position = [float(x), float(s.world_position[1]), float(z)]
        new = store.set(cfg)
        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        return {"ok": True, "geometry": est, "config": new.model_dump()}

    @router.get("/identity")
    async def identity():
        """Phase B — who AEGIS can recognise over WiFi. Shows each enrolled
        person's WiFi-signature maturity (built from camera-confirmed moments)
        and whether WiFi-alone naming is enabled."""
        from ..runtime import get_runtime

        gs = getattr(state, "gait_store", None)
        return {
            "wifi_gait_id_enabled": bool(getattr(get_runtime(), "wifi_gait_id_enabled", False)),
            "people": gs.snapshot() if gs is not None else {},
        }

    @router.post("/{node_id}/scenario")
    async def set_scenario(node_id: str, body: dict):
        """Set what a DEMO (mock) node simulates so you can test the whole
        pipeline deterministically: empty / sit / walk / two / transient / auto."""
        src = (getattr(state, "sensor_sources", {}) or {}).get(node_id)
        fn = getattr(src, "set_scenario", None)
        if fn is None:
            raise HTTPException(400, "not a demo/mock node")
        scenario = str((body or {}).get("scenario", "auto"))
        fn(scenario)
        return {"ok": True, "node_id": node_id, "scenario": scenario}

    @router.get("/calibration")
    async def calibration():
        """How far along the layer's automatic self-calibration is.

        There is no manual calibration step by design — the user asked never to
        be made to calibrate. This reports progress and, when something is
        blocking, names it in plain language.
        """
        from ..sensors.calibration import calibration_snapshot

        return calibration_snapshot(state)

    @router.post("/{node_id}/calibrate")
    async def calibrate_sensor(node_id: str):
        """Record the current window as the empty-room baseline. Walk out of
        the room, hit this, and presence detection re-zeroes to your space."""
        pipe = state.sensor_pipelines.get(node_id)
        if pipe is None:
            raise HTTPException(404, "sensor not running")
        pipe.request_calibration()
        return {"ok": True, "node_id": node_id}

    return router
