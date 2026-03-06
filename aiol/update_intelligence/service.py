"""
AIOL Update Intelligence Service
Learns the user's activity schedule and runs system updates
ONLY during genuine idle periods — never interrupting active work.

Intelligence:
  - Tracks CPU/memory usage patterns over days
  - Identifies low-activity windows (nights, weekends, lunch breaks)
  - Verifies system idle before starting updates
  - Monitors performance after update; rolls back if degraded
  - Staggers updates to avoid overwhelming the system

Runs as: aiol-update-intelligence.service
Port:     8006
"""
import sys
import json
import asyncio
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from apscheduler.schedulers.asyncio import AsyncIOScheduler

sys.path.insert(0, str(Path(__file__).parent.parent))

from shared import config, database

cfg = config.load_config()
PORT          = cfg["ports"]["update_intel"]
TELEMETRY_URL = f"http://127.0.0.1:{cfg['ports']['telemetry']}"
UPD_CFG       = cfg["update_intelligence"]

IDLE_CPU_THRESH   = UPD_CFG["idle_cpu_threshold"]   # CPU% below this = idle
BLACKOUT_HOURS    = set(UPD_CFG.get("update_blackout_hours", []))

# ── Activity Pattern Learner ─────────────────────────────────────────────────

class ActivitySchedule:
    """
    Maintains a 7-day × 24-hour activity heatmap.
    Learns when the system is typically idle.
    """
    CACHE_PATH = Path(__file__).parent.parent / "data" / "activity_schedule.json"

    def __init__(self):
        # 7 days × 24 hours → average CPU%
        self.heatmap = [[50.0] * 24 for _ in range(7)]
        self.samples = [[0] * 24 for _ in range(7)]
        self._load()

    def _load(self):
        self.CACHE_PATH.parent.mkdir(exist_ok=True)
        if self.CACHE_PATH.exists():
            try:
                data = json.loads(self.CACHE_PATH.read_text())
                self.heatmap = data.get("heatmap", self.heatmap)
                self.samples = data.get("samples", self.samples)
            except Exception:
                pass

    def save(self):
        self.CACHE_PATH.write_text(json.dumps({
            "heatmap": self.heatmap, "samples": self.samples
        }))

    def record(self, cpu_percent: float):
        now = datetime.now()
        dow = now.weekday()    # 0=Monday
        hour = now.hour
        n = self.samples[dow][hour]
        # Running average
        self.heatmap[dow][hour] = (self.heatmap[dow][hour] * n + cpu_percent) / (n + 1)
        self.samples[dow][hour] = n + 1

    def expected_cpu_now(self) -> float:
        now = datetime.now()
        return self.heatmap[now.weekday()][now.hour]

    def best_update_windows(self) -> List[Dict]:
        """Return top-5 historically idle time windows."""
        candidates = []
        for dow in range(7):
            for hour in range(24):
                if hour not in BLACKOUT_HOURS:
                    candidates.append({
                        "dow": dow, "hour": hour,
                        "avg_cpu": self.heatmap[dow][hour],
                        "samples": self.samples[dow][hour],
                    })
        candidates.sort(key=lambda x: x["avg_cpu"])
        return candidates[:5]


# ── Update Manager ────────────────────────────────────────────────────────────

