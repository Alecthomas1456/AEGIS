"""WebSocket broadcast hub with per-client drop-old queues."""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import WebSocket
from pydantic import BaseModel

log = logging.getLogger("aegis.ws")


class ChannelClient:
    def __init__(self, ws: WebSocket, maxsize: int = 16):
        self.ws = ws
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=maxsize)
        self.alive = True

    async def feeder(self) -> None:
        # v1 had no try/except here: one failed send killed the feeder task
        # silently, the client stayed registered, and every subsequent
        # broadcast filled and dropped into a queue nobody was draining.
        try:
            while True:
                msg = await self.queue.get()
                await self.ws.send_text(msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - any send failure ends this client
            log.info("websocket feeder ended: %s", e)
        finally:
            self.alive = False


class WebSocketHub:
    """Channels: 'stream', 'onboarding'. Each holds a set of clients."""

    def __init__(self):
        self._channels: dict[str, set[ChannelClient]] = {
            "stream": set(),
            "onboarding": set(),
        }
        self._lock = asyncio.Lock()

    async def connect(self, channel: str, ws: WebSocket) -> ChannelClient:
        await ws.accept()
        client = ChannelClient(ws)
        async with self._lock:
            self._channels.setdefault(channel, set()).add(client)
        log.info("WS connect: channel=%s (total=%d)", channel, len(self._channels[channel]))
        return client

    async def disconnect(self, channel: str, client: ChannelClient) -> None:
        async with self._lock:
            self._channels.get(channel, set()).discard(client)
        log.info("WS disconnect: channel=%s", channel)

    async def broadcast(self, channel: str, msg: BaseModel | dict | Any) -> None:
        if isinstance(msg, BaseModel):
            payload = msg.model_dump_json()
        elif isinstance(msg, (dict, list)):
            payload = json.dumps(msg, default=str)
        else:
            payload = str(msg)
        async with self._lock:
            clients = list(self._channels.get(channel, set()))
        dead: list[ChannelClient] = []
        for c in clients:
            if not c.alive:
                dead.append(c)
                continue
            try:
                c.queue.put_nowait(payload)
            except asyncio.QueueFull:
                # drop-old: discard the oldest, push the new. A slow client
                # loses frames rather than stalling every other client.
                try:
                    c.queue.get_nowait()
                    c.queue.put_nowait(payload)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    log.debug("dropping broadcast for a saturated client")
        if dead:
            async with self._lock:
                for c in dead:
                    self._channels.get(channel, set()).discard(c)
