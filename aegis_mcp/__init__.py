"""AEGIS as an MCP server.

Lets an external agent see the cameras, review footage, read person dossiers,
sense people through walls, change the security mode — and be woken by an
incident at any hour via `wait_for_incident`.
"""
from __future__ import annotations

from .client import AegisClient
from .server import build_server

__all__ = ["AegisClient", "build_server"]
__version__ = "2.0.0"
