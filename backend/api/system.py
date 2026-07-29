"""System-level surface: the live scene, notifications, capability reporting
and a self-test. Mostly consumed by the MCP server on the agent's behalf."""
from __future__ import annotations

import asyncio
import logging
import platform
import shutil
import time
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request

from ..config import get_settings
from ..runtime import get_runtime
from ..security.deps import require_principal

log = logging.getLogger("aegis.api.system")


def make_system_router(state) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["system"])

    @router.get("/scene")
    async def scene() -> dict:
        """Who AEGIS can see right now, across every camera and WiFi sensor.

        The first call an agent should make when woken.
        """
        sc = dict(getattr(state, "latest_scene", {}) or {})
        people = getattr(state, "room_people", None)
        return {
            "ts": time.time(),
            "mode": state.modes.mode if getattr(state, "modes", None) else "home",
            "persons": sc.get("persons", []),
            "by_camera": sc.get("by_camera", {}),
            "scene_age_s": round(time.time() - sc.get("ts", 0), 1) if sc.get("ts") else None,
            "wifi_rooms": people if isinstance(people, (dict, list)) else None,
            "cameras_running": len(getattr(state, "pipelines", []) or []),
        }

    @router.post("/notify")
    async def notify(
        request: Request,
        title: str = Body(...),
        body: str = Body(""),
        urgency: str = Body("normal"),
        image_path: str | None = Body(None),
    ) -> dict:
        """Reach the user: OS banner, configured alerter, and the event log.

        `urgency="critical"` punches through quiet hours. Everything else
        respects the user's notification settings — an agent should not be able
        to bypass them casually.
        """
        principal = require_principal(request)
        if urgency not in ("low", "normal", "critical"):
            raise HTTPException(status_code=400, detail="urgency must be low, normal or critical")

        text = f"{title} — {body}" if body else title
        photo = None
        if image_path:
            s = get_settings()
            candidate = Path(image_path)
            if not candidate.is_absolute():
                candidate = s.abs_path(str(candidate))
            # Contain it: an agent must not be able to exfiltrate arbitrary
            # files off this machine through the notification photo field.
            root = s.abs_path("data").resolve()
            try:
                resolved = candidate.resolve()
                if resolved.is_file() and resolved.is_relative_to(root):
                    photo = str(resolved)
                else:
                    log.warning("notify: refusing image outside data/: %s", image_path)
            except OSError:
                pass

        await state.repo.log_event(
            "alert" if urgency == "critical" else "info",
            "agent_notify", text,
            meta={"agent": principal.name, "urgency": urgency},
        )
        gate = getattr(state.alerter, "fire", None)
        if gate:
            await gate(text, photo, kind="agent_notify",
                       severity="high" if urgency == "critical" else "medium")
        else:
            await state.alerter.send(text, photo)
        return {"ok": True, "delivered": True, "urgency": urgency}

    @router.post("/report")
    async def report(request: Request, title: str = Body(...),
                     markdown: str = Body(...)) -> dict:
        """Persist a written report from the agent and surface it in the UI."""
        principal = require_principal(request)
        s = get_settings()
        reports = s.abs_path("data/reports")
        reports.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in title)[:60] or "report"
        path = reports / f"{stamp}-{safe}.md"

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None,
            lambda: path.write_text(f"# {title}\n\n_by {principal.name} at "
                                    f"{time.strftime('%Y-%m-%d %H:%M')}_\n\n{markdown}"),
        )
        await state.repo.log_event("info", "report", f"Report: {title}",
                                   meta={"path": str(path.relative_to(s.abs_path('.')))})
        return {"ok": True, "path": str(path)}

    @router.get("/reports")
    async def list_reports() -> dict:
        s = get_settings()
        reports = s.abs_path("data/reports")
        if not reports.is_dir():
            return {"reports": []}
        loop = asyncio.get_running_loop()
        files = await loop.run_in_executor(
            None, lambda: sorted(reports.glob("*.md"), key=lambda p: -p.stat().st_mtime)[:50]
        )
        return {
            "reports": [
                {"name": p.stem, "path": str(p), "modified": p.stat().st_mtime,
                 "size": p.stat().st_size}
                for p in files
            ]
        }

    @router.get("/capabilities")
    async def capabilities() -> dict:
        """What is genuinely working on this install, and what needs installing.

        Deliberately honest: a feature that reports `available: false` with an
        install hint is far more useful than one that silently returns nothing.
        """
        out: dict = {}
        try:
            from ..intel import capabilities as intel_caps
            out["intel"] = intel_caps()
        except (ImportError, AttributeError) as e:
            out["intel"] = {"error": f"intel layer unavailable: {e}"}

        backend_name = type(getattr(state, "backend", None)).__name__
        out["vision"] = {
            "backend": backend_name,
            "is_mock": "Mock" in backend_name,
            "face_recognition": _face_status(),
        }
        out["video_export"] = {
            "available": bool(shutil.which("ffmpeg")),
            "hint": None if shutil.which("ffmpeg") else "brew install ffmpeg",
        }
        recon = getattr(state, "recon", None)
        if recon is not None:
            ok, msg = recon.available()
            out["reconstruction"] = {"available": ok, "detail": msg}
        else:
            out["reconstruction"] = {
                "available": False,
                "hint": "install COLMAP and Brush (./setup.sh --recon) to build 3D scans",
            }
        rt = get_runtime()
        out["sensing"] = {
            "enabled": rt.sensors_enabled,
            "test_mode": rt.sensor_test_mode,
            "is_mock": rt.sensor_test_mode,
            "node_count": len(getattr(state, "sensor_pipelines", {}) or {}),
        }
        out["audio"] = {"enabled": rt.audio_enabled, "model": rt.audio_model}
        out["platform"] = {"system": platform.system(), "release": platform.release()}
        return out

    @router.get("/self-test")
    async def self_test() -> dict:
        """Check every subsystem and report exactly what is wrong.

        Returns `ok: false` when something is broken, with a per-check reason,
        so an agent can tell the user what to fix rather than guessing.
        """
        checks: list[dict] = []

        def add(name: str, ok: bool, detail: str, hint: str = "") -> None:
            entry = {"name": name, "ok": ok, "detail": detail}
            if hint and not ok:
                entry["hint"] = hint
            checks.append(entry)

        try:
            n = len(await state.repo.all_persons())
            add("database", True, f"{n} person records")
        except Exception as e:  # noqa: BLE001 - a self-test reports failures, not raises
            add("database", False, f"query failed: {e}",
                "the SQLite file may be locked or corrupt (data/aegis.db)")

        running = len(getattr(state, "cam_tasks", {}) or {})
        add("cameras", running > 0, f"{running} camera pipeline(s) running",
            "add a camera in Settings → Cameras, or check the device is not in use")

        snap_count = len(state.snapshots.camera_ids()) if hasattr(state.snapshots, "camera_ids") else 0
        add("camera_frames", snap_count > 0, f"{snap_count} camera(s) have produced a frame",
            "a camera is configured but no frames have arrived — check permissions")

        add("face_recognition", _face_status()["available"],
            _face_status()["detail"],
            "install insightface, or place photos in data/known_persons")

        add("authentication", state.auth.configured,
            "passcode set" if state.auth.configured else "no passcode set",
            "finish onboarding to secure this install before exposing it on the LAN")

        waiters = state.incidents.waiter_count
        add("agent", waiters > 0, f"{waiters} agent(s) waiting for incidents",
            "no agent is parked on wait_for_incident — it will not be woken by alerts")

        rt = get_runtime()
        if rt.sensors_enabled:
            nodes = len(getattr(state, "sensor_pipelines", {}) or {})
            add("wifi_sensing", True,
                f"{nodes} node(s)" + (" (simulated)" if rt.sensor_test_mode else ""))

        add("video_export", bool(shutil.which("ffmpeg")), "ffmpeg present",
            "brew install ffmpeg")

        failed = [c["name"] for c in checks if not c["ok"]]
        return {
            "ok": not failed,
            "failed": failed,
            "checks": checks,
            "mode": state.modes.mode,
        }

    return router


def _face_status() -> dict:
    try:
        from ..vision.face_lite import get_face_matcher

        fm = get_face_matcher()
        if fm is None:
            return {"available": False,
                    "detail": "no face matcher loaded — everyone stays unidentified"}
        return {"available": True, "detail": f"{getattr(fm, 'name', 'matcher')} ready"}
    except ImportError as e:
        return {"available": False, "detail": f"face module unavailable: {e}"}
