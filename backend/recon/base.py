"""Pluggable reconstruction backend: video/photos -> Gaussian splat (.ply).

The heavy work (ffmpeg, COLMAP/GLOMAP, Brush/OpenSplat) runs as *subprocesses*
driven from a worker thread, never on the asyncio event loop — so a long
reconstruction can't stall the camera frame loop (see [[aegis-camera-freeze]]).

A backend only has to implement ``available()`` and ``run()``. The
``ReconManager`` owns job state, threading, progress broadcasting, and writing
the finished splat back into the Space.
"""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

log = logging.getLogger("aegis.recon")

# progress(stage, pct, msg) — stage in: frames|sfm|train|finalize
ProgressFn = Callable[[str, int, str], None]


@dataclass
class ReconJob:
    job_id: str
    space_id: str
    status: str = "queued"      # queued | running | done | error | cancelled | interrupted
    stage: str = "queued"
    pct: int = 0
    msg: str = ""
    error: str = ""
    warning: str = ""
    preset: str = "fast"
    inputs: list[Path] = field(default_factory=list)

    def public(self) -> dict:
        return {
            "job_id": self.job_id, "space_id": self.space_id, "status": self.status,
            "stage": self.stage, "pct": self.pct, "msg": self.msg, "error": self.error,
            "warning": self.warning, "preset": self.preset,
        }

    def to_disk(self) -> dict:
        d = self.public()
        d["inputs"] = [str(p) for p in self.inputs]
        return d


class ReconstructionBackend(Protocol):
    name: str

    def available(self) -> tuple[bool, str]:
        """(ok, human message). False => import-only; the UI says so."""
        ...

    def run(
        self,
        inputs: list[Path],
        out_ply: Path,
        work_dir: Path,
        progress: ProgressFn,
        preset: str = "fast",
        should_cancel: Callable[[], bool] | None = None,
    ) -> None:
        """Reconstruct a splat from ``inputs`` (videos and/or images) into
        ``out_ply``. Raises on failure. Uses ``work_dir`` for scratch.
        ``should_cancel`` is polled between steps to abort early."""
        ...


def have(cmd: str) -> bool:
    return shutil.which(cmd) is not None
