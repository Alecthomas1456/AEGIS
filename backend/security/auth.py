"""Credential storage: passcode hashing, API tokens, browser sessions.

State lives in ``data/auth.json`` with 0600 permissions. Nothing here is ever
returned to a client in plaintext except a token at the moment it is minted —
that is the only chance the user gets to copy it.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

log = logging.getLogger("aegis.auth")

# scrypt parameters. n=2**15 keeps a passcode check around 60-90 ms on this
# class of machine — slow enough to make offline brute force painful, fast
# enough that a login does not feel laggy.
_SCRYPT_N = 1 << 15
_SCRYPT_R = 8
_SCRYPT_P = 1
_KEYLEN = 32
# scrypt needs roughly 128 * N * r bytes (~32 MB here) and OpenSSL's default
# ceiling is exactly 32 MB, so it refuses these parameters unless maxmem is
# raised. Without this, every login raises "memory limit exceeded".
_SCRYPT_MAXMEM = 128 * _SCRYPT_N * _SCRYPT_R * 2

SESSION_TTL_S = 30 * 24 * 3600
TOKEN_PREFIX = "aegis_"

PrincipalKind = Literal["session", "token", "setup", "loopback"]


@dataclass(frozen=True)
class Principal:
    """Who is making a request."""

    kind: PrincipalKind
    name: str
    token_id: str | None = None

    @property
    def is_agent(self) -> bool:
        return self.kind == "token"


@dataclass
class AuthState:
    """Public, safe-to-serialise view of auth configuration."""

    configured: bool
    setup_required: bool
    token_count: int
    session_count: int
    require_auth_local: bool


@dataclass
class _Passcode:
    salt: str
    hash: str
    updated: float = field(default_factory=time.time)


class AuthStore:
    """Load/save credentials and verify them.

    Synchronous by design: every operation is a small file read plus at most
    one scrypt call, and callers run it from a threadpool when it matters.
    """

    def __init__(self, path: Path, *, require_auth_local: bool = True) -> None:
        self.path = Path(path)
        self.require_auth_local = require_auth_local
        self._passcode: _Passcode | None = None
        self._tokens: dict[str, dict] = {}
        self._sessions: dict[str, dict] = {}
        self._mtime: float = 0.0
        self._load()

    # ------------------------------------------------------------------ io

    def _load(self) -> None:
        if not self.path.exists():
            self._save()
            return
        try:
            raw = json.loads(self.path.read_text())
        except (OSError, ValueError) as e:
            # A corrupt auth file must not brick the app, but it must be loud:
            # silently regenerating would hand out a fresh unauthenticated
            # install to whoever asked.
            log.error("auth store unreadable (%s) — refusing to reset it; "
                      "move %s aside to start over", e, self.path)
            raise
        pc = raw.get("passcode")
        self._passcode = _Passcode(**pc) if pc else None
        self._tokens = dict(raw.get("tokens") or {})
        self._sessions = dict(raw.get("sessions") or {})
        self._stamp()
        self._prune_sessions()

    def _stamp(self) -> None:
        try:
            self._mtime = self.path.stat().st_mtime
        except OSError:
            self._mtime = 0.0

    def _refresh_if_changed(self) -> None:
        """Reload when the file has been changed by someone else.

        Credentials are cached in memory, so a recovery edit made while the
        server is running — resetting a forgotten passcode, revoking a token
        from a script — would otherwise be ignored until a restart, which
        looks exactly like "the right passcode does not work".
        """
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return
        if mtime > self._mtime:
            log.info("auth store changed on disk — reloading")
            self._load()

    def _save(self) -> None:
        payload = {
            "version": 1,
            "passcode": (
                {"salt": self._passcode.salt,
                 "hash": self._passcode.hash,
                 "updated": self._passcode.updated}
                if self._passcode else None
            ),
            "tokens": self._tokens,
            "sessions": self._sessions,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError as e:
            log.warning("could not tighten permissions on %s: %s", self.path, e)
        self._stamp()

    # -------------------------------------------------------------- state

    @property
    def configured(self) -> bool:
        """True once a passcode has been set (onboarding finished)."""
        self._refresh_if_changed()
        return self._passcode is not None

    def state(self) -> AuthState:
        self._prune_sessions()
        return AuthState(
            configured=self.configured,
            setup_required=not self.configured,
            token_count=len(self._tokens),
            session_count=len(self._sessions),
            require_auth_local=self.require_auth_local,
        )

    # ----------------------------------------------------------- passcode

    @staticmethod
    def _derive(passcode: str, salt: bytes) -> str:
        return hashlib.scrypt(
            passcode.encode("utf-8"),
            salt=salt,
            n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
            maxmem=_SCRYPT_MAXMEM,
            dklen=_KEYLEN,
        ).hex()

    def set_passcode(self, passcode: str) -> None:
        if len(passcode) < 4:
            raise ValueError("passcode must be at least 4 characters")
        salt = secrets.token_bytes(16)
        self._passcode = _Passcode(salt=salt.hex(), hash=self._derive(passcode, salt))
        # Changing the passcode invalidates every existing browser session.
        self._sessions.clear()
        self._save()
        log.info("household passcode set; existing sessions invalidated")

    def verify_passcode(self, passcode: str) -> bool:
        self._refresh_if_changed()
        if self._passcode is None:
            return False
        want = self._passcode.hash
        got = self._derive(passcode, bytes.fromhex(self._passcode.salt))
        return hmac.compare_digest(want, got)

    # ------------------------------------------------------------- tokens

    def mint_token(self, name: str) -> str:
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        self._tokens[token] = {
            "name": name,
            "created": time.time(),
            "last_used": None,
        }
        self._save()
        log.info("minted API token %r", name)
        return token

    def verify_token(self, token: str) -> Principal | None:
        self._refresh_if_changed()
        # Constant-time compare against every known token so a timing side
        # channel cannot reveal a valid prefix.
        for known, meta in self._tokens.items():
            if hmac.compare_digest(known, token):
                meta["last_used"] = time.time()
                self._save()
                return Principal(kind="token", name=meta.get("name", "agent"),
                                 token_id=_token_fingerprint(known))
        return None

    def list_tokens(self) -> list[dict]:
        """Token metadata only — never the token itself."""
        return [
            {
                "id": _token_fingerprint(t),
                "name": m.get("name", ""),
                "created": m.get("created"),
                "last_used": m.get("last_used"),
                "preview": t[:len(TOKEN_PREFIX) + 4] + "…",
            }
            for t, m in self._tokens.items()
        ]

    def revoke_token(self, token_id: str) -> bool:
        for t in list(self._tokens):
            if _token_fingerprint(t) == token_id:
                del self._tokens[t]
                self._save()
                log.info("revoked API token %s", token_id)
                return True
        return False

    def primary_token(self) -> str | None:
        """The bootstrap MCP token, if it still exists.

        Returned so onboarding can show the copy-paste config. Only ever
        served to an already-authenticated session over loopback.
        """
        for t, m in self._tokens.items():
            if m.get("name") == "mcp":
                return t
        return None

    def ensure_bootstrap_token(self) -> str:
        existing = self.primary_token()
        if existing:
            return existing
        return self.mint_token("mcp")

    # ----------------------------------------------------------- sessions

    def open_session(self, name: str = "browser") -> tuple[str, float]:
        sid = secrets.token_urlsafe(32)
        expires = time.time() + SESSION_TTL_S
        self._sessions[sid] = {"name": name, "created": time.time(), "expires": expires}
        self._save()
        return sid, expires

    def verify_session(self, sid: str) -> Principal | None:
        self._refresh_if_changed()
        meta = self._sessions.get(sid)
        if not meta:
            return None
        if meta.get("expires", 0) < time.time():
            self._sessions.pop(sid, None)
            self._save()
            return None
        return Principal(kind="session", name=meta.get("name", "browser"))

    def close_session(self, sid: str) -> None:
        if self._sessions.pop(sid, None) is not None:
            self._save()

    def _prune_sessions(self) -> None:
        now = time.time()
        dead = [s for s, m in self._sessions.items() if m.get("expires", 0) < now]
        for s in dead:
            self._sessions.pop(s, None)
        if dead:
            self._save()


def _token_fingerprint(token: str) -> str:
    return hashlib.blake2b(token.encode("utf-8"), digest_size=6).hexdigest()
