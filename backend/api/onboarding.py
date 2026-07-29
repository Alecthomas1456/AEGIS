"""Hardware onboarding API: detect boards, flash + provision over USB.

Flow the wizard drives:
  GET  /api/onboarding/status   -> toolchain readiness (arduino-cli/core/lib)
  GET  /api/onboarding/ports    -> serial ports, ESP32 ones flagged
  GET  /api/onboarding/host     -> this machine's LAN IP + port (prefill)
  POST /api/onboarding/flash    -> mint node+token, create the SensorSpec, start
                                   its pipeline, then compile+upload in the
                                   background, streaming /ws/onboarding progress.

WiFi password is used only to bake secrets.h for the build and is wiped with the
temp build dir; it is never stored in AEGIS config or logs.
"""
from __future__ import annotations

import asyncio
import logging
import secrets as _secrets
import socket
from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..onboarding import Flasher, detect_ports, toolchain_status
from ..onboarding.flasher import CURRENT_FW
from ..schemas import OnboardingProgressMsg, WorldConfigMsg
from ..world import SensorSpec, WorldStore

log = logging.getLogger("aegis.api.onboarding")



class FlashRequest(BaseModel):
    port: str
    ssid: str
    password: str = ""
    host: str = ""          # AEGIS backend LAN IP the board will stream to
    port_num: int = 8000    # AEGIS backend port
    name: str = "WiFi node"
    room: str = ""
    zone: str = ""
    floor: int = 0
    download_mode: bool = False  # board manually put in download mode (no reset)
    node_id: str = ""            # set to re-flash an EXISTING node (no duplicate)
    # DEFAULT = "ruview": RuView's prebuilt firmware does the CSI DSP ON-DEVICE
    # (presence/motion/breathing/heart/fall/multi-person) and streams finished
    # vitals over UDP — proven on this exact hardware. The "aegis" .ino streams
    # raw CSI for our own DSP (controls the board LED, but its on-device CSI
    # extraction is unreliable on real boards). RuView is the one that works.
    firmware: str = "ruview"     # "ruview" (prebuilt, proven) | "aegis" (our .ino)


