"""Telegram bot alerter. Uses python-telegram-bot Bot client only (no polling)."""
from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("aegis.alert.tg")


class TelegramAlerter:
    name = "telegram"

    def __init__(self, token: str, chat_id: str):
        from telegram import Bot

        self._bot = Bot(token=token)
        self._chat_id = chat_id

    async def send(self, text: str, photo_path: str | None = None) -> None:
        try:
            if photo_path and Path(photo_path).exists():
                with open(photo_path, "rb") as f:
                    await self._bot.send_photo(chat_id=self._chat_id, photo=f, caption=text)
            else:
                await self._bot.send_message(chat_id=self._chat_id, text=text)
        except Exception as e:  # noqa: BLE001
            log.warning("telegram send failed: %s", e)
