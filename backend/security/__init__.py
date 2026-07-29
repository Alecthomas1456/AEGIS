"""Authentication and access control for AEGIS.

The v1 system bound to 0.0.0.0 with **zero** authentication on every REST route
and four of five WebSocket endpoints — including settings mutation, person
deletion and firmware flashing. This package closes that hole.

Two credential types:

* **Session** — a browser logs in with the household passcode and receives an
  opaque `aegis_session` cookie (HttpOnly, SameSite=Lax).
* **API token** — a named bearer token, used by the MCP server so an external
  agent can drive AEGIS. Tokens are listable and revocable.

Until a passcode is set (i.e. before onboarding completes) the system runs in
`setup` state: loopback requests are allowed so the user can reach onboarding,
but non-loopback requests are refused outright.
"""
from __future__ import annotations

from .auth import AuthStore, AuthState, Principal
from .deps import AuthMiddleware, require_principal, principal_from_websocket

__all__ = [
    "AuthStore",
    "AuthState",
    "Principal",
    "AuthMiddleware",
    "require_principal",
    "principal_from_websocket",
]
