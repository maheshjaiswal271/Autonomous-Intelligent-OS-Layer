#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════
# AIOL Setup Script — Autonomous Intelligent Operating Layer
# Zero-cost installation on Ubuntu/Debian/Fedora
# Run as root: sudo bash setup.sh
# ═══════════════════════════════════════════════════════════════════

set -e
AIOL_DIR="/opt/aiol"
AIOL_USER="aiol"
AIOL_DATA="/var/lib/aiol"
AIOL_LOG="/var/log/aiol"

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; CYAN='\033[0;36m'; BOLD='\033[1m'; NC='\033[0m'

banner() {
  echo -e "${CYAN}"
  echo "╔═══════════════════════════════════════════════════╗"
  echo "║     AIOL — Autonomous Intelligent OS Layer       ║"
  echo "║            Zero-Cost Setup Script                ║"
  echo "╚═══════════════════════════════════════════════════╝"
  echo -e "${NC}"
}

info()    { echo -e "${BLUE}[INFO]${NC} $1"; }
success() { echo -e "${GREEN}[OK]${NC} $1"; }
warn()    { echo -e "${YELLOW}[WARN]${NC} $1"; }
error()   { echo -e "${RED}[ERROR]${NC} $1"; exit 1; }
step()    { echo -e "\n${BOLD}${CYAN}▶ $1${NC}"; }

# ── 0. Root check ────────────────────────────────────────────────────────────
banner
[ "$EUID" -ne 0 ] && error "Please run as root: sudo bash setup.sh"

# ── 1. Detect OS ─────────────────────────────────────────────────────────────
step "Detecting OS"
if [ -f /etc/os-release ]; then
  . /etc/os-release
  OS=$ID
  info "Detected: $PRETTY_NAME"
else
  error "Cannot detect OS"
fi

# ── 2. Install system dependencies ───────────────────────────────────────────
step "Installing system dependencies"
case $OS in
  ubuntu|debian)
    apt-get update -qq
    apt-get install -y python3 python3-pip python3-venv \
      python3-dev build-essential git curl \
      libssl-dev libffi-dev pkg-config \
      linux-headers-$(uname -r) bpfcc-tools
    ;;
  fedora|rhel|centos|rocky|almalinux)
    dnf install -y python3 python3-pip python3-venv \
      python3-devel gcc gcc-c++ git curl \
      openssl-devel libffi-devel
    ;;
  arch|manjaro)
    pacman -Sy --noconfirm python python-pip git curl
    ;;
  *)
    warn "Unknown OS: $OS. Trying apt-get..."
    apt-get install -y python3 python3-pip python3-venv || true
    ;;
esac
success "System dependencies installed"

# ── 3. Create AIOL user & directories ────────────────────────────────────────
step "Creating AIOL user and directories"
id -u $AIOL_USER &>/dev/null || useradd --system --no-create-home \
  --shell /bin/false --comment "AIOL Service Account" $AIOL_USER
success "User '$AIOL_USER' ready"

mkdir -p $AIOL_DIR $AIOL_DATA $AIOL_LOG
chown -R $AIOL_USER:$AIOL_USER $AIOL_DATA $AIOL_LOG

# ── 4. Copy project files ────────────────────────────────────────────────────
step "Installing AIOL to $AIOL_DIR"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "$SCRIPT_DIR" != "$AIOL_DIR" ]; then
  cp -r "$SCRIPT_DIR"/. "$AIOL_DIR/"
fi

mkdir -p $AIOL_DIR/data $AIOL_DIR/ai_engine/model_store
chown -R $AIOL_USER:$AIOL_USER $AIOL_DIR
chmod +x $AIOL_DIR/setup.sh
success "Files installed to $AIOL_DIR"

# ── 5. Create Python virtual environment ─────────────────────────────────────
step "Setting up Python virtual environment"
python3 -m venv $AIOL_DIR/venv
source $AIOL_DIR/venv/bin/activate

info "Upgrading pip..."
pip install --upgrade pip -q

info "Installing Python dependencies (this takes a few minutes)..."
pip install -r $AIOL_DIR/requirements.txt -q
success "Python environment ready"

# ── 6. Install systemd services ──────────────────────────────────────────────
step "Installing systemd services"
for f in $AIOL_DIR/systemd/*.service $AIOL_DIR/systemd/*.target; do
  cp "$f" /etc/systemd/system/
  info "Installed: $(basename $f)"
done

systemctl daemon-reload
success "Systemd services registered"

# ── 7. Enable and start services ─────────────────────────────────────────────
step "Enabling AIOL services"
systemctl enable aiol.target
systemctl enable aiol-telemetry.service
systemctl enable aiol-ai-engine.service
systemctl enable aiol-decision-engine.service
systemctl enable aiol-self-heal.service
systemctl enable aiol-security-guard.service
systemctl enable aiol-update-intel.service
systemctl enable aiol-dashboard.service
success "All services enabled"

# ── 8. Initialize database ────────────────────────────────────────────────────
step "Initializing database"
sudo -u $AIOL_USER $AIOL_DIR/venv/bin/python -c "
import asyncio, sys
sys.path.insert(0, '$AIOL_DIR')
from shared.database import init_db
asyncio.run(init_db())
print('Database initialized')
"
success "Database ready at $AIOL_DATA/aiol.db"

# ── 9. Start services ────────────────────────────────────────────────────────
step "Starting AIOL"
systemctl start aiol-telemetry.service
sleep 2
systemctl start aiol-ai-engine.service
sleep 1
systemctl start aiol-decision-engine.service
sleep 1
systemctl start aiol-self-heal.service
systemctl start aiol-security-guard.service
systemctl start aiol-update-intel.service
sleep 1
systemctl start aiol-dashboard.service

# ── 10. Verify ───────────────────────────────────────────────────────────────
step "Verifying installation"
sleep 3
ALL_OK=true
for svc in aiol-telemetry aiol-ai-engine aiol-decision-engine aiol-self-heal aiol-security-guard aiol-update-intel aiol-dashboard; do
  if systemctl is-active --quiet $svc; then
    success "$svc: RUNNING"
  else
    warn "$svc: NOT RUNNING (check: journalctl -u $svc)"
    ALL_OK=false
  fi
done

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "${GREEN}${BOLD}═══════════════════════════════════════════════════${NC}"
echo -e "${GREEN}${BOLD}  AIOL Installation Complete!${NC}"
echo -e "${GREEN}${BOLD}═══════════════════════════════════════════════════${NC}"
echo ""
echo -e "  Dashboard:    ${CYAN}http://localhost:8080${NC}"
echo -e "  Telemetry:    ${CYAN}http://localhost:8001/snapshot${NC}"
echo -e "  AI Engine:    ${CYAN}http://localhost:8002/health${NC}"
echo ""
echo -e "  Logs:         ${YELLOW}journalctl -u aiol-telemetry -f${NC}"
echo -e "  All logs:     ${YELLOW}journalctl -t aiol-telemetry -t aiol-ai-engine -f${NC}"
echo ""
echo -e "  Stop all:     ${YELLOW}systemctl stop aiol.target${NC}"
echo -e "  Start all:    ${YELLOW}systemctl start aiol.target${NC}"
echo -e "  Status:       ${YELLOW}systemctl status aiol.target${NC}"
echo ""
if $ALL_OK; then
  echo -e "${GREEN}  All services running. AIOL is now governing your system.${NC}"
else
  echo -e "${YELLOW}  Some services failed. Run: journalctl -u aiol-<name> -n 50${NC}"
fi
echo ""
