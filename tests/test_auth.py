"""Credential storage and request-time enforcement.

v1 shipped with no authentication at all on a 0.0.0.0 bind. These tests pin the
behaviour that replaced it so the hole cannot silently reopen.
"""
from __future__ import annotations

import json

import pytest

from backend.security.auth import AuthStore
from backend.security.deps import resolve_principal

LOOPBACK = ("127.0.0.1", 54321)
LAN = ("192.168.1.50", 54321)


@pytest.fixture()
def store(tmp_path):
    return AuthStore(tmp_path / "auth.json")


def test_starts_unconfigured(store):
    assert store.configured is False
    assert store.state().setup_required is True


def test_passcode_roundtrip(store):
    store.set_passcode("open-sesame")
    assert store.configured is True
    assert store.verify_passcode("open-sesame") is True
    assert store.verify_passcode("open-sesamf") is False
    assert store.verify_passcode("") is False


def test_passcode_is_never_stored_in_plaintext(store, tmp_path):
    store.set_passcode("hunter2-hunter2")
    raw = (tmp_path / "auth.json").read_text()
    assert "hunter2" not in raw
    parsed = json.loads(raw)
    assert parsed["passcode"]["hash"] != "hunter2-hunter2"
    assert len(parsed["passcode"]["salt"]) == 32  # 16 random bytes, hex


def test_short_passcode_rejected(store):
    with pytest.raises(ValueError):
        store.set_passcode("abc")


def test_changing_passcode_invalidates_sessions(store):
    store.set_passcode("first-passcode")
    sid, _ = store.open_session()
    assert store.verify_session(sid) is not None
    store.set_passcode("second-passcode")
    assert store.verify_session(sid) is None


def test_token_lifecycle(store):
    token = store.mint_token("mcp")
    assert token.startswith("aegis_")
    principal = store.verify_token(token)
    assert principal is not None and principal.kind == "token"
    assert principal.name == "mcp"

    listed = store.list_tokens()
    assert len(listed) == 1
    # Metadata only — the secret itself must never be listed.
    assert token not in json.dumps(listed)

    assert store.revoke_token(listed[0]["id"]) is True
    assert store.verify_token(token) is None


def test_bootstrap_token_is_stable(store):
    a = store.ensure_bootstrap_token()
    b = store.ensure_bootstrap_token()
    assert a == b


def test_file_permissions_are_owner_only(store, tmp_path):
    store.set_passcode("permissions-test")
    mode = (tmp_path / "auth.json").stat().st_mode & 0o777
    assert mode == 0o600


# --------------------------------------------------------------- resolution


def _resolve(store, **kw):
    base = {"authorization": None, "session_cookie": None,
            "query_token": None, "client": LOOPBACK}
    base.update(kw)
    return resolve_principal(store, **base)


def test_unconfigured_allows_loopback_only(store):
    assert _resolve(store, client=LOOPBACK) is not None
    assert _resolve(store, client=LAN) is None


def test_configured_refuses_anonymous_even_on_loopback(store):
    store.set_passcode("configured-now")
    assert _resolve(store, client=LOOPBACK) is None
    assert _resolve(store, client=LAN) is None


def test_bearer_token_authenticates(store):
    store.set_passcode("configured-now")
    token = store.mint_token("mcp")
    p = _resolve(store, authorization=f"Bearer {token}", client=LAN)
    assert p is not None and p.is_agent


def test_query_token_authenticates_websockets(store):
    store.set_passcode("configured-now")
    token = store.mint_token("mcp")
    assert _resolve(store, query_token=token, client=LAN) is not None


def test_bad_token_does_not_fall_through_to_loopback_allowance(store):
    """An explicitly wrong credential is a hard failure.

    Otherwise an attacker on the box could probe with garbage and be quietly
    upgraded to the localhost allowance.
    """
    store.require_auth_local = False
    store.set_passcode("configured-now")
    assert _resolve(store, authorization="Bearer aegis_wrong", client=LOOPBACK) is None


def test_local_allowance_when_opted_out(store):
    store.set_passcode("configured-now")
    store.require_auth_local = False
    assert _resolve(store, client=LOOPBACK) is not None
    assert _resolve(store, client=LAN) is None


def test_session_cookie_authenticates(store):
    store.set_passcode("configured-now")
    sid, _ = store.open_session()
    assert _resolve(store, session_cookie=sid, client=LAN) is not None
    store.close_session(sid)
    assert _resolve(store, session_cookie=sid, client=LAN) is None


def test_expired_session_is_rejected_and_pruned(store, monkeypatch):
    import backend.security.auth as auth_mod

    store.set_passcode("configured-now")
    sid, _ = store.open_session()
    real_time = auth_mod.time.time

    monkeypatch.setattr(auth_mod.time, "time",
                        lambda: real_time() + auth_mod.SESSION_TTL_S + 10)
    assert store.verify_session(sid) is None


def test_corrupt_store_refuses_to_silently_reset(tmp_path):
    """A truncated auth.json must not quietly become a fresh, open install."""
    p = tmp_path / "auth.json"
    p.write_text("{not json")
    with pytest.raises(ValueError):
        AuthStore(p)


def test_an_external_change_to_the_file_is_picked_up(tmp_path):
    """Credentials are cached in memory, so a recovery edit made while the
    server runs — resetting a forgotten passcode from a script — must not be
    ignored. When it was, the correct passcode was rejected until a restart,
    which is indistinguishable from the passcode being wrong."""
    path = tmp_path / "auth.json"
    running = AuthStore(path)
    running.set_passcode("original-passcode")
    assert running.verify_passcode("original-passcode")

    # A second handle stands in for the out-of-band edit.
    recovery = AuthStore(path)
    recovery.set_passcode("recovered-passcode")

    # mtime has 1s resolution on some filesystems; make the change detectable.
    import os
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 2))

    assert running.verify_passcode("recovered-passcode") is True
    assert running.verify_passcode("original-passcode") is False


def test_a_token_revoked_elsewhere_stops_working(tmp_path):
    path = tmp_path / "auth.json"
    running = AuthStore(path)
    running.set_passcode("some-passcode")
    token = running.mint_token("agent")
    assert running.verify_token(token) is not None

    recovery = AuthStore(path)
    recovery.revoke_token(recovery.list_tokens()[0]["id"])

    import os
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 2))

    assert running.verify_token(token) is None
