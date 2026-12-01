#!/usr/bin/env bash
# Production launcher for the single Render web service.
# Pages and the JSON API are served by one uvicorn process on $PORT.
set -Eeuo pipefail

cd "$(dirname "$0")"

API_HOST="${API_HOST:-0.0.0.0}"
API_PORT="${PORT:-8000}"

cleanup() {
  trap - EXIT INT TERM
  [[ -n "${WORKER_PID:-}" ]] && kill "$WORKER_PID" 2>/dev/null || true
  [[ -n "${API_PID:-}" ]] && kill "$API_PID" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

python -m backend.init_db

python -m uvicorn backend.main:app --host "$API_HOST" --port "$API_PORT" &
API_PID=$!
python -m backend.worker &
WORKER_PID=$!

wait -n "$API_PID" "$WORKER_PID"
exit 1
