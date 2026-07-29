#!/usr/bin/env bash
# AEGIS one-command launcher.
#   ./run.sh         → live mode: your webcam + face recognition + multi-person
#   ./run.sh mock    → demo mode: 4 synthetic cameras, no webcam needed
#   ./run.sh mcp     → run ONLY the MCP server on stdio (for an agent to attach)
#
# Starts the backend (FastAPI/uvicorn) and the frontend (Vite) together,
# waits for both, opens the UI, and shuts both down cleanly on Ctrl+C.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

MODE="${1:-live}"
PYTHON="$ROOT/.venv/bin/python"

BACKEND_PORT=8000
FRONTEND_PORT=5173

if [ ! -x "$PYTHON" ]; then
  echo "!! Python venv not found at .venv — run ./setup.sh first."
  exit 1
fi

# The MCP server is a separate, stateless process that talks to AEGIS over
# HTTP. An agent normally launches it itself via the config shown in the UI;
# this path is for checking it by hand.
if [ "$MODE" = "mcp" ]; then
  exec "$PYTHON" -m aegis_mcp
fi

# Guard against duelling copies: if a HEALTHY AEGIS is already running, do
# NOT stomp it (that was the "app keeps shutting down" gremlin — a second
# launch kill-9'd the first and they fought over the webcam). Point the user
# at the running instance and exit cleanly instead.
if curl -sf "http://127.0.0.1:$BACKEND_PORT/health" >/dev/null 2>&1; then
  echo "!! AEGIS is already running → http://localhost:$FRONTEND_PORT"
  echo "   (backend healthy on port $BACKEND_PORT) — not starting a second copy."
  echo "   To restart, stop that instance first (Ctrl+C in its terminal)."
  exit 0
fi

# Otherwise free any STALE port holders (a crashed/zombie process).
lsof -ti tcp:$BACKEND_PORT | xargs kill -9 2>/dev/null || true
lsof -ti tcp:$FRONTEND_PORT | xargs kill -9 2>/dev/null || true

# Backend supervisor: the ML libs (InsightFace / MediaPipe / ONNXRuntime)
# can occasionally segfault a long-running process. Instead of dying, we
# relaunch automatically so AEGIS keeps watching. Runs until the launcher
# itself is stopped.
run_backend() {
  # Bind to 0.0.0.0 (all interfaces) so the ESP32-S3 WiFi sensor nodes can reach
  # the CSI ingest endpoint over the LAN. The UI still loads on localhost; the
  # ingest WebSocket is token-gated. AEGIS_PORT is exported so the onboarding
  # wizard tells each board the right host:port to stream to.
  export AEGIS_PORT="$BACKEND_PORT"
  while [ "${STOPPING:-0}" != "1" ]; do
    if [ "$MODE" = "mock" ]; then
      AEGIS_MODE=mock "$PYTHON" -m uvicorn backend.main:app \
        --host 0.0.0.0 --port $BACKEND_PORT
    else
      AEGIS_MODE=live VISION_BACKEND=lite CAMERA_SOURCES=cv://0 \
        "$PYTHON" -m uvicorn backend.main:app \
        --host 0.0.0.0 --port $BACKEND_PORT
    fi
    code=$?
    [ "${STOPPING:-0}" = "1" ] && break
    echo ">>> backend exited (code $code) — restarting in 2s…"
    sleep 2
    lsof -ti tcp:$BACKEND_PORT | xargs kill -9 2>/dev/null || true
  done
}

if [ "$MODE" = "mock" ]; then
  echo ">>> AEGIS starting in MOCK mode (synthetic cameras)"
else
  echo ">>> AEGIS starting in LIVE mode (webcam cv://0 + face recognition)"
fi
run_backend &
BACKEND_PID=$!

# Always clean up both processes on exit / Ctrl+C.
cleanup() {
  STOPPING=1
  echo ""
  echo ">>> Shutting AEGIS down…"
  kill "$BACKEND_PID" "${FRONTEND_PID:-}" 2>/dev/null || true
  lsof -ti tcp:$BACKEND_PORT | xargs kill -9 2>/dev/null || true
  lsof -ti tcp:$FRONTEND_PORT | xargs kill -9 2>/dev/null || true
  wait 2>/dev/null || true
  exit 0
}
trap cleanup INT TERM

echo ">>> Starting UI…"
( cd "$ROOT/frontend" && npm run dev ) &
FRONTEND_PID=$!

# Wait for the backend health endpoint, then open the browser.
echo -n ">>> Waiting for backend"
for _ in $(seq 1 40); do
  if curl -sf "http://127.0.0.1:$BACKEND_PORT/health" >/dev/null 2>&1; then
    break
  fi
  echo -n "."
  sleep 0.5
done
echo ""

echo ""
echo ">>> AEGIS is up:"
echo "      UI:      http://localhost:$FRONTEND_PORT"
echo "      Backend: http://localhost:$BACKEND_PORT"
echo ""
echo "    To let an AI agent watch the house for you, open"
echo "    Settings -> Agent access in the UI and copy the connection block."
echo "    (Or run: $PYTHON -m aegis_mcp)"
echo ""
echo "    Press Ctrl+C to stop both."
echo ""
( sleep 2 && open "http://localhost:$FRONTEND_PORT" 2>/dev/null ) || true

# Block until either process exits (or Ctrl+C).
wait