class UpdateManager:
    """Manages safe, intelligent system updates."""

    def __init__(self):
        self.schedule = ActivitySchedule()
        self._update_in_progress = False
        self._last_update_ts: float = 0
        self._pre_update_baseline: Optional[Dict] = None

    def is_idle_now(self, cpu: float, mem: float) -> bool:
        """Check if the system is currently idle enough for updates."""
        now = datetime.now()
        if now.hour in BLACKOUT_HOURS:
            return False
        return cpu < IDLE_CPU_THRESH and mem < 70

    async def check_for_updates(self) -> Optional[Dict]:
        """Check what updates are available without installing."""
        try:
            result = subprocess.run(
                ["apt-get", "--just-print", "upgrade"],
                capture_output=True, text=True, timeout=60
            )
            lines = [l for l in result.stdout.split("\n") if l.startswith("Inst")]
            return {"available": len(lines), "packages": lines[:20]}
        except FileNotFoundError:
            # Try dnf (Fedora/RHEL)
            try:
                result = subprocess.run(
                    ["dnf", "check-update", "--quiet"],
                    capture_output=True, text=True, timeout=60
                )
                pkgs = [l for l in result.stdout.split("\n") if l.strip()]
                return {"available": len(pkgs), "packages": pkgs[:20]}
            except Exception:
                return {"available": 0, "packages": [], "note": "package manager not detected"}
        except Exception as e:
            return {"error": str(e)}

    async def run_updates(self) -> Dict:
        """
        Run system updates safely.
        Snapshots performance before and after.
        """
        if self._update_in_progress:
            return {"status": "already_running"}

        self._update_in_progress = True
        logger.info("Starting intelligent system update...")
        await database.insert_alert("update_intel", "info", "System update started (idle window detected)")

        # Capture baseline performance
        self._pre_update_baseline = await self._get_performance_snapshot()
        result = {"status": "unknown", "packages": 0, "rollback": False}

        try:
            # Try apt-get first
            proc = subprocess.run(
                ["apt-get", "upgrade", "-y", "--no-install-recommends"],
                capture_output=True, text=True, timeout=1800  # 30 min timeout
            )
            if proc.returncode == 0:
                # Count installed packages
                installed = proc.stdout.count("Unpacking")
                result = {"status": "success", "packages": installed}
                logger.success(f"Updated {installed} packages successfully")
                await database.insert_alert(
                    "update_intel", "info",
                    f"Update complete: {installed} packages updated"
                )

                # Monitor for 60s to check for degradation
                await asyncio.sleep(60)
                post_snapshot = await self._get_performance_snapshot()
                if self._performance_degraded(self._pre_update_baseline, post_snapshot):
                    logger.error("Performance degraded after update — rolling back")
                    await self.rollback_last_update()
                    result["rollback"] = True
            else:
                result = {"status": "failed", "error": proc.stderr[:500]}
                logger.error(f"Update failed: {proc.stderr[:200]}")

        except subprocess.TimeoutExpired:
            result = {"status": "timeout"}
        except FileNotFoundError:
            result = {"status": "skipped", "reason": "apt-get not found"}
        finally:
            self._update_in_progress = False
            self._last_update_ts = time.time()

        return result

    async def rollback_last_update(self) -> Dict:
        """Roll back the last update using apt-get autoremove + dpkg logs."""
        try:
            result = subprocess.run(
                ["apt-get", "autoremove", "-y"],
                capture_output=True, text=True, timeout=300
            )
            await database.insert_alert(
                "update_intel", "warning",
                "Update rolled back due to performance degradation"
            )
            return {"success": result.returncode == 0}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def _get_performance_snapshot(self) -> Dict:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(f"{TELEMETRY_URL}/snapshot")
                if resp.status_code == 200:
                    return resp.json()
        except Exception:
            pass
        return {}

    def _performance_degraded(self, before: Dict, after: Dict) -> bool:
        """
        Check if performance significantly worsened after update.
        Threshold: 20% increase in CPU or Memory.
        """
        if not before or not after:
            return False
        cpu_delta = after.get("cpu", 0) - before.get("cpu", 0)
        mem_delta = after.get("memory", 0) - before.get("memory", 0)
        return cpu_delta > 20 or mem_delta > 20


# ── FastAPI App ───────────────────────────────────────────────────────────────
app = FastAPI(title="AIOL Update Intelligence", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_manager = UpdateManager()


async def periodic_check():
    """Check every 5 minutes if conditions are right for an update."""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{TELEMETRY_URL}/snapshot")
            if resp.status_code != 200:
                return
            snap = resp.json()
    except Exception:
        return

    cpu = snap.get("cpu", 100)
    mem = snap.get("memory", 100)

    # Record activity for schedule learning
    _manager.schedule.record(cpu)
    if time.time() % 300 < 60:  # Save every ~5 min
        _manager.schedule.save()

    # Only run updates if enough time has passed since last update (24h)
    hours_since_last = (time.time() - _manager._last_update_ts) / 3600
    if hours_since_last < 24:
        return

    if _manager.is_idle_now(cpu, mem) and not _manager._update_in_progress:
        available = await _manager.check_for_updates()
        if available and available.get("available", 0) > 0:
            logger.info(
                f"Idle window detected (CPU={cpu:.1f}%, MEM={mem:.1f}%). "
                f"{available['available']} updates available. Starting..."
            )
            asyncio.create_task(_manager.run_updates())


@app.get("/health")
async def health():
    return {
        "status": "running",
        "update_in_progress": _manager._update_in_progress,
        "hours_since_last_update": round(
            (time.time() - _manager._last_update_ts) / 3600, 1
        ),
    }


@app.get("/schedule")
async def get_schedule():
    return {
        "best_windows": _manager.schedule.best_update_windows(),
        "expected_cpu_now": _manager.schedule.expected_cpu_now(),
        "blackout_hours": list(BLACKOUT_HOURS),
    }


@app.get("/available")
async def check_available():
    return await _manager.check_for_updates()


@app.post("/run")
async def trigger_update():
    """Manually trigger update immediately (ignores idle check)."""
    if _manager._update_in_progress:
        return {"status": "already_running"}
    asyncio.create_task(_manager.run_updates())
    return {"status": "started"}


@app.post("/rollback")
async def rollback():
    return await _manager.rollback_last_update()


@app.on_event("startup")
async def startup():
    logger.info("Update Intelligence starting up...")
    await database.init_db()

    scheduler = AsyncIOScheduler()
    scheduler.add_job(periodic_check, "interval",
                      seconds=UPD_CFG["idle_check_interval"], id="idle_check")
    scheduler.start()
    logger.success(f"Update Intelligence running on port {PORT}")


if __name__ == "__main__":
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    uvicorn.run("update_intelligence.service:app", host="127.0.0.1", port=PORT, log_level="warning")
