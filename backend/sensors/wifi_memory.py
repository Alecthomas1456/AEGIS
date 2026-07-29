"""Remember the WiFi the user provisions nodes onto, so they enter it once.

macOS hides the live SSID from apps without Location permission (returns
"<redacted>"), and re-typing the network + password for every board is
tedious. We persist the last-used SSID + password to a 0600 file so the
onboarding wizard prefills both for subsequent boards. Fully local; the file
is readable only by the user. Stored because re-provisioning nodes needs it —
this is a deliberate convenience for a local, single-user security system.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

log = logging.getLogger("aegis.sensors.wifi_memory")


class WifiMemory:
    def __init__(self, path: Path):
        self._path = Path(path)
        self._data: dict = {}
        self._load()

    def _load(self) -> None:
        if self._path.exists():
            try:
                self._data = json.loads(self._path.read_text())
            except Exception as e:  # noqa: BLE001
                # User-visible: the onboarding wizard silently stops prefilling
                # the network and the user has to retype it for every board.
                log.warning("wifi memory load failed (%s) — %s will be rewritten "
                            "on the next provision", e, self._path)

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self._path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(self._data, f, indent=2)
            os.replace(tmp, self._path)
            os.chmod(self._path, 0o600)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def remember(self, ssid: str, password: str) -> None:
        if not ssid:
            return
        self._data = {"ssid": ssid, "password": password or ""}
        self._save()

    @property
    def ssid(self) -> str:
        return self._data.get("ssid", "")

    @property
    def password(self) -> str:
        return self._data.get("password", "")

    @property
    def has_password(self) -> bool:
        return bool(self._data.get("password"))
