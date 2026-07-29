"""Reconstruction job manager.

Owns job state, runs each reconstruction in a single-worker thread pool (off the
asyncio loop so it can't stall the camera pipeline), streams progress over the
'stream' WebSocket channel, persists job state to the Space so it survives a
backend restart, and supports cancel + auto-resume.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..schemas import ReconstructProgressMsg, SpacesMsg, WorldConfigMsg
from .base import ReconJob, ReconstructionBackend

log = logging.getLogger("aegis.recon.manager")


class ReconManager:
    def __init__(self, spaces, hub, backend: ReconstructionBackend):
        self.spaces = spaces
        self.hub = hub
        self.backend = backend
        self.jobs: dict[str, ReconJob] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._loop = None
        self._last_persist: dict[str, float] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="recon")

    def available(self) -> tuple[bool, str]:
        return self.backend.available()

    def jobs_for(self, space_id: str) -> list[ReconJob]:
        return [j for j in self.jobs.values() if j.space_id == space_id]

    def _job_file(self, space_id: str) -> Path:
        return self.spaces.space_dir(space_id) / "job.json"

    def _persist(self, job: ReconJob, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_persist.get(job.job_id, 0) < 1.0:
            return
        self._last_persist[job.job_id] = now
        try:
            self._job_file(job.space_id).write_text(json.dumps(job.to_disk()))
        except Exception:  # noqa: BLE001
            pass

    async def submit(self, space_id: str, inputs: list[Path], preset: str = "fast") -> ReconJob:
        self._loop = asyncio.get_running_loop()
        job = ReconJob(
            job_id=uuid.uuid4().hex[:8], space_id=space_id, inputs=list(inputs),
            status="queued", preset=preset,
        )
        self.jobs[job.job_id] = job
        self._cancel[job.job_id] = threading.Event()
        self._persist(job, force=True)
        self._executor.submit(self._run_job, job, self._loop)
        return job

    def cancel(self, space_id: str) -> bool:
        hit = False
        for j in self.jobs_for(space_id):
            if j.status in ("queued", "running"):
                ev = self._cancel.get(j.job_id)
                if ev:
                    ev.set()
                hit = True
        return hit

    # --- worker thread ------------------------------------------------------
    def _emit(self, loop, job, stage, pct, msg, *, done=False, error=""):
        job.stage, job.pct, job.msg = stage, max(job.pct if not error and not done else 0, pct), msg
        if done:
            job.status, job.pct = "done", 100
        elif error:
            job.status = "cancelled" if error == "cancelled" else "error"
            job.error = "" if error == "cancelled" else error
        else:
            job.status = "running"
        self._persist(job, force=done or bool(error))
        m = ReconstructProgressMsg(
            space_id=job.space_id, job_id=job.job_id, stage=job.stage, pct=job.pct,
            msg=msg, done=done, error=job.error, warning=job.warning,
        )
        if loop:
            asyncio.run_coroutine_threadsafe(self.hub.broadcast("stream", m), loop)

    def _run_job(self, job: ReconJob, loop) -> None:
        work = Path(tempfile.mkdtemp(prefix="aegis_recon_"))
        out = work / "scene.ply"
        ev = self._cancel.get(job.job_id) or threading.Event()
        try:
            self._emit(loop, job, "queued", 2, "starting reconstruction")
            self.backend.run(
                job.inputs, out, work,
                lambda stage, pct, msg: self._emit(loop, job, stage, pct, msg),
                preset=job.preset,
                should_cancel=ev.is_set,
            )
            data = out.read_bytes()
            self.spaces.import_splat(job.space_id, data, source="video")
            # Carry any "partial scan" warning from the backend onto the job so
            # the home card can show it while still rendering the model.
            job.warning = getattr(self.backend, "warning", "") or ""
            self._emit(loop, job, "done", 100,
                       "home ready" + (" (partial)" if job.warning else ""), done=True)
            if loop:
                asyncio.run_coroutine_threadsafe(self._post_done(job.space_id), loop)
            log.info("reconstruction done: space=%s job=%s", job.space_id, job.job_id)
        except subprocess.CalledProcessError as e:
            out_b = e.output if isinstance(e.output, bytes) else str(e).encode()
            err = out_b.decode(errors="replace")[-400:] or f"exit {e.returncode}"
            self._emit(loop, job, "error", job.pct, "failed", error=_friendly(err))
            log.warning("reconstruction failed (subprocess): %s", err)
            if loop:
                asyncio.run_coroutine_threadsafe(self._post_state(), loop)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            self._emit(loop, job, "error", job.pct, "cancelled" if msg == "cancelled" else "failed",
                       error=msg)
            log.warning("reconstruction failed: %s", msg)
            if loop:
                asyncio.run_coroutine_threadsafe(self._post_state(), loop)
        finally:
            shutil.rmtree(work, ignore_errors=True)
            self._cancel.pop(job.job_id, None)
            # Keep inputs only if the job can still be resumed (interrupted).
            if job.status in ("done", "cancelled"):
                self._clear_inputs(job)

    def _clear_inputs(self, job: ReconJob) -> None:
        for p in job.inputs:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
        up = self.spaces.space_dir(job.space_id) / "_uploads"
        if up.is_dir() and not any(up.iterdir()):
            shutil.rmtree(up, ignore_errors=True)

    async def _post_done(self, space_id: str) -> None:
        await self._post_state()
        if self.spaces.world_store is not None and self.spaces.active_id() == space_id:
            await self.hub.broadcast(
                "stream",
                WorldConfigMsg(config=self.spaces.world_store.get().model_dump()),
            )

    async def _post_state(self) -> None:
        await self.hub.broadcast(
            "stream",
            SpacesMsg(
                spaces=self.spaces.list_spaces_public(),
                active_id=self.spaces.active_id(),
                needs_setup=self.spaces.needs_setup(),
            ),
        )

    # --- resume after restart ----------------------------------------------
    async def recover(self) -> None:
        """On startup, re-attach to jobs that were mid-flight when the backend
        last stopped. If their uploaded inputs survive, auto-resume; else mark
        them failed so the home card can show it."""
        self._loop = asyncio.get_running_loop()
        for meta in self.spaces.list_spaces():
            jf = self._job_file(meta.id)
            if not jf.exists():
                continue
            try:
                d = json.loads(jf.read_text())
            except Exception:  # noqa: BLE001
                continue
            if d.get("status") not in ("running", "queued", "interrupted"):
                continue
            inputs = [Path(p) for p in d.get("inputs", []) if Path(p).exists()]
            if inputs:
                log.info("resuming interrupted reconstruction for space %s", meta.id)
                await self.submit(meta.id, inputs, preset=d.get("preset", "fast"))
            else:
                d["status"] = "error"
                d["error"] = "interrupted — please re-upload and try again"
                jf.write_text(json.dumps(d))


def _friendly(err: str) -> str:
    low = err.lower()
    if "could be aligned" in low or "couldn't solve camera" in low:
        return ("Couldn't line up the video — film slowly and steadily, panning "
                "smoothly and covering each area twice with good lighting, then try again.")
    if "usable frames" in low or "too short" in low:
        return "Video too short — record a longer, slower walkthrough."
    return ("Reconstruction failed. " + err.splitlines()[-1][:160]) if err else "Reconstruction failed."
