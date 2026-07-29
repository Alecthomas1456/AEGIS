"""Local Apple-Silicon reconstruction: video/photos -> Gaussian splat.

Pipeline (all open-source, runs on an M-series Mac, no NVIDIA/CUDA):

    video(s) --ffmpeg fps--> frames --COLMAP (sequential)--> poses
        --Brush (Metal)--> scene.ply

Design notes that matter for reliability:
- Subprocess output is **streamed to a per-job log file** and parsed line by
  line. We never use capture_output=True — that buffers unbounded output in the
  parent process and ballooned RAM to 20GB+ on long COLMAP/Brush runs (which
  then tripped the memory watchdog and killed the job).
- COLMAP uses the **sequential** matcher (video frames are time-ordered) instead
  of exhaustive O(n²) matching, and frames are capped + downscaled — turning
  hour-long solves into minutes.
- Speed presets (fast/balanced/high) trade fidelity for time.
"""
from __future__ import annotations

import logging
import os
import re
import select
import shutil
import subprocess
from collections import deque
from pathlib import Path
from typing import Callable

from .base import have

log = logging.getLogger("aegis.recon.local")

_VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
_IMG_EXT = {".jpg", ".jpeg", ".png"}

# stage, global-pct, message
ProgressFn = Callable[[str, int, str], None]

# Speed/quality presets. Defaults to "fast" so first runs finish in minutes.
# Tuned on real handheld home walkthroughs: DENSE temporal sampling + sequential
# matching is what makes fast/shaky phone video reconstruct (small motion between
# consecutive frames = matchable). Frame counts are high on purpose.
PRESETS = {
    "fast":     {"fps": 2.0, "max_frames": 300, "max_image_size": 1280, "iters": 4000,  "overlap": 10},
    "balanced": {"fps": 2.5, "max_frames": 500, "max_image_size": 1280, "iters": 12000, "overlap": 12},
    "high":     {"fps": 3.0, "max_frames": 700, "max_image_size": 1600, "iters": 30000, "overlap": 15},
}


