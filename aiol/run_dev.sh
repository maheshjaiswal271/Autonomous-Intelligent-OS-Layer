#!/usr/bin/env bash
# ═══════════════════════════════════════════════════
# AIOL Development Runner — runs all services locally
# No root needed for dev mode (limited functionality)
# Usage: bash run_dev.sh
# ═══════════════════════════════════════════════════

AIOL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$AIOL_DIR"

# Create dev data directory
mkdir -p data ai_engine/model_store

# Detect activate path (Windows vs Linux)
if [ -f "venv/Scripts/activate" ]; then
  ACTIVATE="venv/Scripts/activate"
elif [ -f "venv/bin/activate" ]; then
  ACTIVATE="venv/bin/activate"
else
  ACTIVATE=""
fi

# Detect python command
PYTHON=$(command -v python3 2>/dev/null || command -v python 2>/dev/null)

# Check if venv exists; create if not
if [ ! -d "venv" ]; then
  echo "Creating virtual environment..."
  $PYTHON -m venv venv
  if [ -f "venv/Scripts/activate" ]; then
    source venv/Scripts/activate
  else
    source venv/bin/activate
  fi
  pip install -q -r requirements.txt
else
  source "$ACTIVATE"
fi

echo ""
echo "╔═══════════════════════════════════════════════╗"
echo "║        AIOL Development Mode                  ║"
echo "╚═══════════════════════════════════════════════╝"
echo ""

# Use temp dir that works on both Windows and Linux
PIDDIR="${TMPDIR:-/tmp}"

# Function to start a service in background
start_service() {
  local name=$1
  local module=$2
  echo "  Starting $name..."
  python -m $module &
  echo $! > "${PIDDIR}/aiol-${name}.pid"
  sleep 1
}

# Start all services with staggered start
start_service "telemetry"       "telemetry.service"
start_service "ai-engine"       "ai_engine.service"
start_service "decision-engine" "decision_engine.service"
start_service "self-heal"       "self_heal.service"
start_service "security-guard"  "security_guard.service"
start_service "update-intel"    "update_intelligence.service"
sleep 1
start_service "dashboard"       "dashboard.api"

echo ""
echo "All services started!"
echo ""
echo "  Dashboard: http://localhost:8080"
echo ""
echo "Press Ctrl+C to stop all services"
echo ""

# Wait and handle shutdown
cleanup() {
  echo ""
  echo "Stopping all AIOL services..."
  for pidfile in "${PIDDIR}"/aiol-*.pid; do
    [ -f "$pidfile" ] && kill $(cat "$pidfile") 2>/dev/null && rm "$pidfile"
  done
  echo "Done."
}
trap cleanup EXIT INT TERM

wait