def _lan_ip() -> str:
    """Best-effort LAN IP of this machine (no traffic actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:  # noqa: BLE001
        return "127.0.0.1"
    finally:
        s.close()


def _next_ruview_id(cfg) -> int:
    """Smallest unused RuView node id (1..254) across existing sensors."""
    used = {s.ruview_node_id for s in cfg.sensors if s.ruview_node_id}
    for i in range(1, 255):
        if i not in used:
            return i
    return 1


def _current_ssid() -> str:
    """The WiFi network this Mac is on right now (no password needed).

    The board will be on the same network, so we auto-fill this — the user
    never types (or typos) their network name."""
    import re
    import subprocess
    try:
        # Find the Wi-Fi hardware device (en0/en1 varies by Mac).
        hw = subprocess.run(
            ["networksetup", "-listallhardwareports"],
            capture_output=True, text=True, timeout=5,
        ).stdout
        dev = "en0"
        lines = hw.splitlines()
        for i, ln in enumerate(lines):
            if "Wi-Fi" in ln or "AirPort" in ln:
                for j in range(i, min(i + 3, len(lines))):
                    if lines[j].startswith("Device:"):
                        dev = lines[j].split(":", 1)[1].strip()
                        break
                break
        # macOS 14/15 restricted `networksetup -getairportnetwork`; the reliable
        # source now is `ipconfig getsummary <dev>` which lists "SSID : <name>".
        out = subprocess.run(
            ["ipconfig", "getsummary", dev],
            capture_output=True, text=True, timeout=5,
        ).stdout
        for ln in out.splitlines():
            m = re.match(r"\s*SSID\s*:\s*(.+?)\s*$", ln)
            if m:  # avoid the BSSID line (that key is "BSSID")
                ssid = m.group(1).strip()
                # macOS 14/15 returns the literal "<redacted>" unless the app
                # has Location permission — treat that as "unknown" so we never
                # autofill garbage; we fall back to the remembered SSID instead.
                if ssid and ssid.lower() not in ("<redacted>", "redacted"):
                    return ssid
                return ""
        # Fallback to the legacy command if ipconfig didn't carry it.
        legacy = subprocess.run(
            ["networksetup", "-getairportnetwork", dev],
            capture_output=True, text=True, timeout=5,
        ).stdout
        if ":" in legacy and "not associated" not in legacy.lower():
            return legacy.split(":", 1)[1].strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _keychain_wifi_password(ssid: str) -> str:
    """Read the saved WiFi password from the macOS Keychain. This triggers a
    macOS auth prompt (Touch ID / password) the user must approve — we never
    store it; it's used only to flash the board, then discarded."""
    import subprocess
    if not ssid:
        return ""
    try:
        r = subprocess.run(
            ["security", "find-generic-password", "-wa", ssid],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def make_onboarding_router(
    state,
    store: WorldStore,
    hub,
    start_sensor: Callable[[str], bool],
) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])

    @router.get("/status")
    async def status():
        # toolchain_status() shells out to arduino-cli twice with a 20s timeout
        # each. On the event loop that is up to 40 seconds of total freeze —
        # every camera stalls, every websocket backs up. Always offload it.
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, toolchain_status)

    @router.get("/ports")
    async def ports():
        loop = asyncio.get_running_loop()
        found = await loop.run_in_executor(None, detect_ports)
        return [p.__dict__ for p in found]

    @router.get("/host")
    async def host():
        import os
        loop = asyncio.get_running_loop()
        ssid = await loop.run_in_executor(None, _current_ssid)
        lan_ip = await loop.run_in_executor(None, _lan_ip)
        mem = getattr(state, "wifi_memory", None)
        # Prefer the live SSID; if macOS redacted it (returns ""), fall back to
        # the network the user provisioned previous boards onto.
        if not ssid and mem is not None:
            ssid = mem.ssid
        return {
            "host": lan_ip,
            "port": int(os.environ.get("AEGIS_PORT", "8000")),
            "ssid": ssid,
            # The WiFi password is NEVER returned. v1 served it in plaintext
            # from this unauthenticated endpoint. The wizard asks the keychain
            # for it directly instead, on the user's explicit action.
            "has_saved_wifi": bool(mem and mem.ssid),
        }

    # Sync def → FastAPI runs it in a threadpool, so the blocking macOS Keychain
    # auth prompt never stalls the event loop.
    @router.post("/wifi-password")
    def wifi_password(body: dict):
        ssid = (body or {}).get("ssid", "")
        pw = _keychain_wifi_password(ssid)
        return {"ok": bool(pw), "password": pw}

    @router.post("/flash")
    async def flash(req: FlashRequest):
        use_ruview = (req.firmware or "ruview") == "ruview"
        if use_ruview:
            from ..onboarding.flasher import ruview_available
            if not ruview_available():
                raise HTTPException(
                    400, "RuView firmware not found in RuView/firmware/esp32-csi-node/release_bins/"
                )
        else:
            tc = await asyncio.get_running_loop().run_in_executor(None, toolchain_status)
            if not tc["ready"]:
                missing = [k for k in ("arduino_cli", "esp32_core", "lib_websockets", "pyserial") if not tc[k]]
                raise HTTPException(
                    400,
                    f"Toolchain not ready ({', '.join(missing)}). Run ./setup_firmware.sh once.",
                )
        if not req.port or not req.ssid:
            raise HTTPException(400, "port and ssid are required")

        cfg = store.get()
        existing = {s.node_id for s in cfg.sensors}
        health = getattr(state, "sensor_health", {}) or {}

        # Decide the target node, in priority order, to PREVENT the duplicate
        # pileup the user hit: (1) an explicit re-flash; (2) dedupe — reuse an
        # existing node with the same name that has NEVER streamed (a leftover
        # from a previous attempt at this same board); (3) otherwise a new node.
        reuse = None
        if req.node_id and req.node_id in existing:
            reuse = next(s for s in cfg.sensors if s.node_id == req.node_id)
        elif req.name:
            for s in cfg.sensors:
                if s.name == req.name and s.node_id not in health:
                    reuse = s
                    break

        if reuse is not None:
            node_id = reuse.node_id
            ruview_node_id = reuse.ruview_node_id or _next_ruview_id(cfg)
            reuse.ruview_node_id = ruview_node_id
            reuse.firmware = "ruview" if use_ruview else "aegis"
            if req.zone:
                reuse.zone = req.zone
            if req.room:
                reuse.room = req.room
            if use_ruview:
                try:
                    from .. import main as _m
                    _m.stop_sensor_pipeline(reuse.source)
                except Exception:  # noqa: BLE001
                    pass
                reuse.source = f"ruview://{ruview_node_id}"
            source = reuse.source
            token = "" if use_ruview else state.sensor_tokens.issue(node_id)
            created_new = False
            new = store.set(cfg)
        else:
            node_id = f"esp32_{_secrets.token_hex(2)}"
            while node_id in existing:
                node_id = f"esp32_{_secrets.token_hex(2)}"
            ruview_node_id = _next_ruview_id(cfg)
            if use_ruview:
                source = f"ruview://{ruview_node_id}"
                token = ""
            else:
                source = f"csiws://{node_id}"
                token = state.sensor_tokens.issue(node_id)
            spec = SensorSpec(
                node_id=node_id, source=source, name=req.name or node_id,
                kind="csi", zone=req.zone, room=req.room, floor=req.floor,
                role="presence",
                firmware="ruview" if use_ruview else "aegis",
                ruview_node_id=ruview_node_id,
            )
            cfg.sensors.append(spec)
            created_new = True
            new = store.set(cfg)

        await hub.broadcast("stream", WorldConfigMsg(config=new.model_dump()))
        start_sensor(source)  # RuView nodes are UDP-fed (no-op pipeline)

        host = req.host or _lan_ip()
        # Per-node OTA pre-shared key — baked in now so future firmware updates
        # can be pushed over WiFi (POST /ota), no USB re-plug needed.
        ota_psk = ""
        if use_ruview and getattr(state, "ota_psks", None) is not None:
            ota_psk = state.ota_psks.issue(node_id)
        creds = {
            "ssid": req.ssid,
            "password": req.password,
            "host": host,
            "port": req.port_num,
            "node_id": node_id,
            "token": token,
            "fw_version": CURRENT_FW,
            "ruview_node_id": ruview_node_id,
            "ruview_port": 5005,
            "ota_psk": ota_psk,
        }

        # Remember this WiFi so the next board prefills it — enter it once.
        mem = getattr(state, "wifi_memory", None)
        if mem is not None and req.ssid:
            mem.remember(req.ssid, req.password)

        loop = asyncio.get_running_loop()

        def progress(stage: str, pct: int, msg: str) -> None:
            # Called from the executor thread → marshal onto the loop.
            asyncio.run_coroutine_threadsafe(
                hub.broadcast(
                    "onboarding",
                    OnboardingProgressMsg(stage=stage, pct=pct, msg=msg, node_id=node_id,
                                          done=(stage == "done")),
                ),
                loop,
            )

        async def do_flash():
            flasher = Flasher()
            try:
                fn = flasher.flash_ruview if use_ruview else flasher.flash
                await loop.run_in_executor(
                    None, fn, req.port, creds, progress, req.download_mode
                )
                log.info("flash complete for %s (firmware=%s)", node_id,
                         "ruview" if use_ruview else "aegis")
            except Exception as e:  # noqa: BLE001
                log.warning("flash failed for %s: %s", node_id, e)
                # Roll back ONLY a brand-new node so a failed retry never leaves
                # an orphan (the pileup bug). A reused/re-flashed node is kept.
                try:
                    from .. import main as _m

                    state.sensor_tokens.revoke(node_id)
                    if getattr(state, "ota_psks", None):
                        state.ota_psks.revoke(node_id)
                    if created_new:
                        _m.stop_sensor_pipeline(source)
                        cur = store.get()
                        cur.sensors = [s for s in cur.sensors if s.node_id != node_id]
                        store.set(cur)
                        await hub.broadcast("stream", WorldConfigMsg(config=cur.model_dump()))
                except Exception as ce:  # noqa: BLE001
                    log.debug("flash rollback skipped: %s", ce)
                await hub.broadcast(
                    "onboarding",
                    OnboardingProgressMsg(stage="error", pct=0, msg=str(e),
                                          node_id=node_id, done=True, error=str(e)),
                )

        asyncio.create_task(do_flash())
        return {"ok": True, "node_id": node_id}

    @router.post("/ota")
    async def ota(body: dict):
        """Update a node's firmware OVER WIFI — no USB. Pushes the current
        RuView firmware to the board's built-in OTA server (POST /ota :8032,
        Bearer <psk>). Requires the board to be online (so we know its IP) and
        to have been flashed once via USB with an OTA key."""
        node_id = (body or {}).get("node_id", "")
        cfg = store.get()
        spec = next((s for s in cfg.sensors if s.node_id == node_id), None)
        if spec is None:
            raise HTTPException(404, "node not found")
        ip = (getattr(state, "sensor_health", {}) or {}).get(node_id, {}).get("ip", "")
        if not ip:
            raise HTTPException(
                400,
                "Board IP unknown — the node must be online (streaming) to update over WiFi.",
            )
        psk = state.ota_psks.get(node_id) if getattr(state, "ota_psks", None) else ""
        if not psk:
            raise HTTPException(
                400,
                "This node has no OTA key yet — flash it once via USB with the "
                "current firmware (the Update button), which enables WiFi updates.",
            )
        from ..onboarding.flasher import current_ruview_app_bin

        binpath = current_ruview_app_bin()
        if not binpath.exists():
            raise HTTPException(500, "firmware binary missing")
        data = binpath.read_bytes()

        loop = asyncio.get_running_loop()

        def progress(stage: str, pct: int, msg: str) -> None:
            asyncio.run_coroutine_threadsafe(
                hub.broadcast(
                    "onboarding",
                    OnboardingProgressMsg(stage=stage, pct=pct, msg=msg,
                                          node_id=node_id, done=(stage == "done")),
                ),
                loop,
            )

        async def do_ota():
            import httpx

            url = f"http://{ip}:8032/ota"
            try:
                progress("upload", 8, f"Pushing firmware to {spec.name or node_id} ({ip}) over WiFi…")
                async with httpx.AsyncClient(timeout=180) as c:
                    r = await c.post(
                        url, content=data,
                        headers={
                            "Authorization": f"Bearer {psk}",
                            "Content-Type": "application/octet-stream",
                        },
                    )
                if r.status_code in (200, 204):
                    progress("done", 100, "Updated over WiFi — the board is rebooting with the new firmware.")
                elif r.status_code in (401, 403):
                    progress("error", 0, "Board rejected the update key. Re-flash it once via USB to set a fresh OTA key.")
                else:
                    progress("error", 0, f"Board rejected the update (HTTP {r.status_code}). {r.text[:120]}")
            except Exception as e:  # noqa: BLE001
                detail = str(e) or type(e).__name__
                progress(
                    "error", 0,
                    f"Couldn't reach the board's update server at {ip}:8032 ({detail}). "
                    "Its OTA server may not be enabled — re-flash once via USB to turn it on.",
                )

        asyncio.create_task(do_ota())
        return {"ok": True, "node_id": node_id, "ip": ip, "binary": str(binpath)}

    return router
