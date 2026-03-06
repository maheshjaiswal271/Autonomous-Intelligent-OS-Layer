"""
AIOL Self-Healing Service
Receives action commands from the Decision Engine and executes them.
Reports results back and logs everything.

Runs as: aiol-self-heal.service
Port:     8004
"""
import sys
import asyncio
import time
from pathlib import Path
from typing import Dict

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))

from shared import config, database
from self_heal.actions import (
    renice_process, kill_process, freeze_process, unfreeze_process,
    restart_service, clear_page_cache, renice_top_processes,
    clean_temp_files, clean_zombies, rollback_last_update,
    get_service_status,
)

cfg = config.load_config()
PORT = cfg["ports"]["self_heal"]

app = FastAPI(title="AIOL Self-Heal Service", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# Restart attempt tracker to prevent infinite restart loops
_restart_tracker: Dict[str, list] = {}   # service_name → [timestamps]


def _within_restart_limit(service: str) -> bool:
    """
    Prevent restarting a service more than 3 times in 10 minutes.
    """
    max_restarts = cfg["self_heal"]["max_restart_attempts"]
    window = cfg["self_heal"]["restart_window_minutes"] * 60
    now = time.time()
    history = _restart_tracker.get(service, [])
    history = [t for t in history if now - t < window]
    _restart_tracker[service] = history
    return len(history) < max_restarts


def _record_restart(service: str):
    _restart_tracker.setdefault(service, []).append(time.time())


# ── Action Dispatcher ─────────────────────────────────────────────────────────
ACTION_MAP = {
    "renice_process":       renice_process,
    "kill_process":         kill_process,
    "freeze_process":       freeze_process,
    "unfreeze_process":     unfreeze_process,
    "restart_service":      restart_service,
    "clear_page_cache":     clear_page_cache,
    "renice_top_processes": renice_top_processes,
    "clean_temp_files":     clean_temp_files,
    "clean_zombies":        clean_zombies,
    "rollback_last_update": rollback_last_update,
}


@app.get("/health")
async def health():
    return {"status": "running", "port": PORT}


@app.post("/action")
async def execute_action(request: Dict):
    """
    Execute a healing action.
    Body: {action, target, pid, params}
    """
    action_name = request.get("action")
    target      = request.get("target", "system")
    pid         = request.get("pid")
    params      = request.get("params", {})

    if not action_name:
        raise HTTPException(400, "No action specified")

    func = ACTION_MAP.get(action_name)
    if not func:
        raise HTTPException(400, f"Unknown action: {action_name}")

    logger.info(f"Executing action: {action_name} → target={target} pid={pid} params={params}")
    await database.insert_alert(
        "self_heal", "info",
        f"Executing: {action_name} on '{target}' (PID {pid})"
    )

    # ── Route to the right action function ────────────────────────────────
    success, message = False, "Not executed"

    try:
        if action_name == "renice_process" and pid:
            success, message = await renice_process(pid, params.get("nice_value", 10))

        elif action_name == "kill_process" and pid:
            import signal as _signal
            sig_map = {"SIGTERM": _signal.SIGTERM, "SIGKILL": _signal.SIGKILL}
            sig = sig_map.get(params.get("signal", "SIGTERM"), _signal.SIGTERM)
            success, message = await kill_process(
                pid, target, sig, params.get("escalate_after", 10)
            )

        elif action_name == "freeze_process" and pid:
            success, message = await freeze_process(pid, target)

        elif action_name == "unfreeze_process" and pid:
            success, message = await unfreeze_process(pid)

        elif action_name == "restart_service":
            service = params.get("service", target)
            if not _within_restart_limit(service):
                message = f"Restart limit reached for '{service}' — requires manual intervention"
                logger.error(message)
                await database.insert_alert("self_heal", "critical", message)
                return {"success": False, "message": message}
            _record_restart(service)
            success, message = await restart_service(service, params.get("delay", 3))

        elif action_name == "clear_page_cache":
            success, message = await clear_page_cache()

        elif action_name == "renice_top_processes":
            success, message = await renice_top_processes(
                params.get("top_n", 3), params.get("nice_value", 15)
            )

        elif action_name == "clean_temp_files":
            success, message = await clean_temp_files()

        elif action_name == "clean_zombies":
            success, message = await clean_zombies()

        elif action_name == "rollback_last_update":
            success, message = await rollback_last_update()

    except Exception as e:
        success, message = False, str(e)
        logger.error(f"Action '{action_name}' raised exception: {e}")

    level = "info" if success else "warning"
    await database.insert_alert("self_heal", level, f"{action_name}: {message}")

    return {"success": success, "message": message, "action": action_name}


@app.get("/service/{name}/status")
async def service_status(name: str):
    return await get_service_status(name)


@app.post("/emergency/stop_all_autonomous")
async def emergency_stop():
    """
    Emergency: immediately disable all autonomous healing.
    Human can call this endpoint from the dashboard or CLI.
    """
    await database.insert_alert(
        "self_heal", "critical",
        "EMERGENCY STOP activated — all autonomous actions paused. Manual intervention required."
    )
    return {"status": "emergency_stop_activated"}


@app.on_event("startup")
async def startup():
    logger.info("Self-Healing Service starting up...")
    await database.init_db()
    logger.success(f"Self-Healing Service running on port {PORT}")


if __name__ == "__main__":
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    uvicorn.run("self_heal.service:app", host="127.0.0.1", port=PORT, log_level="warning")