class LocalReconBackend:
    name = "local"

    def __init__(self) -> None:
        self.engine = os.environ.get("RECON_ENGINE", "auto").lower()

    def _trainer(self) -> str | None:
        brush = "brush-cli" if have("brush-cli") else ("brush" if have("brush") else None)
        if self.engine == "brush":
            return brush
        if self.engine == "opensplat":
            return "opensplat" if have("opensplat") else None
        return brush or ("opensplat" if have("opensplat") else None)

    def available(self) -> tuple[bool, str]:
        if not have("ffmpeg"):
            return False, "ffmpeg not found — `brew install ffmpeg`"
        trainer = self._trainer()
        if trainer is None:
            return (
                False,
                "no splat trainer found — install Brush or OpenSplat "
                "(see ./setup.sh --recon), or import a .ply instead",
            )
        if not (have("colmap") or have("glomap")):
            return False, "COLMAP/GLOMAP not found — `brew install colmap`"
        return True, f"local reconstruction ready (engine: {trainer})"

    # --- pipeline -----------------------------------------------------------
    def run(
        self,
        inputs: list[Path],
        out_ply: Path,
        work_dir: Path,
        progress: ProgressFn,
        preset: str = "fast",
        should_cancel=None,
    ) -> None:
        ok, msg = self.available()
        if not ok:
            raise RuntimeError(msg)
        self._should_cancel = should_cancel or (lambda: False)
        if self._should_cancel():
            raise RuntimeError("cancelled")
        self.warning = ""          # set to a note when the result is partial
        self._sfm_reg = self._sfm_total = 0
        cfg = PRESETS.get(preset, PRESETS["fast"])
        work_dir.mkdir(parents=True, exist_ok=True)
        log_path = work_dir / "recon.log"
        frames_dir = work_dir / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)

        progress("frames", 4, "extracting frames from video")
        n = self._extract_frames(inputs, frames_dir, cfg, log_path, progress)
        if n < 8:
            raise RuntimeError(
                f"only {n} usable frames — record a longer, steadier walkthrough"
            )
        progress("frames", 22, f"{n} frames ready")

        progress("sfm", 24, "solving camera positions")
        sparse = self._run_sfm(frames_dir, work_dir, cfg, log_path, progress)
        progress("sfm", 58, "camera positions solved")

        progress("train", 60, "training 3D Gaussian splat")
        self._train(frames_dir, sparse, out_ply, work_dir, cfg, log_path, progress)
        if not out_ply.exists():
            raise RuntimeError("trainer produced no output — see recon.log")
        # Flag a partial result so the UI can say "rescan for a full home".
        reg, tot = self._sfm_reg, self._sfm_total
        if tot and reg / tot < 0.55:
            self.warning = (
                f"Partial scan — only {reg} of {tot} frames lined up, so this "
                f"home may be incomplete. For full coverage, re-film walking "
                f"slowly through each room with overlap."
            )
        progress("finalize", 96, "finalizing home")

    # --- steps --------------------------------------------------------------
    def _probe_duration(self, p: Path) -> float:
        try:
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "csv=p=0", str(p)],
                capture_output=True, text=True, timeout=30,
            )
            return float(out.stdout.strip() or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0

    def _extract_frames(self, inputs, frames_dir, cfg, log_path, progress) -> int:
        """Extract evenly-spaced frames that hit ~max_frames *directly* by
        picking the fps from each video's duration — NOT by extracting dense and
        dropping every Nth (which thins the frame-to-frame overlap COLMAP needs
        to line cameras up, and was producing near-empty reconstructions)."""
        videos = [p for p in inputs if p.suffix.lower() in _VIDEO_EXT]
        images = [p for p in inputs if p.suffix.lower() in _IMG_EXT]
        total_dur = sum(self._probe_duration(p) for p in videos) or 1.0
        cap_for_video = max(1, int(cfg["max_frames"]) - len(images))
        # fps that yields ~cap frames across all video, clamped to sane bounds.
        fps = cap_for_video / total_dur
        fps = max(0.5, min(float(cfg["fps"]), fps if fps > 0 else float(cfg["fps"])))

        idx = 0
        for p in images:
            idx += 1
            shutil.copy(p, frames_dir / f"{idx:05d}{p.suffix.lower()}")
        for vi, p in enumerate(videos):
            pattern = str(frames_dir / f"v{vi:02d}_%05d.jpg")
            vf = f"fps={fps:.4f},scale='min({cfg['max_image_size']},iw)':-2"

            def _ff(line: str, _p=p):
                m = re.search(r"frame=\s*(\d+)", line)
                if m:
                    progress("frames", min(20, 4 + int(m.group(1)) // 12), "extracting frames")

            self._run_logged(
                ["ffmpeg", "-y", "-i", str(p), "-vf", vf, "-qscale:v", "3", pattern],
                log_path, _ff,
            )
        frames = [f for f in frames_dir.iterdir() if f.suffix.lower() in _IMG_EXT]
        return len(frames)

    def _run_sfm(self, frames_dir, work_dir, cfg, log_path, progress) -> Path:
        db = work_dir / "colmap.db"
        sparse = work_dir / "sparse"
        sparse.mkdir(parents=True, exist_ok=True)

        def _feat(line: str):
            m = re.search(r"Processed file \[(\d+)/(\d+)\]", line)
            if m:
                a, b = int(m.group(1)), max(1, int(m.group(2)))
                progress("sfm", 24 + int(10 * a / b), "extracting features")

        # COLMAP 4.x renamed the option group to FeatureExtraction. Force CPU
        # SIFT (use_gpu 0): the Homebrew build is "without CUDA" and its OpenGL
        # SiftGPU needs a display the backend subprocess may not have — CPU SIFT
        # is deterministic and fast enough on the M-series for capped frames.
        self._run_logged(
            ["colmap", "feature_extractor", "--database_path", str(db),
             "--image_path", str(frames_dir),
             "--ImageReader.single_camera", "1",
             "--FeatureExtraction.use_gpu", "0",
             "--FeatureExtraction.max_image_size", str(cfg["max_image_size"])],
            log_path, _feat,
        )
        progress("sfm", 36, "matching frames")
        # Sequential matching with a generous overlap + LENIENT ratios is the
        # winning recipe for dense handheld video: it matches each frame to its
        # temporal neighbours (where the real overlap is) and tolerates the
        # weaker matches that fast motion / blur produce.
        self._run_logged(
            ["colmap", "sequential_matcher", "--database_path", str(db),
             "--FeatureMatching.use_gpu", "0",
             "--SequentialMatching.overlap", str(cfg.get("overlap", 12)),
             "--SequentialMatching.quadratic_overlap", "0",
             "--SiftMatching.max_ratio", "0.9",
             "--SiftMatching.max_distance", "0.9",
             "--TwoViewGeometry.min_num_inliers", "8"],
            log_path, None,
        )
        progress("sfm", 46, "reconstructing camera path")

        def _map(line: str):
            m = re.search(r"Registering image #(\d+)", line)
            if m:
                progress("sfm", min(57, 46 + int(m.group(1)) // 8), "placing cameras")

        # Relaxed mapper thresholds: home video has motion blur + low texture, so
        # loosen the inlier requirements to register more frames (COLMAP defaults
        # are tuned for clean photo sets). glomap doesn't take these, so only
        # pass them to COLMAP's mapper.
        if have("glomap"):
            mapper_cmd = ["glomap", "mapper", "--database_path", str(db),
                          "--image_path", str(frames_dir), "--output_path", str(sparse)]
        else:
            # Lenient init/registration so weak handheld footage still maps.
            mapper_cmd = ["colmap", "mapper", "--database_path", str(db),
                          "--image_path", str(frames_dir), "--output_path", str(sparse),
                          "--Mapper.init_min_num_inliers", "15",
                          "--Mapper.abs_pose_min_num_inliers", "8",
                          "--Mapper.min_num_matches", "6",
                          "--Mapper.init_max_error", "8",
                          "--Mapper.filter_max_reproj_error", "8",
                          "--Mapper.init_max_reg_trials", "6",
                          "--Mapper.max_reg_trials", "6"]
        # The mapper can exit non-zero / throw when it can't build any model from
        # weak footage. Treat that as the same friendly "couldn't line up" error
        # rather than leaking a C++ stack trace.
        try:
            self._run_logged(mapper_cmd, log_path, _map)
        except subprocess.CalledProcessError:
            pass
        # COLMAP splits weak footage into several disconnected sub-models
        # (sparse/0, sparse/1, ...). The FIRST one is often tiny — pick the model
        # with the MOST registered images. (This was the bug that made good
        # walkthroughs look like failures: we always used sparse/0.)
        n = sum(1 for f in frames_dir.iterdir() if f.suffix.lower() in _IMG_EXT)
        model, reg = self._best_model(sparse)
        if model is None:
            raise RuntimeError(
                "couldn't solve camera positions — the footage likely moved too "
                "fast or lacked overlap. Re-film slowly, panning smoothly and "
                "covering each area twice with good lighting."
            )
        if reg < 3:
            raise RuntimeError(
                f"only {reg}/{n} frames could be aligned — the video moved too "
                f"fast or had low overlap/lighting. Re-film slowly, panning "
                f"smoothly and covering each area twice."
            )
        self._sfm_reg, self._sfm_total = reg, n
        log.info("SfM picked model %s with %d/%d frames", model.name, reg, n)
        return model

    def _best_model(self, sparse: Path):
        """Return (model_dir, registered_count) for the largest COLMAP sub-model,
        or (None, 0) if none built."""
        best, best_n = None, -1
        if not sparse.is_dir():
            return None, 0
        for d in sorted(sparse.iterdir()):
            if not d.is_dir():
                continue
            if not (d / "cameras.bin").exists() and not (d / "cameras.txt").exists():
                continue
            reg = self._registered_count(d)
            if reg > best_n:
                best, best_n = d, reg
        return best, max(best_n, 0)

    def _registered_count(self, model: Path) -> int:
        try:
            out = subprocess.run(
                ["colmap", "model_analyzer", "--path", str(model)],
                capture_output=True, text=True, timeout=60,
            )
            m = re.search(r"Registered images:\s*(\d+)", out.stdout + out.stderr)
            return int(m.group(1)) if m else 0
        except Exception:  # noqa: BLE001
            return 0

    def _train(self, frames_dir, sparse, out_ply, work_dir, cfg, log_path, progress) -> None:
        trainer = self._trainer()
        dataset = work_dir / "dataset"
        (dataset / "images").mkdir(parents=True, exist_ok=True)
        for img in frames_dir.iterdir():
            if img.suffix.lower() in _IMG_EXT:
                shutil.copy(img, dataset / "images" / img.name)
        dst_sparse = dataset / "sparse" / "0"
        dst_sparse.mkdir(parents=True, exist_ok=True)
        for f in sparse.iterdir():
            shutil.copy(f, dst_sparse / f.name)

        iters = int(os.environ.get("RECON_TRAIN_ITERS", cfg["iters"]))

        if trainer in ("brush-cli", "brush"):
            export_dir = work_dir / "export"
            export_dir.mkdir(parents=True, exist_ok=True)

            def _brush(line: str):
                m = re.search(r"(\d+)\s*/\s*(\d+)", line)
                if m:
                    a, b = int(m.group(1)), max(1, int(m.group(2)))
                    if b >= iters * 0.5:  # the steps bar
                        progress("train", 60 + int(34 * a / b), "training splat")

            self._run_logged(
                [trainer, str(dataset),
                 "--total-train-iters", str(iters),
                 "--export-every", str(iters),
                 "--export-path", str(export_dir),
                 "--export-name", "scene.ply"],
                log_path, _brush,
            )
            produced = export_dir / "scene.ply"
            if produced.exists() and produced.resolve() != out_ply.resolve():
                shutil.copy(produced, out_ply)
        elif trainer == "opensplat":
            self._run_logged(
                ["opensplat", str(dataset), "-n", str(iters), "-o", str(out_ply)],
                log_path, None,
            )
        else:
            raise RuntimeError("no splat trainer available")

    # --- streamed subprocess runner ----------------------------------------
    def _run_logged(self, cmd: list[str], log_path: Path, parser) -> None:
        """Run a subprocess, streaming stdout+stderr to ``log_path`` one line at
        a time (bounded memory) and feeding each line to ``parser`` for progress.

        Uses select() with a short timeout so the loop wakes ~2x/sec to poll the
        cancel flag EVEN WHEN the subprocess is silent (Brush emits nothing in
        headless mode) — a plain blocking read would never notice a cancel during
        the long quiet training phase. Raises RuntimeError("cancelled") on cancel
        and CalledProcessError (with the log tail) on non-zero exit."""
        tail: deque[str] = deque(maxlen=40)
        cancel = getattr(self, "_should_cancel", None) or (lambda: False)
        with open(log_path, "a", buffering=1) as lf:
            lf.write(f"\n$ {' '.join(cmd)}\n")
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
            )
            assert proc.stdout is not None
            self._active_proc = proc
            fd = proc.stdout.fileno()
            buf = b""

            def _emit_line(raw: bytes):
                line = raw.decode(errors="replace").strip()
                if not line:
                    return
                tail.append(line)
                lf.write(line + "\n")
                if parser is not None:
                    try:
                        parser(line)
                    except Exception:  # noqa: BLE001
                        pass

            try:
                while True:
                    if cancel():
                        proc.kill(); proc.wait()
                        raise RuntimeError("cancelled")
                    r, _, _ = select.select([fd], [], [], 0.4)
                    if r:
                        chunk = os.read(fd, 65536)
                        if not chunk:  # EOF
                            if proc.poll() is not None:
                                break
                        else:
                            buf += chunk
                            while True:
                                idx = min([i for i in (buf.find(b"\n"), buf.find(b"\r")) if i >= 0], default=-1)
                                if idx < 0:
                                    break
                                _emit_line(buf[:idx])
                                buf = buf[idx + 1:]
                    elif proc.poll() is not None:
                        break
                if buf:
                    _emit_line(buf)
                rc = proc.wait()
            finally:
                self._active_proc = None
        if rc != 0:
            raise subprocess.CalledProcessError(
                rc, cmd, output="\n".join(tail).encode(errors="replace")
            )
