"""Alerter interface + factory. Telegram if creds present, else null."""
from __future__ import annotations

import logging
from typing import Protocol

from ..config import get_settings

log = logging.getLogger("aegis.alert")


class Alerter(Protocol):
    name: str

    async def send(self, text: str, photo_path: str | None = None) -> None: ...


def build_alerter() -> Alerter:
    """Prefer runtime config (user can paste creds in Settings); fall back
    to boot-time env config (legacy). Null if neither has creds."""
    token = ""
    chat = ""
    try:
        from ..runtime import get_runtime
        rt = get_runtime()
        token = (rt.telegram_bot_token or "").strip()
        chat = (rt.telegram_chat_id or "").strip()
    except Exception:  # noqa: BLE001
        pass
    if not (token and chat):
        s = get_settings()
        token = token or s.telegram_bot_token
        chat = chat or s.telegram_chat_id
    inner: Alerter
    if token and chat:
        try:
            from .telegram import TelegramAlerter

            log.info("Alerter: Telegram")
            inner = TelegramAlerter(token, chat)
        except Exception as e:  # noqa: BLE001
            log.warning("Telegram init failed (%s) — falling back to null", e)
            from .null_alerts import NullAlerter
            inner = NullAlerter()
    else:
        from .null_alerts import NullAlerter
        log.info("Alerter: Null (no Telegram creds)")
        inner = NullAlerter()
    # Wrap in the rules gate (quiet hours, per-event toggles, macOS fan-out).
    from .gate import wrap_alerter
    return wrap_alerter(inner)
