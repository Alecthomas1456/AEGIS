#!/usr/bin/env bash
# AEGIS setup - Mac Apple Silicon target, idempotent.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

# --recon also installs the local (Apple-Silicon/Metal) 3D reconstruction
# toolchain used to turn walkthrough video into a Gaussian splat. Optional —
# importing a finished .ply from a phone app works without it.
DO_RECON=0
for arg in "$@"; do
  case "$arg" in
    --recon) DO_RECON=1 ;;
  esac
done

echo ">>> AEGIS setup starting in $ROOT"

# 1. Python venv
if [ ! -d .venv ]; then
  echo ">>> Creating Python venv (.venv)"
  python3.11 -m venv .venv 2>/dev/null || python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install -U pip wheel setuptools

# 2. Core deps
echo ">>> Installing Python core requirements"
pip install -r requirements.txt

# 3. Vision stack (live mode). No torch: the detection + recognition path is
#    MediaPipe (EfficientDet, Pose) plus InsightFace on ONNX Runtime, which is
#    an order of magnitude lighter and is what actually runs.
echo ">>> Installing the vision stack (mediapipe + insightface + onnxruntime)"
echo "    (skip with AEGIS_SKIP_ML=1)"
if [ "${AEGIS_SKIP_ML:-0}" != "1" ]; then
  pip install mediapipe || echo "WARN: mediapipe install failed - person detection disabled"
  pip install insightface onnxruntime || echo "WARN: insightface install failed - face recognition disabled"
fi

# 3b. Optional: local speech transcription. Off by default because it pulls
#     PyAV, whose bundled ffmpeg libraries clash with OpenCV's on macOS. Enable
#     it in Settings only if you want AEGIS to hear as well as see.
if [ "${AEGIS_WITH_AUDIO:-0}" = "1" ]; then
  echo ">>> Installing local speech transcription (faster-whisper)"
  pip install faster-whisper || echo "WARN: faster-whisper install failed - audio stays off"
fi

# 4. Model weights
#    Nothing to fetch here. The detection/recognition models (MediaPipe
#    EfficientDet-Lite0, MediaPipe PoseLandmarker, InsightFace buffalo_l) are
#    downloaded on first use into data/models/ and ~/.insightface/. The old
#    setup_models.py (SAM2 / Depth-Anything-V2 / ByteTrack) went away with the
#    torch backend it served.

# 5. .env
if [ ! -f .env ]; then
  cp .env.example .env
  echo ">>> Created .env from .env.example"
fi

# 6. Frontend
if [ -d frontend ]; then
  echo ">>> Installing frontend deps"
  (cd frontend && npm install)
fi

# 7. Data dirs
mkdir -p data/known_persons data/watchlist data/captures data/evidence data/splat data/spaces

# 8. Local reconstruction toolchain (optional — `./setup.sh --recon`)
#    video/photos -> COLMAP/GLOMAP poses -> Brush (Metal) -> Gaussian splat.
if [ "$DO_RECON" = "1" ]; then
  echo ">>> Installing local reconstruction toolchain (Apple Silicon / Metal)"
  if command -v brew >/dev/null 2>&1; then
    brew install ffmpeg colmap glomap || echo "WARN: brew install of ffmpeg/colmap/glomap failed"
  else
    echo "WARN: Homebrew not found — install from https://brew.sh, then re-run with --recon"
  fi
  # Brush: Rust/wgpu Gaussian-splat trainer that runs natively on Metal.
  if ! command -v brush >/dev/null 2>&1; then
    if command -v cargo >/dev/null 2>&1; then
      echo ">>> Building Brush from source (cargo, this takes a while)…"
      cargo install --git https://github.com/ArthurBrussee/brush brush-app --bin brush \
        || echo "WARN: brush build failed — grab a prebuilt Mac binary from https://github.com/ArthurBrussee/brush and put it on PATH"
    else
      echo "NOTE: install Rust (https://rustup.rs) then:"
      echo "      cargo install --git https://github.com/ArthurBrussee/brush brush-app --bin brush"
      echo "      (or download a prebuilt Brush Mac binary and put it on PATH)"
    fi
  fi
  echo ">>> Reconstruction tool check:"
  for t in ffmpeg colmap glomap brush opensplat; do
    if command -v "$t" >/dev/null 2>&1; then echo "    ✓ $t"; else echo "    ✗ $t (missing)"; fi
  done
fi

echo ""
echo ">>> AEGIS setup complete."
echo ""
echo "Run backend:  source .venv/bin/activate && uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000"
echo "Run frontend: (cd frontend && npm run dev)"
echo ""
echo "Visit: http://localhost:5173"
echo ""
if [ "$DO_RECON" != "1" ]; then
  echo "Tip: build homes from video locally with the reconstruction toolchain:"
  echo "     ./setup.sh --recon"
  echo "     (importing a .ply scanned in a phone app works without it)"
fi
