"""Runtime settings + data management for the Settings tab."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException

from ..config import get_settings
from ..persons.repository import PersonRepository
from ..runtime import get_runtime, save_runtime
from ..world import WorldConfig, WorldStore

log = logging.getLogger("aegis.api.settings")



def make_settings_router(repo: PersonRepository, world_store: WorldStore) -> APIRouter:
    # Built inside the factory, not at module scope: a shared module-level
    # router gets every route registered onto it twice if this factory runs
    # more than once (uvicorn --reload, or two tests importing the module).
    router = APIRouter(prefix="/api/settings", tags=["settings"])

    @router.get("")
    async def get_config():
        s = get_settings()
        rt = get_runtime()
        return {
            "runtime": rt.to_dict(),
            "system": {
                "mode": s.aegis_mode,
                "vision_backend": s.vision_backend,
            },
        }

    @router.post("")
    async def update_config(patch: dict):
        rt = get_runtime()
        rt.update(patch)
        save_runtime()
        # Hot-rebuild the alerter when notification creds change so the
        # new Telegram token starts sending immediately (no restart).
        if "telegram_bot_token" in patch or "telegram_chat_id" in patch:
            try:
                from .. import main as _m
                from ..alerts.base import build_alerter

                new_alerter = build_alerter()
                _m.state.alerter = new_alerter
                for p in getattr(_m.state, "pipelines", []) or []:
                    p.alerter = new_alerter
                log.info("alerter rebuilt (%s)", getattr(new_alerter, "name", "?"))
            except Exception as e:  # noqa: BLE001
                log.warning("alerter rebuild skipped: %s", e)
        # Toggle the simulated WiFi demo nodes on/off live.
        if "sensor_test_mode" in patch:
            try:
                from .. import main as _m
                from ..schemas import WorldConfigMsg

                _m.apply_sensor_test_mode(bool(rt.sensor_test_mode))
                cfg = world_store.get()
                await _m.state.hub.broadcast("stream", WorldConfigMsg(config=cfg.model_dump()))
                log.info("sensor test mode → %s", rt.sensor_test_mode)
            except Exception as e:  # noqa: BLE001
                log.warning("sensor test-mode toggle skipped: %s", e)
        # Re-point the outbound incident webhook without a restart.
        if "incident_webhook_url" in patch:
            try:
                from .. import main as _m

                bus = getattr(_m.state, "incidents", None)
                if bus is not None:
                    bus.set_webhook(rt.incident_webhook_url)
                    log.info("incident webhook → %s",
                             rt.incident_webhook_url or "(disabled)")
            except (AttributeError, ImportError) as e:
                log.warning("could not update the incident webhook: %s", e)
        return {"ok": True, "runtime": rt.to_dict()}

    @router.post("/test-telegram")
    async def test_telegram():
        """Fire a test alert with the currently-saved Telegram creds."""
        from ..alerts.base import build_alerter

        alerter = build_alerter()
        if getattr(alerter, "name", "") != "telegram":
            raise HTTPException(
                400, "Telegram not configured — paste bot token + chat id first."
            )
        try:
            await alerter.send(
                "AEGIS test alert — Telegram is wired correctly.", None
            )
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Telegram send failed: {e}")
        return {"ok": True}

    @router.post("/rebuild")
    async def rebuild_recognition():
        """Self-healing: re-derive every identity from its saved photos."""
        from ..vision.face_lite import get_face_matcher

        fm = get_face_matcher()
        if fm is None:
            raise HTTPException(503, "no face matcher installed")
        s = get_settings()
        result = await repo.rebuild_from_photos(fm, s.abs_path(s.captures_dir))
        log.info("recognition rebuilt: %s", result)
        return {"ok": True, **result}

    @router.post("/merge-unknowns")
    async def merge_unknowns():
        """Auto-merge every unknown profile that matches a known profile."""
        result = await repo.merge_unknowns_into_knowns()
        log.info("merge_unknowns: %s", result)
        return {"ok": True, **result}

    @router.post("/reset/{what}")
    async def reset(what: str):
        if what == "events":
            await repo.clear_events()
        elif what == "heatmap":
            await repo.clear_heatmap()
        elif what == "people":
            await repo.clear_people()
        elif what == "clips":
            await repo.clear_clips()
        elif what == "gallery":
            await repo.clear_gallery()
        elif what == "world":
            # Clear the ACTIVE Space's floors/zones (keep its cameras + splat)
            # rather than re-injecting a demo house.
            try:
                from .. import main as _m
                from ..schemas import WorldConfigMsg

                sm = getattr(_m.state, "spaces", None)
                active = sm.active_id() if sm else None
                if sm and active:
                    sm.reset(active, clear_splat=False)
                else:
                    world_store.set(WorldConfig())
                await _m.state.hub.broadcast(
                    "stream", WorldConfigMsg(config=world_store.get().model_dump())
                )
            except Exception as e:  # noqa: BLE001
                log.warning("world reset fallback: %s", e)
                world_store.set(WorldConfig())
        else:
            raise HTTPException(400, f"unknown reset target: {what}")
        log.info("reset %s", what)
        return {"ok": True, "reset": what}

    return router
