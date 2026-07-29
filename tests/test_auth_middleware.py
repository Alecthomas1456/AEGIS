"""The auth middleware, exercised over real HTTP.

`test_auth.py` covers credential logic; this covers the thing that actually
stands between the network and the data. v1 had nothing here at all.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from backend.security.auth import AuthStore
from backend.security.deps import SESSION_COOKIE, AuthMiddleware, require_principal


class _PeerAddress:
    """Rewrite the ASGI peer address so loopback rules can be tested.

    Starlette's TestClient reports the peer as the hostname "testclient",
    which the loopback check correctly refuses — so tests that care about the
    caller's address have to set it explicitly.
    """

    def __init__(self, app, host: str, port: int = 50000):
        self.app = app
        self.peer = (host, port)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "client": self.peer}
        await self.app(scope, receive, send)


@pytest.fixture()
def app_and_store(tmp_path):
    store = AuthStore(tmp_path / "auth.json")
    app = FastAPI()
    app.add_middleware(AuthMiddleware, store=store)

    @app.get("/health")
    async def health():
        return {"ok": True}

    @app.get("/api/auth/status")
    async def status():
        return {"configured": store.configured}

    @app.get("/api/persons")
    async def persons(request: Request):
        p = require_principal(request)
        return {"caller": p.name, "kind": p.kind}

    @app.post("/api/settings")
    async def settings(request: Request):
        require_principal(request)
        return {"ok": True}

    return app, store


def test_health_is_always_public(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    with TestClient(app) as c:
        assert c.get("/health").status_code == 200


def test_auth_status_is_public_so_the_ui_can_bootstrap(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    with TestClient(app) as c:
        assert c.get("/api/auth/status").status_code == 200


def test_protected_route_rejects_anonymous_once_configured(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    with TestClient(app) as c:
        r = c.get("/api/persons")
        assert r.status_code == 401
        assert r.headers.get("WWW-Authenticate") == "Bearer"


def test_setup_mode_allows_loopback_so_onboarding_is_reachable(app_and_store):
    app, store = app_and_store
    assert not store.configured
    with TestClient(_PeerAddress(app, "127.0.0.1")) as c:
        r = c.get("/api/persons")
        assert r.status_code == 200
        assert r.json()["kind"] == "setup"


def test_setup_mode_still_refuses_non_loopback(app_and_store):
    """Pre-onboarding, the box may reach itself. The network may not."""
    app, store = app_and_store
    assert not store.configured
    with TestClient(_PeerAddress(app, "192.168.1.44")) as c:
        r = c.get("/api/persons")
        assert r.status_code == 401
        assert r.json()["setup_required"] is True


def test_an_unresolvable_peer_fails_closed(app_and_store):
    """A non-IP peer address must be treated as remote, never as localhost."""
    app, store = app_and_store
    with TestClient(_PeerAddress(app, "some-hostname")) as c:
        assert c.get("/api/persons").status_code == 401


def test_bearer_token_is_accepted(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    token = store.mint_token("hermes")
    with TestClient(app) as c:
        r = c.get("/api/persons", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        body = r.json()
        assert body["kind"] == "token" and body["caller"] == "hermes"


def test_revoked_token_stops_working(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    token = store.mint_token("hermes")
    store.revoke_token(store.list_tokens()[0]["id"])
    with TestClient(app) as c:
        r = c.get("/api/persons", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 401


def test_session_cookie_is_accepted(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    sid, _ = store.open_session()
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sid)
        assert c.get("/api/persons").status_code == 200


def test_mutating_routes_are_protected_too(app_and_store):
    """The v1 hole that mattered most: POST /api/settings was wide open."""
    app, store = app_and_store
    store.set_passcode("locked-down")
    with TestClient(app) as c:
        assert c.post("/api/settings", json={}).status_code == 401


def test_garbage_token_is_refused(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    with TestClient(app) as c:
        r = c.get("/api/persons", headers={"Authorization": "Bearer not-a-real-token"})
        assert r.status_code == 401


def test_malformed_authorization_header_is_refused(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    with TestClient(app) as c:
        for header in ("Bearer", "Basic abc", "aegis_token_without_scheme", ""):
            r = c.get("/api/persons", headers={"Authorization": header})
            assert r.status_code == 401, f"accepted a malformed header: {header!r}"


def test_401_tells_the_ui_whether_setup_is_needed(app_and_store):
    app, store = app_and_store
    store.set_passcode("locked-down")
    with TestClient(app) as c:
        assert c.get("/api/persons").json()["setup_required"] is False


def test_agent_activity_is_recorded_for_token_calls(app_and_store):
    from backend.agent_activity import AgentActivityLog

    app, store = app_and_store
    activity = AgentActivityLog()
    # Rebuild with the activity tap attached.
    app.user_middleware.clear()
    app.middleware_stack = None
    app.add_middleware(AuthMiddleware, store=store, activity=activity)

    store.set_passcode("locked-down")
    token = store.mint_token("hermes")
    with TestClient(app) as c:
        c.get("/api/persons", headers={"Authorization": f"Bearer {token}",
                                       "X-Aegis-Tool": "list_people"})

    recent = activity.recent()
    assert len(recent) == 1
    assert recent[0]["tool"] == "list_people"
    assert recent[0]["agent"] == "hermes"
    assert recent[0]["ok"] is True
    assert activity.summary()["connected"] is True


def test_session_calls_are_not_logged_as_agent_activity(app_and_store):
    """The panel shows what the AGENT did. A human clicking around is noise."""
    from backend.agent_activity import AgentActivityLog

    app, store = app_and_store
    activity = AgentActivityLog()
    app.user_middleware.clear()
    app.middleware_stack = None
    app.add_middleware(AuthMiddleware, store=store, activity=activity)

    store.set_passcode("locked-down")
    sid, _ = store.open_session()
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sid)
        c.get("/api/persons")

    assert activity.recent() == []


def test_status_reports_the_signed_in_session(app_and_store):
    """Regression: /api/auth/status is a public path, so the middleware used to
    skip principal resolution for it entirely — the UI signed in successfully
    and then sat on the lock screen forever because the one endpoint that
    reports session state was the one that never looked at the session."""
    app, store = app_and_store

    @app.get("/api/auth/whoami")
    async def whoami(request: Request):
        p = getattr(request.state, "principal", None)
        return {"authenticated": p is not None, "kind": p.kind if p else None}

    store.set_passcode("locked-down")
    sid, _ = store.open_session()
    with TestClient(app) as c:
        c.cookies.set(SESSION_COOKIE, sid)
        # The public status path must still see the session.
        assert c.get("/api/auth/status").status_code == 200
        body = c.get("/api/auth/whoami").json()
        assert body["authenticated"] is True
        assert body["kind"] == "session"
