"""
AIOL Telemetry Service
Continuously collects system metrics and stores them in SQLite.
Exposes a FastAPI endpoint so other services can query live data.

Runs as: aiol-telemetry.service
Port:     8001
"""
import sys
import asyncio
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# Allow imports from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

from shared import config, database
from shared.compat import log_path
from telemetry.collector import (
    collect_system,
    collect_processes,
    collect_network_connections,
    detect_zombie_processes,
    get_system_summary,
)

# ── Load config ───────────────────────────────────────────────────────────────
cfg = config.load_config()
INTERVAL = cfg["telemetry"]["interval_seconds"]
PORT = cfg["ports"]["telemetry"]

# ── FastAPI App ───────────────────────────────────────────────────────────────
app = FastAPI(title="AIOL Telemetry Service", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# In-memory cache of latest snapshot (for fast access)
_latest_snapshot: dict = {}
_latest_processes: list = []
_latest_connections: list = []


# ── Collection Task ───────────────────────────────────────────────────────────
async def collect_and_store():
    """Called every INTERVAL seconds by the scheduler."""
    global _latest_snapshot, _latest_processes, _latest_connections
    try:
        # Run blocking psutil calls in a thread pool so they don't freeze
        # the async event loop (which would cause httpx timeouts in other services)
        snapshot = await asyncio.to_thread(collect_system)
        processes = await asyncio.to_thread(collect_processes, 25)
        connections = await asyncio.to_thread(collect_network_connections)

        _latest_snapshot = snapshot
        _latest_processes = processes
        _latest_connections = connections

        # Store to SQLite
        await database.insert_telemetry(snapshot)
        await database.insert_process_telemetry(processes)

        logger.debug(
            f"Telemetry collected: CPU={snapshot['cpu']:.1f}% "
            f"MEM={snapshot['memory']:.1f}% "
            f"PROCS={snapshot['process_count']}"
        )
    except Exception as e:
        logger.error(f"Telemetry collection error: {e}")


# ── API Endpoints ─────────────────────────────────────────────────────────────
@app.get("/health")
async def health():
    return get_system_summary()


@app.get("/snapshot")
async def snapshot():
    """Latest full telemetry snapshot."""
    return _latest_snapshot or await database.get_latest_telemetry()


@app.get("/processes")
async def processes():
    """Top processes by CPU."""
    return _latest_processes


@app.get("/connections")
async def connections():
    """Active network connections."""
    return _latest_connections


@app.get("/history")
async def history(minutes: int = 30):
    """Historical telemetry for the last N minutes."""
    return await database.get_recent_telemetry(minutes)


@app.get("/zombies")
async def zombies():
    """List zombie/defunct processes."""
    return detect_zombie_processes()


@app.get("/summary")
async def summary():
    """Dashboard summary stats."""
    return await database.get_dashboard_summary()


# ── Startup / Shutdown ────────────────────────────────────────────────────────
@app.on_event("startup")
async def startup():
    logger.info("Telemetry Service starting up...")
    await database.init_db()

    # Run a first collection immediately
    await collect_and_store()

    # Schedule recurring collection
    scheduler = AsyncIOScheduler()
    scheduler.add_job(collect_and_store, "interval", seconds=INTERVAL, id="collect",
                      coalesce=True, max_instances=1)

    # Cleanup old data daily
    scheduler.add_job(
        lambda: asyncio.create_task(
            database.cleanup_old_data(cfg["telemetry"]["retention_hours"])
        ),
        "interval", hours=1, id="cleanup"
    )

    scheduler.start()
    logger.success(f"Telemetry Service running on port {PORT}, collecting every {INTERVAL}s")


@app.on_event("shutdown")
async def shutdown():
    logger.info("Telemetry Service shutting down")


# ── Entry Point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    logger.add(
        log_path("telemetry.log"),
        rotation="50 MB", retention="7 days", level="DEBUG",
        enqueue=True
    )
    uvicorn.run("telemetry.service:app", host="127.0.0.1", port=PORT, log_level="warning")
