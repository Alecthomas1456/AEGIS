"""Request-time enforcement: ASGI middleware for REST, helper for WebSockets."""
from __future__ import annotations

import ipaddress
import logging
import time

from fastapi import HTTPException, Request, WebSocket
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .auth import AuthStore, Principal

log = logging.getLogger("aegis.auth")

SESSION_COOKIE = "aegis_session"

# Reachable without credentials, always. Everything else requires a principal.
_PUBLIC_PATHS = frozenset({
    "/health",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/bootstrap",
})

# Docs + the OpenAPI schema stay open on loopback only; they leak the route
# surface but no data, and they are genuinely useful during setup.
_LOOPBACK_ONLY_PATHS = frozenset({"/docs", "/redoc", "/openapi.json"})


def _is_loopback(request_client: tuple[str, int] | None) -> bool:
    if not request_client:
        return False
    try:
        return ipaddress.ip_address(request_client[0]).is_loopback
    except ValueError:
        return False


def _extract_bearer(header: str | None) -> str | None:
    if not header:
        return None
    parts = header.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def resolve_principal(
    store: AuthStore,
    *,
    authorization: str | None,
    session_cookie: str | None,
    query_token: str | None,
    client: tuple[str, int] | None,
) -> Principal | None:
    """Work out who is calling, or None if nobody valid is."""
    token = _extract_bearer(authorization) or query_token
    if token:
        p = store.verify_token(token)
        if p:
            return p
        # An explicitly supplied bad token is a hard no — do not silently
        # fall through to the loopback allowance.
        return None

    if session_cookie:
        p = store.verify_session(session_cookie)
        if p:
            return p

    if not store.configured:
        # Pre-onboarding: the machine itself may reach the API so the user can
        # complete setup. Anything off-box is refused.
        return Principal(kind="setup", name="setup") if _is_loopback(client) else None

    if not store.require_auth_local and _is_loopback(client):
        return Principal(kind="loopback", name="localhost")

    return None


class AuthMiddleware(BaseHTTPMiddleware):
    """Reject unauthenticated calls before they reach a route handler.

    Also doubles as the agent-activity tap: any request authenticated with an
    API token is recorded, so the UI can show what the connected agent did.
    """

    def __init__(self, app, store: AuthStore, activity=None) -> None:
        super().__init__(app)
        self.store = store
        self.activity = activity

    async def dispatch(self, request: Request, call_next):
        path = request.url.path

        if request.method == "OPTIONS":
            return await call_next(request)

        if path in _PUBLIC_PATHS:
            # Public, but still resolve who is calling when we can. Without
            # this, /api/auth/status could never report `authenticated: true`
            # — the UI would sign in successfully and stay on the lock screen
            # forever, because the one endpoint that reports session state was
            # the one endpoint that never looked at the session.
            request.state.principal = resolve_principal(
                self.store,
                authorization=request.headers.get("authorization"),
                session_cookie=request.cookies.get(SESSION_COOKIE),
                query_token=request.query_params.get("token"),
                client=request.scope.get("client"),
            )
            return await call_next(request)

        if path in _LOOPBACK_ONLY_PATHS:
            if _is_loopback(request.scope.get("client")):
                return await call_next(request)
            return JSONResponse({"detail": "not available remotely"}, status_code=404)

        needs_auth = path.startswith("/api/") or path.startswith("/model") or path.startswith("/clips")
        if not needs_auth:
            return await call_next(request)

        principal = resolve_principal(
            self.store,
            authorization=request.headers.get("authorization"),
            session_cookie=request.cookies.get(SESSION_COOKIE),
            query_token=request.query_params.get("token"),
            client=request.scope.get("client"),
        )
        if principal is None:
            return JSONResponse(
                {
                    "detail": "authentication required",
                    "setup_required": not self.store.configured,
                },
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        request.state.principal = principal

        if principal.kind != "token" or self.activity is None:
            return await call_next(request)

        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            self.activity.record(
                agent=principal.name,
                tool=request.headers.get("x-aegis-tool") or f"{request.method} {path}",
                path=path,
                method=request.method,
                status=status,
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )


def require_principal(request: Request) -> Principal:
    """FastAPI dependency for routes that want to know the caller."""
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise HTTPException(status_code=401, detail="authentication required")
    return principal


async def principal_from_websocket(store: AuthStore, websocket: WebSocket) -> Principal | None:
    """Authenticate a WebSocket handshake.

    Returns None when the socket should be rejected; the caller closes with
    policy code 4401 so the client can tell auth failure from a network drop.
    """
    return resolve_principal(
        store,
        authorization=websocket.headers.get("authorization"),
        session_cookie=websocket.cookies.get(SESSION_COOKIE),
        query_token=websocket.query_params.get("token"),
        client=websocket.scope.get("client"),
    )
