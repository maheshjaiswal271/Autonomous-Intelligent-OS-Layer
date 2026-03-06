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

# Check if venv exists; create if not
if [ ! -d "venv" ]; then
  echo "Creating virtual environment..."
  python3 -m venv venv
  source venv/bin/activate
  pip install -q -r requirements.txt
else
  source venv/bin/activate
fi

echo ""
echo "╔═══════════════════════════════════════════════╗"
echo "║        AIOL Development Mode                  ║"
echo "╚═══════════════════════════════════════════════╝"
echo ""

# Function to start a service in background
start_service() {
  local name=$1
  local module=$2
  echo "  Starting $name..."
  python -m $module &
  echo $! > /tmp/aiol-${name}.pid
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
  for pidfile in /tmp/aiol-*.pid; do
    [ -f "$pidfile" ] && kill $(cat "$pidfile") 2>/dev/null && rm "$pidfile"
  done
  echo "Done."
}
trap cleanup EXIT INT TERM

wait
