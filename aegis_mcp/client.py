"""HTTP client the MCP tools use to talk to a running AEGIS instance.

The MCP server holds no state and does no reasoning. It is a typed, well
described surface over the AEGIS REST API, plus the image plumbing that lets an
agent actually *see* what the cameras saw.

Errors are returned, never raised. An agent that gets
``{"ok": false, "error": ..., "hint": ...}`` can adapt; one that gets a stack
trace through a tool boundary usually cannot.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("aegis.mcp.client")

DEFAULT_URL = "http://127.0.0.1:8000"
_TOKEN_FILE = "data/mcp_token"


class AegisError(Exception):
    """Only raised for programming errors inside this package."""


def _discover_token(repo_root: Path) -> str:
    token = os.environ.get("AEGIS_TOKEN", "").strip()
    if token:
        return token
    candidate = repo_root / _TOKEN_FILE
    if candidate.exists():
        return candidate.read_text().strip()
    return ""


class AegisClient:
    """Thin async wrapper around the AEGIS API."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        repo_root: Path | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.repo_root = repo_root or Path(__file__).resolve().parents[1]
        self.base_url = (base_url or os.environ.get("AEGIS_URL") or DEFAULT_URL).rstrip("/")
        self.token = token if token is not None else _discover_token(self.repo_root)
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def _ensure(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            headers = {"User-Agent": "aegis-mcp/2.0"}
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers=headers,
                timeout=httpx.Timeout(self._timeout, connect=5.0),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    # ------------------------------------------------------------ requests

    async def request(
        self,
        method: str,
        path: str,
        *,
        tool: str = "",
        params: dict | None = None,
        json: Any = None,
        data: dict | None = None,
        files: dict | None = None,
        timeout: float | None = None,
        raw: bool = False,
    ) -> Any:
        client = await self._ensure()
        headers = {"X-Aegis-Tool": tool} if tool else None
        try:
            r = await client.request(
                method, path, params=params, json=json, data=data, files=files,
                headers=headers,
                timeout=httpx.Timeout(timeout or self._timeout, connect=5.0),
            )
        except httpx.ConnectError:
            return _err(
                f"cannot reach AEGIS at {self.base_url}",
                hint="Is AEGIS running? Start it with ./run.sh from the repo root.",
            )
        except httpx.ReadTimeout:
            return _err(
                f"AEGIS did not answer within {timeout or self._timeout:.0f}s",
                hint="The request may be heavy (video decode). Try a smaller range.",
            )
        except httpx.HTTPError as e:
            return _err(f"transport error talking to AEGIS: {e}")

        if r.status_code == 401:
            return _err(
                "AEGIS rejected the credentials",
                hint=("Set AEGIS_TOKEN to a token minted in AEGIS → Settings → "
                      "Agent access, or complete onboarding if this is a new install."),
            )
        if r.status_code == 404:
            return _err(f"not found: {path}",
                        hint="The id may be wrong, or the feature is not enabled.")
        if r.status_code >= 400:
            return _err(_detail(r), status=r.status_code)

        if raw:
            return r.content
        if not r.content:
            return {"ok": True}
        try:
            return r.json()
        except ValueError:
            return {"ok": True, "text": r.text[:4000]}

    async def get(self, path: str, **kw) -> Any:
        return await self.request("GET", path, **kw)

    async def post(self, path: str, **kw) -> Any:
        return await self.request("POST", path, **kw)

    async def delete(self, path: str, **kw) -> Any:
        return await self.request("DELETE", path, **kw)

    async def get_bytes(self, path: str, **kw) -> bytes | dict:
        """Fetch binary content (a JPEG, an MP4). Returns an error dict on failure."""
        return await self.request("GET", path, raw=True, **kw)


def _detail(r: httpx.Response) -> str:
    try:
        payload = r.json()
        if isinstance(payload, dict):
            return str(payload.get("detail") or payload.get("error") or payload)
    except ValueError:
        pass
    return r.text[:500] or f"HTTP {r.status_code}"


def _err(msg: str, *, hint: str | None = None, status: int | None = None) -> dict:
    out: dict[str, Any] = {"ok": False, "error": msg}
    if hint:
        out["hint"] = hint
    if status:
        out["status"] = status
    return out


def is_error(value: Any) -> bool:
    return isinstance(value, dict) and value.get("ok") is False
