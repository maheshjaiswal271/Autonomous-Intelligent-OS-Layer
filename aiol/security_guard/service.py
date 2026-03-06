"""
AIOL Security Guard Service
Continuously monitors system behavior for security threats.
Behavioral detection — no signature database needed.

Monitors:
  - File system activity per process
  - Network connection patterns
  - Privilege escalation attempts
  - Fork bombs / runaway spawning

Runs as: aiol-security-guard.service
Port:     8005
"""
import sys
import asyncio
import time
from pathlib import Path
from typing import Dict, List

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from apscheduler.schedulers.asyncio import AsyncIOScheduler

sys.path.insert(0, str(Path(__file__).parent.parent))

from shared import config, database
from security_guard.detector import (
    FileChangeTracker, ProcessQuarantine,
    detect_ransomware_behavior, detect_privilege_escalation,
    detect_suspicious_network, detect_fork_bomb_pattern,
    file_entropy,
)

cfg = config.load_config()
PORT          = cfg["ports"]["security_guard"]
TELEMETRY_URL = f"http://127.0.0.1:{cfg['ports']['telemetry']}"
DECISION_URL  = f"http://127.0.0.1:{cfg['ports']['decision_engine']}"
SEC_CFG       = cfg["security_guard"]

ENTROPY_THRESH      = SEC_CFG["file_entropy_threshold"]
MASS_FILE_THRESH    = SEC_CFG["mass_file_change_threshold"]
AUTO_QUARANTINE     = SEC_CFG["auto_quarantine"]

# ── Singletons ────────────────────────────────────────────────────────────────
_file_tracker = FileChangeTracker(window_seconds=60)
_quarantine   = ProcessQuarantine()

# Track processes we've already alerted on (cooldown)
_alerted_pids: Dict[int, float] = {}   # pid → last alert timestamp
ALERT_COOLDOWN = 60  # seconds


async def should_alert(pid: int) -> bool:
    now = time.time()
    last = _alerted_pids.get(pid, 0)
    if now - last > ALERT_COOLDOWN:
        _alerted_pids[pid] = now
        return True
    return False


# ── Main Scan Loop ────────────────────────────────────────────────────────────
async def security_scan():
    """
    Full security scan. Runs every 10 seconds.
    Checks all running processes for suspicious behavior.
    """
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            proc_resp = await client.get(f"{TELEMETRY_URL}/processes")
            conn_resp = await client.get(f"{TELEMETRY_URL}/connections")

        processes   = proc_resp.json() if proc_resp.status_code == 200 else []
        connections = conn_resp.json() if conn_resp.status_code == 200 else []

    except Exception:
        return  # Services not ready yet

    # ── 1. Ransomware / Mass File Modification ─────────────────────────────
    # Scan high-CPU processes for file activity
    for proc in processes[:15]:
        pid  = proc.get("pid")
        name = proc.get("name", "unknown")

        # Sample file entropy for processes writing heavily
        if proc.get("cpu_percent", 0) > 30 or proc.get("mem_percent", 0) > 10:
            # Check open files for suspicious entropy
            try:
                import psutil
                p = psutil.Process(pid)
                for f in p.open_files()[:5]:
                    ent = file_entropy(f.path)
                    if ent > ENTROPY_THRESH:
                        _file_tracker.record_file_write(pid, f.path, ent)
            except Exception:
                pass

        file_stats = _file_tracker.get_process_stats(pid)
        if file_stats["files_per_minute"] > 0:
            score, reason = detect_ransomware_behavior(proc, file_stats)
            if score >= 0.75 and await should_alert(pid):
                event = {
                    "trigger": "ransomware_behavior",
                    "target": name,
                    "pid": pid,
                    "score": score,
                    "reason": reason,
                    "file_stats": file_stats,
                }
                await _handle_security_event(event, "critical",
                    f"Ransomware-like behavior: {name} (PID {pid}) score={score:.2f} [{reason}]")

    # ── 2. Privilege Escalation ────────────────────────────────────────────
    for proc in processes:
        pid  = proc.get("pid")
        name = proc.get("name", "unknown")
        score, reason = detect_privilege_escalation(proc, [])
        if score >= 0.6 and await should_alert(pid):
            event = {
                "trigger": "privilege_escalation",
                "target": name,
                "pid": pid,
                "score": score,
                "reason": reason,
            }
            await _handle_security_event(event, "high",
                f"Privilege escalation attempt: {name} (PID {pid}) [{reason}]")

    # ── 3. Suspicious Network ──────────────────────────────────────────────
    for proc in processes[:20]:
        pid  = proc.get("pid")
        name = proc.get("name", "unknown")
        score, reason = detect_suspicious_network(connections, pid)
        if score >= 0.5 and await should_alert(pid):
            event = {
                "trigger": "suspicious_network",
                "target": name,
                "pid": pid,
                "score": score,
                "reason": reason,
            }
            await _handle_security_event(event, "high",
                f"Suspicious network activity: {name} (PID {pid}) [{reason}]")

    # ── 4. Fork Bomb / Runaway Spawning ───────────────────────────────────
    score, reason = detect_fork_bomb_pattern(processes)
    if score >= 0.7:
        await _handle_security_event(
            {"trigger": "fork_bomb", "target": "system", "score": score},
            "critical", f"Fork bomb pattern detected: {reason}"
        )


