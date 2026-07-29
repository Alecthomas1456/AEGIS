"""Stdout-only alerter used when Telegram creds are absent."""
from __future__ import annotations

import logging

log = logging.getLogger("aegis.alert.null")


class NullAlerter:
    name = "disabled"

    async def send(self, text: str, photo_path: str | None = None) -> None:
        if photo_path:
            log.info("[ALERT disabled] %s (photo=%s)", text, photo_path)
        else:
            log.info("[ALERT disabled] %s", text)
