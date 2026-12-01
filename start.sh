#!/usr/bin/env bash
# Production launcher for the single Render web service.
set -Eeuo pipefail

cd "$(dirname "$0")"

API_HOST="${API_HOST:-127.0.0.1}"
API_PORT="${API_PORT:-8001}"
UI_PORT="${PORT:-8501}"

cleanup() {
  trap - EXIT INT TERM
  [[ -n "${WORKER_PID:-}" ]] && kill "$WORKER_PID" 2>/dev/null || true
  [[ -n "${API_PID:-}" ]] && kill "$API_PID" 2>/dev/null || true
  [[ -n "${UI_PID:-}" ]] && kill "$UI_PID" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

python -m backend.init_db

python -m uvicorn backend.main:app --host "$API_HOST" --port "$API_PORT" &
API_PID=$!
python -m backend.worker &
WORKER_PID=$!

python -m streamlit run frontend/app.py \
  --server.address=0.0.0.0 \
  --server.port="$UI_PORT" \
  --server.runOnSave=false &
UI_PID=$!

wait -n "$API_PID" "$WORKER_PID" "$UI_PID"
exit 1
