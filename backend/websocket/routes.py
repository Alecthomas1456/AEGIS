"""WebSocket route handlers.

Two browser-facing sockets (`/ws/stream`, `/ws/onboarding`) and one device
socket (`/ws/sensor-ingest`). The v1 `/ws/brain` and `/ws/chat` endpoints are
gone along with the local LLM — an agent now talks to AEGIS over MCP.

Every browser socket authenticates on handshake. An unauthenticated socket is
closed with 4401 so the client can distinguish "signed out" from "network
dropped" and prompt for the passcode instead of reconnect-looping.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

import numpy as np
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..security.deps import principal_from_websocket
from .hub import WebSocketHub

log = logging.getLogger("aegis.ws.routes")


def make_routes(hub: WebSocketHub, state=None) -> APIRouter:
    """Bind a hub instance into a fresh router.

    The router is created here, not at module scope: a module-level singleton
    gets routes registered onto it twice under --reload or in tests.

    ``state`` (the app state) is optional so unit tests can build a bare router;
    when present it enables auth and the live ESP32 CSI ingest endpoint.
    """
    router = APIRouter()

    async def _authorised(websocket: WebSocket) -> bool:
        store = getattr(state, "auth", None) if state else None
        if store is None:
            return True  # test harness with no auth configured
        principal = await principal_from_websocket(store, websocket)
        if principal is None:
            await websocket.close(code=4401)
            log.info("websocket rejected: not authenticated (%s)", websocket.url.path)
            return False
        return True

    @router.websocket("/ws/stream")
    async def ws_stream(websocket: WebSocket):
        if not await _authorised(websocket):
            return
        client = await hub.connect("stream", websocket)
        feeder = asyncio.create_task(client.feeder())
        try:
            while True:
                await websocket.receive_text()  # discard inbound
        except WebSocketDisconnect:
            pass
        finally:
            feeder.cancel()
            await hub.disconnect("stream", client)

    @router.websocket("/ws/onboarding")
    async def ws_onboarding(websocket: WebSocket):
        """Browser listens here for live flash/provision progress."""
        if not await _authorised(websocket):
            return
        client = await hub.connect("onboarding", websocket)
        feeder = asyncio.create_task(client.feeder())
        try:
            while True:
                await websocket.receive_text()  # discard inbound
        except WebSocketDisconnect:
            pass
        finally:
            feeder.cancel()
            await hub.disconnect("onboarding", client)

    @router.websocket("/ws/sensor-ingest")
    async def ws_sensor_ingest(websocket: WebSocket):
        """Inbound CSI stream from a real ESP32-S3 node.

        The device connects with ?node=<id>&token=<t>, then streams JSON CSI
        records + heartbeats. We validate the token, find the node's
        NetworkSensorSource, and push readings into it — the existing per-sensor
        pipeline + DSP + fusion then treat real data identically to mock data.
        """
        node_id = websocket.query_params.get("node", "")
        token = websocket.query_params.get("token", "")
        tokens = getattr(state, "sensor_tokens", None) if state else None
        sources = getattr(state, "sensor_sources", {}) if state else {}
        if not node_id or tokens is None or not tokens.valid(node_id, token):
            await websocket.close(code=4401)  # unauthorized
            log.warning("sensor-ingest rejected node=%s (bad token)", node_id or "?")
            return
        src = sources.get(node_id)
        if src is None or not hasattr(src, "push"):
            await websocket.close(code=4404)  # node not provisioned/running
            log.warning("sensor-ingest node=%s has no live source", node_id)
            return
        await websocket.accept()
        log.info("sensor-ingest connected: node=%s", node_id)
        from ..sensors.source import SensorReading

        # Mark this node's ingest link LIVE. "online" in the UI is driven by
        # this (the board is connected) — independent of whether CSI data is
        # flowing this instant — so a connected board (green LED) always reads
        # online even if the signal momentarily gaps. We tag the entry with this
        # connection's identity so a STALE handler (board yanked power → its old
        # socket lingers half-open) can't clobber a fresh reconnection's entry.
        live = getattr(state, "sensor_ingest_live", None)
        conn_id = id(websocket)
        if live is not None:
            live[node_id] = {"conn": conn_id, "ts": time.time()}

        # Server-driven downlink: CSI is only captured on packets the board
        # RECEIVES. Relying on the board pinging the router is unreliable (home
        # routers rate-limit ICMP, so CSI dries up after a few seconds). Instead
        # we push a tiny frame down this same socket at ~20 Hz — every one is a
        # received WiFi packet at the board, so CSI keeps flowing, it keeps the
        # TCP connection from idling out, AND it refreshes the live heartbeat so
        # "online" tracks WS-open even when CSI is momentarily quiet.
        async def _downlink():
            try:
                while True:
                    await websocket.send_text('{"t":1}')
                    if live is not None:
                        ent = live.get(node_id)
                        if ent and ent.get("conn") == conn_id:
                            ent["ts"] = time.time()
                    await asyncio.sleep(0.05)
            except Exception:  # noqa: BLE001
                pass

        downlink_task = asyncio.create_task(_downlink())
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                kind = rec.get("type", "csi")
                if kind == "csi":
                    amp = rec.get("amp") or rec.get("csi_amp") or []
                    if not amp:
                        continue
                    # Device may send ts in ms; normalise to seconds.
                    ts = rec.get("ts")
                    ts = (
                        float(ts) / 1000.0 if (ts and float(ts) > 1e11)
                        else (float(ts) if ts else time.time())
                    )
                    vitals = None
                    if rec.get("heart_bpm") is not None or rec.get("breathing_bpm") is not None:
                        vitals = {
                            "heart_bpm": rec.get("heart_bpm"),
                            "breathing_bpm": rec.get("breathing_bpm"),
                        }
                    src.push(
                        SensorReading(
                            node_id=node_id,
                            seq=int(rec.get("seq", 0)),
                            ts=ts,
                            rssi=int(rec.get("rssi", 0)),
                            csi_amp=np.asarray(amp, dtype=np.float32),
                            vitals=vitals,
                        )
                    )
                elif kind == "status":
                    # Heartbeat: record board health (firmware, uptime, signal,
                    # free memory) so the UI can show it and we can diagnose.
                    health = getattr(state, "sensor_health", None)
                    if health is not None:
                        health[node_id] = {
                            "fw": rec.get("fw", ""),
                            "uptime": rec.get("uptime", 0),
                            "heap": rec.get("heap", 0),
                            "rssi": rec.get("rssi", 0),
                            "ts": time.time(),
                        }
        except WebSocketDisconnect:
            log.info("sensor-ingest disconnected: node=%s", node_id)
        except Exception as e:  # noqa: BLE001
            log.warning("sensor-ingest error node=%s: %s", node_id, e)
        finally:
            downlink_task.cancel()
            # Only clear the live entry if it's still OURS — a newer reconnection
            # may have replaced it while this stale handler was unwinding.
            if live is not None:
                ent = live.get(node_id)
                if ent and ent.get("conn") == conn_id:
                    live.pop(node_id, None)

    return router
