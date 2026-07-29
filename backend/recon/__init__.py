"""3D reconstruction + scene-understanding for user-built homes.

- ``autozone``  — derive a draft floor/zone layout from a Gaussian splat .ply.
- ``base``      — the pluggable ReconstructionBackend protocol + job model.
- ``local``     — local Apple-Silicon video/photo -> splat pipeline.
- ``manager``   — job state, threading, progress broadcasting.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("aegis.recon")


def build_recon_backend():
    """Pick a reconstruction backend from RECON_BACKEND (default ``local``).

    Returns None to disable reconstruction (import-only). Never raises — a
    missing engine just means ``available()`` reports it and the UI adapts."""
    kind = os.environ.get("RECON_BACKEND", "local").lower()
    if kind in ("", "none", "off"):
        return None
    if kind == "local":
        from .local import LocalReconBackend

        return LocalReconBackend()
    log.warning("unknown RECON_BACKEND=%s — disabling reconstruction", kind)
    return None
