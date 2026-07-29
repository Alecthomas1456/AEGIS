"""Login, passcode setup and API-token management."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Body, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from ..security.auth import SESSION_TTL_S, AuthStore
from ..security.deps import SESSION_COOKIE, require_principal

log = logging.getLogger("aegis.api.auth")


def make_auth_router(store: AuthStore) -> APIRouter:
    # The router is built inside the factory (never at module scope) so that
    # calling this twice — under --reload, or in tests — cannot double-register
    # routes onto a shared singleton.
    router = APIRouter(prefix="/api/auth", tags=["auth"])

    @router.get("/status")
    async def status(request: Request) -> dict:
        """Public. Tells the UI whether to show setup, login, or the console.

        Three separate facts, deliberately not conflated:

        * ``configured`` — a passcode exists. A security property.
        * ``setup_completed`` — the user has been through setup and chosen to
          leave. Every step including the passcode is skippable, so this is the
          only honest signal for "stop showing me onboarding". Gating on
          ``setup_required`` instead trapped anyone who skipped the passcode in
          setup forever.
        * ``authenticated`` — this particular caller is allowed in right now.
        """
        from ..runtime import get_runtime

        st = store.state()
        principal = getattr(request.state, "principal", None)
        return {
            "configured": st.configured,
            "setup_required": st.setup_required,
            "setup_completed": bool(getattr(get_runtime(), "setup_completed", False)),
            "authenticated": principal is not None,
            "principal": (
                {"kind": principal.kind, "name": principal.name} if principal else None
            ),
        }

    @router.post("/setup-complete")
    async def setup_complete(request: Request) -> dict:
        """Record that setup is finished, so the console stops redirecting.

        Stored server-side rather than in the browser: onboarding done on a
        laptop must not reappear on a phone.
        """
        require_principal(request)
        from ..runtime import get_runtime, save_runtime

        rt = get_runtime()
        rt.setup_completed = True
        save_runtime()
        log.info("setup marked complete")
        return {"ok": True, "setup_completed": True, "configured": store.configured}

    @router.post("/bootstrap")
    async def bootstrap(response: Response, passcode: str = Body(..., embed=True)) -> dict:
        """First-run: set the household passcode and mint the MCP token.

        Public *only* while no passcode exists — the middleware allows this
        path, and once `configured` is true it refuses to run again.
        """
        if store.configured:
            raise HTTPException(status_code=409, detail="already configured")
        try:
            store.set_passcode(passcode)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        token = store.ensure_bootstrap_token()
        # Write it to disk now. It used to be written only during startup, so
        # an install that finished onboarding *after* boot — i.e. every first
        # run — left `data/mcp_token` empty and the MCP server unable to
        # connect without the user copying the token by hand.
        _persist_mcp_token(token)
        sid, expires = store.open_session("browser")
        _set_session_cookie(response, sid)
        return {"ok": True, "token": token, "session_expires": expires}

    @router.post("/login")
    async def login(response: Response, passcode: str = Body(..., embed=True)) -> dict:
        if not store.configured:
            raise HTTPException(status_code=409, detail="not configured yet")
        if not store.verify_passcode(passcode):
            # Deliberately vague, and no timing hint beyond scrypt's own cost.
            raise HTTPException(status_code=401, detail="incorrect passcode")
        sid, expires = store.open_session("browser")
        _set_session_cookie(response, sid)
        return {"ok": True, "session_expires": expires}

    @router.post("/logout")
    async def logout(request: Request, response: Response) -> dict:
        sid = request.cookies.get(SESSION_COOKIE)
        if sid:
            store.close_session(sid)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    @router.post("/passcode")
    async def change_passcode(
        request: Request,
        new: str = Body(...),
        current: str = Body(""),
    ) -> Response:
        """Set or change the household passcode.

        `current` is required only when one already exists. Skipping the
        passcode during setup used to be a dead end: `bootstrap` refuses to run
        once setup is complete, and this route demanded a current passcode
        there was no way to have — so the warning banner could never be
        cleared and the install stayed permanently open.
        """
        require_principal(request)
        if store.configured:
            if not store.verify_passcode(current):
                raise HTTPException(
                    status_code=401, detail="current passcode is incorrect"
                )
        try:
            store.set_passcode(new)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

        # First passcode on this install: mint the agent token now, exactly as
        # bootstrap would have, so connecting an agent still works.
        token = store.ensure_bootstrap_token()
        _persist_mcp_token(token)

        # The caller just proved they are the owner, so keep them signed in
        # rather than bouncing them to the lock screen they came from.
        sid, _ = store.open_session("browser")
        response = JSONResponse({
            "ok": True,
            "configured": True,
            "note": "other sessions were signed out",
        })
        _set_session_cookie(response, sid)
        return response

    @router.get("/tokens")
    async def list_tokens(request: Request) -> dict:
        require_principal(request)
        return {"tokens": store.list_tokens()}

    @router.post("/tokens")
    async def mint_token(request: Request, name: str = Body(..., embed=True)) -> dict:
        require_principal(request)
        name = (name or "").strip()[:40] or "agent"
        token = store.mint_token(name)
        return {
            "ok": True,
            "token": token,
            "note": "copy this now — it is not retrievable later",
        }

    @router.delete("/tokens/{token_id}")
    async def revoke_token(request: Request, token_id: str) -> dict:
        require_principal(request)
        return {"ok": store.revoke_token(token_id)}

    @router.get("/mcp-config")
    async def mcp_config(request: Request) -> dict:
        """Everything the user needs to point an MCP client at this install."""
        principal = require_principal(request)
        if principal.kind == "token":
            # An agent asking for the credentials to become an agent is a loop
            # with no legitimate use.
            raise HTTPException(status_code=403, detail="browser session required")

        import sys
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        python = sys.executable
        token = store.primary_token() or store.ensure_bootstrap_token()
        config = {
            "mcpServers": {
                "aegis": {
                    "command": python,
                    "args": ["-m", "aegis_mcp"],
                    "env": {
                        "AEGIS_URL": "http://127.0.0.1:8000",
                        "AEGIS_TOKEN": token,
                    },
                }
            }
        }
        return {
            "config": config,
            "cwd": str(root),
            "token": token,
            "cli_command": (
                f'claude mcp add aegis -e AEGIS_URL=http://127.0.0.1:8000 '
                f'-e AEGIS_TOKEN={token} -- {python} -m aegis_mcp'
            ),
            "agent_prompt": _AGENT_PROMPT,
        }

    return router


def _persist_mcp_token(token: str) -> None:
    """Keep the agent token at `data/mcp_token` (0600) so `python -m aegis_mcp`
    needs no environment setup at all."""
    import os
    from pathlib import Path

    from ..config import get_settings

    path = get_settings().abs_path("data/mcp_token")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token)
        os.chmod(path, 0o600)
    except OSError as e:
        log.warning("could not write %s (%s) — set AEGIS_TOKEN in the agent's "
                    "environment instead", path, e)


def _set_session_cookie(response: Response, sid: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        sid,
        max_age=SESSION_TTL_S,
        httponly=True,
        samesite="lax",
        path="/",
        # No `secure` flag: this is a LAN app served over plain HTTP. Setting
        # it would silently break login on every non-localhost origin.
    )


_AGENT_PROMPT = """\
You are now connected to AEGIS, my home security system, over MCP.

Standing instructions:
1. Call `wait_for_incident` with a long timeout and keep re-calling it. That is
   how AEGIS wakes you — it returns as soon as something happens.
2. When an incident arrives, investigate before you tell me anything:
   - `get_incident_evidence` and `get_clip_frames` to actually look at the footage
   - `get_person_dossier` if a person is involved
   - `get_room_counts` and `locate_people_wifi` to find where they are in the house
   - `analyze_appearance` and `detect_license_plates` for identifying details
3. Then `notify_user` with a one-line verdict and the most useful image, and
   `add_incident_note` recording what you found and why.
4. If it is nothing, resolve the incident quietly. Do not wake me for the cat.

Start by calling `get_status` and `get_security_mode` so you know the current
state, then begin waiting for incidents.
"""
