"""Per-node ingest tokens.

Each ESP32 node gets a random token at onboarding, baked into its firmware. The
node presents it on the ``/ws/sensor-ingest`` WebSocket; the backend checks it
here. These are *device* tokens (not user passwords) — losing one only lets
someone push fake CSI for that node id on the LAN, so a small 0600 JSON file is
an acceptable store. WiFi passwords are NEVER written here (they live only in
the transient firmware build and are wiped after upload).
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
from pathlib import Path

log = logging.getLogger("aegis.sensors.tokens")


class TokenStore:
    def __init__(self, path: Path):
        self._path = Path(path)
        self._tokens: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if self._path.exists():
            try:
                self._tokens = json.loads(self._path.read_text())
            except Exception as e:  # noqa: BLE001
                log.warning("token store load failed: %s", e)
                self._tokens = {}

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self._path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(self._tokens, f, indent=2)
            os.replace(tmp, self._path)
            os.chmod(self._path, 0o600)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def issue(self, node_id: str) -> str:
        """Mint (or rotate) a token for a node and persist it."""
        tok = secrets.token_hex(16)
        self._tokens[node_id] = tok
        self._save()
        return tok

    def get(self, node_id: str) -> str:
        return self._tokens.get(node_id, "")

    def valid(self, node_id: str, token: str) -> bool:
        expected = self._tokens.get(node_id)
        if not expected or not token:
            return False
        return secrets.compare_digest(expected, token)

    def revoke(self, node_id: str) -> None:
        if self._tokens.pop(node_id, None) is not None:
            self._save()

    def prune(self, keep_node_ids) -> int:
        """Drop tokens whose node no longer exists (failed/re-flashed attempts).
        Keeps the store tidy so it never accumulates dead credentials."""
        keep = set(keep_node_ids)
        dead = [n for n in self._tokens if n not in keep]
        for n in dead:
            self._tokens.pop(n, None)
        if dead:
            self._save()
        return len(dead)
