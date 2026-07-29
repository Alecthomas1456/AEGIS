"""Rules layer between callers and the real Alerter.

Consults runtime config (quiet hours, per-event toggles, severity) before
forwarding to the underlying Alerter, and fans out to a macOS native
banner when the user has that on. High-severity AI verdicts ALWAYS punch
through quiet hours."""
from __future__ import annotations

import logging
import time
from datetime import datetime

from ..runtime import get_runtime
from .base import Alerter

log = logging.getLogger("aegis.alert.gate")


def _in_quiet_hours(start: int, end: int, now_hour: int) -> bool:
    if start == end:
        return False
    # Wraps midnight: e.g. start=23, end=7 → quiet if hour >=23 OR <7
    if start < end:
        return start <= now_hour < end
    return now_hour >= start or now_hour < end


def _kind_allowed(rt, kind: str) -> bool:
    table = {
        "perimeter": rt.notify_perimeter,
        "loitering": rt.notify_loitering,
        "alert": rt.notify_watchlist,         # legacy 'alert' kind = watchlist
        "watchlist": rt.notify_watchlist,
        "insight": rt.notify_insight,
        "occupancy_anomaly": rt.notify_occupancy_anomaly,
        "fall": rt.notify_fall,
        "agent_notify": rt.notify_agent_notify,
    }
    if kind in table:
        return bool(table[kind])
    # Any other incident kind (unknown_person, masked_person, weapon, ...) is
    # governed by the single incident switch rather than needing its own flag.
    return bool(getattr(rt, "notify_incident", True))


class NotificationGate:
    """Wraps an inner Alerter. The fire() method is the canonical
    entrypoint that respects rules; send() is kept for legacy callers
    that don't know the event kind."""

    name = "gate"

    def __init__(self, inner: Alerter):
        self.inner = inner

    async def send(self, text: str, photo_path: str | None = None) -> None:
        # Legacy path — no kind/severity context, just forward.
        await self.inner.send(text, photo_path)
        await _maybe_macos(text)

    async def fire(
        self,
        text: str,
        photo_path: str | None = None,
        *,
        kind: str = "alert",
        severity: str = "medium",
    ) -> None:
        """Send respecting quiet hours + per-event toggles. severity='high'
        bypasses quiet hours."""
        rt = get_runtime()
        if not rt.alerts_enabled:
            return
        if not _kind_allowed(rt, kind):
            log.debug("gate: kind=%s muted", kind)
            return
        hour = datetime.now().hour
        quiet = _in_quiet_hours(rt.quiet_hours_start, rt.quiet_hours_end, hour)
        if quiet and severity != "high":
            log.info("gate: quiet hours (%02dh) — suppressed [%s]", hour, kind)
            return
        try:
            await self.inner.send(text, photo_path)
        except Exception as e:  # noqa: BLE001
            log.warning("gate: inner alerter failed: %s", e)
        if rt.notify_macos_banner:
            await _maybe_macos(text)


async def _maybe_macos(text: str) -> None:
    """Local OS banner — best-effort, no-ops if not on macOS or osascript
    is missing. Subprocess is non-blocking via run_in_executor."""
    import asyncio
    import platform
    import shutil

    if platform.system() != "Darwin":
        return
    if not shutil.which("osascript"):
        return
    # Sanitise quotes for AppleScript.
    safe = text.replace('"', "'")[:240]
    script = f'display notification "{safe}" with title "AEGIS"'

    def _run():
        import subprocess
        subprocess.run(["osascript", "-e", script], timeout=2,
                       capture_output=True, check=False)

    try:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, _run)
    except Exception:  # noqa: BLE001
        pass


def wrap_alerter(inner: Alerter) -> NotificationGate:
    return NotificationGate(inner)
