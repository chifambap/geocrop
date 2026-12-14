#!/usr/bin/env bash
# Start both backend (Django) and frontend (serve) for local development.
# Usage: ./start.sh

set -e

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend/app"
VENV_PYTHON="$BACKEND_DIR/venv/bin/python"

BACKEND_PORT=8001
FRONTEND_PORT=5173

# Kill any process already using a given port
free_port() {
    local port=$1
    local pid
    pid=$(lsof -ti tcp:"$port" 2>/dev/null || true)
    if [ -n "$pid" ]; then
        echo "Port $port in use (PID $pid) — killing..."
        kill -9 $pid 2>/dev/null || true
        sleep 0.5
    fi
}

cleanup() {
    echo ""
    echo "Shutting down..."
    kill "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true
    wait "$BACKEND_PID" "$FRONTEND_PID" 2>/dev/null || true
    echo "Stopped."
}
trap cleanup EXIT INT TERM

# --- Backend ---
if [ ! -f "$VENV_PYTHON" ]; then
    echo "Error: Python venv not found at $VENV_PYTHON"
    exit 1
fi

free_port "$BACKEND_PORT"
free_port "$FRONTEND_PORT"

echo "Starting backend on port $BACKEND_PORT..."
"$VENV_PYTHON" "$BACKEND_DIR/manage.py" runserver "0.0.0.0:$BACKEND_PORT" &
BACKEND_PID=$!

# --- Frontend ---
echo "Starting frontend on port $FRONTEND_PORT..."
npx serve -l "$FRONTEND_PORT" "$FRONTEND_DIR" &
FRONTEND_PID=$!

echo ""
echo "Backend:  http://localhost:$BACKEND_PORT"
echo "Frontend: http://localhost:$FRONTEND_PORT"
echo "Press Ctrl+C to stop both."
echo ""

wait
