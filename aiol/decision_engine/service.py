"""
AIOL Decision Engine Service
Receives AI analysis events, evaluates policy rules,
and dispatches actions to the appropriate handler services.

This is the BRAIN that decides what to do.
All decisions are logged. Human can always override.

Runs as: aiol-decision-engine.service
Port:     8003
"""
import sys
import asyncio
import time
from pathlib import Path
from typing import Dict

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))

from shared import config, database
from decision_engine.rules import RuleEngine

cfg = config.load_config()
PORT          = cfg["ports"]["decision_engine"]
SELF_HEAL_URL = f"http://127.0.0.1:{cfg['ports']['self_heal']}"
SEC_URL       = f"http://127.0.0.1:{cfg['ports']['security_guard']}"
SAFE_MODE     = cfg["decision_engine"]["safe_mode"]
MAX_ACTIONS   = cfg["decision_engine"]["max_actions_per_minute"]

app = FastAPI(title="AIOL Decision Engine", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

_rule_engine = RuleEngine()
_action_count_window: list = []  # timestamps of recent actions for rate limiting


def _check_rate_limit() -> bool:
    """Return True if we're under the action rate limit."""
    now = time.time()
    global _action_count_window
    _action_count_window = [t for t in _action_count_window if now - t < 60]
    return len(_action_count_window) < MAX_ACTIONS


def _record_action():
    _action_count_window.append(time.time())


# ── Action Dispatcher ─────────────────────────────────────────────────────────
async def dispatch_action(decision: Dict):
    """
    Route a decision to the correct handler service.
    Records the decision in the audit log.
    """
    action = decision["action"]
    target = decision["target"]
    params = decision.get("params", {})
    auto   = decision.get("auto", False)

    # Store in audit log
    await database.insert_decision({
        "trigger":    decision["trigger"],
        "target":     target,
        "action":     action,
        "params":     params,
        "executed":   auto,
        "approved_by": "ai" if auto else "pending_human",
    })

    if not auto:
        # Just alert — don't execute
        await database.insert_alert(
            "decision_engine", "warning",
            f"Suggested action: {action} on {target} (score={decision['score']:.3f}). "
            "Auto-execute disabled — awaiting manual approval."
        )
        logger.info(f"[SUGGEST] {action} → {target} (manual approval required)")
        return

    if not _check_rate_limit():
        logger.warning("Action rate limit reached. Throttling autonomous actions.")
        await database.insert_alert(
            "decision_engine", "warning",
            "Action rate limit reached; some autonomous actions throttled"
        )
        return

    _record_action()

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            if action in ("renice_process", "kill_process", "freeze_process",
                          "restart_service", "clear_page_cache",
                          "renice_top_processes", "clean_zombies"):
                await client.post(f"{SELF_HEAL_URL}/action", json={
                    "action": action,
                    "target": target,
                    "pid":    decision.get("event", {}).get("pid"),
                    "params": params,
                })
                logger.success(f"[EXECUTE] {action} → {target}")

            elif action in ("alert_and_quarantine", "quarantine_process"):
                await client.post(f"{SEC_URL}/quarantine", json={
                    "target": target,
                    "pid":    decision.get("event", {}).get("pid"),
                    "reason": decision.get("trigger"),
                })
                logger.warning(f"[QUARANTINE] {target}")

            elif action == "alert_only":
                level = params.get("level", "warning")
                await database.insert_alert(
                    "decision_engine", level,
                    f"{decision.get('description', 'AI alert')} — score={decision['score']:.3f}"
                )

    except httpx.ConnectError:
        logger.warning(f"Could not dispatch action '{action}': target service offline")


# ── API Endpoints ─────────────────────────────────────────────────────────────
@app.get("/health")
async def health():
    return {"status": "running", "rules": len(_rule_engine.rules)}


@app.post("/event")
async def receive_event(event: Dict):
    """
    Receive an event from the AI Engine, evaluate rules, dispatch action.
    This is the main entry point for the decision loop.
    """
    decision = _rule_engine.evaluate(event)
    if decision:
        await dispatch_action(decision)
        return {"decision": decision}
    return {"decision": None, "reason": "no_rule_matched"}


@app.get("/rules")
async def list_rules():
    return _rule_engine.list_rules()


@app.get("/decisions")
async def recent_decisions(limit: int = 20):
    async with __import__("aiosqlite").connect(database._get_db_path()) as db:
        db.row_factory = __import__("aiosqlite").Row
        async with db.execute(
            "SELECT * FROM decisions ORDER BY timestamp DESC LIMIT ?", (limit,)
        ) as c:
            rows = await c.fetchall()
            return [dict(r) for r in rows]


@app.post("/approve/{decision_id}")
async def approve_decision(decision_id: int):
    """Human approves a pending decision for execution."""
    async with __import__("aiosqlite").connect(database._get_db_path()) as db:
        db.row_factory = __import__("aiosqlite").Row
        async with db.execute(
            "SELECT * FROM decisions WHERE id=?", (decision_id,)
        ) as c:
            row = await c.fetchone()
        if not row:
            raise HTTPException(404, "Decision not found")
        decision = dict(row)

    decision["auto"] = True
    decision["approved_by"] = "human"
    await dispatch_action(decision)
    return {"status": "executed", "decision_id": decision_id}


@app.post("/policies/reload")
async def reload_policies():
    """Reload policies.yaml without restarting the service."""
    _rule_engine.load_policies()
    return {"status": "reloaded", "rules": len(_rule_engine.rules)}


@app.put("/policies/safe_mode")
async def set_safe_mode(enabled: bool):
    """Toggle safe mode on/off at runtime."""
    _rule_engine.global_config["safe_mode"] = enabled
    mode = "ON (suggest only)" if enabled else "OFF (autonomous)"
    await database.insert_alert(
        "decision_engine", "info", f"Safe mode set to {mode}"
    )
    return {"safe_mode": enabled}


# ── Startup ───────────────────────────────────────────────────────────────────
@app.on_event("startup")
async def startup():
    logger.info("Decision Engine starting up...")
    await database.init_db()

    if SAFE_MODE:
        logger.warning("Safe mode is ENABLED — all actions will be suggestions only")
        await database.insert_alert(
            "decision_engine", "info",
            "Decision Engine started in SAFE MODE (suggest only)"
        )
    else:
        logger.success(f"Decision Engine running autonomously on port {PORT}")


if __name__ == "__main__":
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    uvicorn.run("decision_engine.service:app", host="127.0.0.1", port=PORT, log_level="warning")