async def _handle_security_event(event: Dict, severity: str, description: str):
    """Log, alert, optionally quarantine, and notify decision engine."""
    logger.warning(f"[SECURITY] {description}")

    # Store in security events table
    await database.insert_security_event({
        "severity":    severity,
        "event_type":  event["trigger"],
        "pid":         event.get("pid"),
        "name":        event.get("target"),
        "description": description,
        "action_taken": "quarantined" if AUTO_QUARANTINE and severity == "critical" else "alerted",
    })

    await database.insert_alert("security_guard", severity, description)

    # Auto-quarantine critical threats
    if AUTO_QUARANTINE and severity == "critical" and event.get("pid"):
        ok, msg = await _quarantine.quarantine(
            event["pid"], event.get("target", "?"), event["trigger"]
        )
        if ok:
            await database.insert_alert("security_guard", "critical",
                f"AUTO-QUARANTINED: {event.get('target')} (PID {event['pid']})")

    # Notify decision engine for rule evaluation
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(f"{DECISION_URL}/event", json=event)
    except Exception:
        pass


# ── API ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="AIOL Security Guard", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
async def health():
    return {"status": "running", "quarantined_count": len(_quarantine.list_quarantined())}


@app.get("/quarantine")
async def list_quarantine():
    return _quarantine.list_quarantined()


@app.post("/quarantine")
async def manual_quarantine(body: Dict):
    pid  = body.get("pid")
    name = body.get("target", "unknown")
    reason = body.get("reason", "manual")
    if not pid:
        return {"error": "pid required"}
    ok, msg = await _quarantine.quarantine(pid, name, reason)
    return {"success": ok, "message": msg}


@app.post("/quarantine/{pid}/release")
async def release_quarantine(pid: int):
    ok, msg = await _quarantine.release(pid)
    if ok:
        await database.insert_alert("security_guard", "info",
            f"Process PID {pid} released from quarantine by operator")
    return {"success": ok, "message": msg}


@app.get("/events")
async def security_events(limit: int = 50):
    import aiosqlite
    async with aiosqlite.connect(database._get_db_path()) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM security_events ORDER BY timestamp DESC LIMIT ?", (limit,)
        ) as c:
            rows = await c.fetchall()
            return [dict(r) for r in rows]


# ── Startup ───────────────────────────────────────────────────────────────────
@app.on_event("startup")
async def startup():
    logger.info("Security Guard starting up...")
    await database.init_db()

    scheduler = AsyncIOScheduler()
    scheduler.add_job(security_scan, "interval", seconds=10, id="security_scan")
    scheduler.start()

    logger.success(f"Security Guard running on port {PORT} (auto_quarantine={AUTO_QUARANTINE})")


if __name__ == "__main__":
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    uvicorn.run("security_guard.service:app", host="127.0.0.1", port=PORT, log_level="warning")
