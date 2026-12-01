#!/usr/bin/env bash
# Run the whole app locally with one command: web + API + ingestion worker.
# The pages and the JSON API share one FastAPI process, so there is only one
# server to open. Ctrl+C stops everything. Usage: ./dev.sh
set -uo pipefail

cd "$(dirname "$0")"

VENV_DIR="${VENV_DIR:-.venv}"
if [[ -x "$VENV_DIR/bin/python" ]]; then
  PYTHON=("$VENV_DIR/bin/python")
  UVICORN=("$VENV_DIR/bin/uvicorn")
else
  PYTHON=(python3)
  UVICORN=(python3 -m uvicorn)
fi

API_HOST="${API_HOST:-127.0.0.1}"
API_PORT="${API_PORT:-8000}"

# Refuse to start on top of something that is already listening.
if command -v ss >/dev/null 2>&1 && ss -ltn "sport = :$API_PORT" 2>/dev/null | grep -q LISTEN; then
  echo "Port $API_PORT is already in use. Stop that process first." >&2
  exit 1
fi

WORKER_PIDFILE="$(mktemp)"
STAMP="$(mktemp)"
API_PID=""
WATCHER_PID=""

cleanup() {
  trap - EXIT INT TERM
  echo
  echo "Shutting down..."
  [[ -n "$WATCHER_PID" ]] && kill "$WATCHER_PID" 2>/dev/null
  [[ -n "$API_PID" ]] && kill "$API_PID" 2>/dev/null
  worker_pid="$(cat "$WORKER_PIDFILE" 2>/dev/null || true)"
  [[ -n "$worker_pid" ]] && kill "$worker_pid" 2>/dev/null
  wait 2>/dev/null
  rm -f "$WORKER_PIDFILE" "$STAMP"
  echo "All services stopped."
}
trap cleanup EXIT INT TERM

start_worker() {
  "${PYTHON[@]}" -m backend.worker > >(sed -u "s/^/[worker] /") 2>&1 &
  echo "$!" > "$WORKER_PIDFILE"
}

# uvicorn reloads the API on backend/ and web/ changes; the worker is a plain
# process, so it needs its own watcher.
watch_backend() {
  touch "$STAMP"
  while true; do
    sleep 2
    if find backend web -name '*.py' -newer "$STAMP" -print -quit | grep -q .; then
      touch "$STAMP"
      echo "[dev] backend change detected - restarting worker"
      kill "$(cat "$WORKER_PIDFILE")" 2>/dev/null
      sleep 1
      start_worker
    fi
  done
}

echo "Starting web  -> http://$API_HOST:$API_PORT"
echo "Applying database schema updates..."
"${PYTHON[@]}" -m backend.init_db || exit 1
"${UVICORN[@]}" backend.main:app --host "$API_HOST" --port "$API_PORT" \
  --reload --reload-dir backend --reload-dir web > >(sed -u "s/^/[api] /") 2>&1 &
API_PID=$!

echo "Starting worker   -> ingestion jobs (restarts on backend changes)"
start_worker

watch_backend &
WATCHER_PID=$!

echo "Press Ctrl+C to stop everything."
echo

# Stop everything if the API dies (worker restarts are expected).
while kill -0 "$API_PID" 2>/dev/null; do
  sleep 1
done
echo "API exited; stopping the others." >&2
exit 1
