# ═══════════════════════════════════════════════════════════
# AIOL Windows Dev Launcher
# Starts all 7 services in separate terminal windows.
# Run from PowerShell: .\start_windows.ps1
# ═══════════════════════════════════════════════════════════

$AIOL_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $AIOL_DIR

Write-Host ""
Write-Host "╔═══════════════════════════════════════════════╗" -ForegroundColor Cyan
Write-Host "║     AIOL — Windows Development Mode           ║" -ForegroundColor Cyan
Write-Host "╚═══════════════════════════════════════════════╝" -ForegroundColor Cyan
Write-Host ""

# ── Check Python ─────────────────────────────────────────────
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "[ERROR] Python not found. Install from https://python.org" -ForegroundColor Red
    exit 1
}
$pyver = python --version
Write-Host "[OK] $pyver found" -ForegroundColor Green

# ── Create venv if missing ────────────────────────────────────
if (-not (Test-Path "$AIOL_DIR\venv")) {
    Write-Host "[...] Creating virtual environment..." -ForegroundColor Yellow
    python -m venv venv
}

# ── Install dependencies if needed ───────────────────────────
$pip = "$AIOL_DIR\venv\Scripts\pip.exe"
$python = "$AIOL_DIR\venv\Scripts\python.exe"

if (-not (& $pip show fastapi 2>$null | Select-String "Name")) {
    Write-Host "[...] Installing dependencies (first run — takes 2-5 min)..." -ForegroundColor Yellow
    & $pip install -q -r "$AIOL_DIR\requirements.txt"
    Write-Host "[OK] Dependencies installed" -ForegroundColor Green
} else {
    Write-Host "[OK] Dependencies already installed" -ForegroundColor Green
}

# ── Create required directories ───────────────────────────────
New-Item -ItemType Directory -Force -Path "$AIOL_DIR\data"        | Out-Null
New-Item -ItemType Directory -Force -Path "$AIOL_DIR\logs"        | Out-Null
New-Item -ItemType Directory -Force -Path "$AIOL_DIR\ai_engine\model_store" | Out-Null

# ── Helper: open a new terminal window for a service ─────────
function Start-Service {
    param([string]$Name, [string]$Module, [int]$DelayMs = 1500)
    Write-Host "  Starting $Name..." -ForegroundColor White
    Start-Process powershell -ArgumentList `
        "-NoExit", `
        "-Command", `
        "Set-Location '$AIOL_DIR'; `$env:PYTHONPATH='$AIOL_DIR'; & '$python' -m $Module" `
        -WindowStyle Normal
    Start-Sleep -Milliseconds $DelayMs
}

# ── Start services in dependency order ───────────────────────
Write-Host ""
Write-Host "Starting services..." -ForegroundColor Cyan

Start-Service "Telemetry (port 8001)"           "telemetry.main"           2000
Start-Service "AI Engine (port 8002)"           "ai_engine.main"           2000
Start-Service "Decision Engine (port 8003)"     "decision_engine.main"     1500
Start-Service "Self-Heal (port 8004)"           "self_heal.main"           1000
Start-Service "Security Guard (port 8005)"      "security_guard.main"      1000
Start-Service "Update Intelligence (port 8006)" "update_intelligence.main" 1000
Start-Service "Dashboard (port 8080)"           "dashboard.api"            1500

Write-Host ""
Write-Host "═══════════════════════════════════════════════════" -ForegroundColor Green
Write-Host " All services starting in separate windows!" -ForegroundColor Green
Write-Host "═══════════════════════════════════════════════════" -ForegroundColor Green
Write-Host ""
Write-Host "  Dashboard: " -NoNewline
Write-Host "http://localhost:8080" -ForegroundColor Cyan
Write-Host ""
Write-Host "  Telemetry API: http://localhost:8001/snapshot"
Write-Host "  AI Engine:     http://localhost:8002/health"
Write-Host "  Decisions:     http://localhost:8003/decisions"
Write-Host ""
Write-Host "  To stop: close all AIOL terminal windows" -ForegroundColor Yellow
Write-Host ""

# Open dashboard in browser after a short wait
Start-Sleep -Seconds 4
Write-Host "Opening dashboard in browser..." -ForegroundColor Cyan
Start-Process "http://localhost:8080"
