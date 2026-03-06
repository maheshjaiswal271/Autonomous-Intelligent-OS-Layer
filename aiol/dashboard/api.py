"""
AIOL Control Dashboard — Backend API
────────────────────────────────────
Serves the web UI and provides two kinds of endpoints:

  REST   /api/*        → one-shot queries (approve, stop, trigger)
  SSE    /api/stream   → live push every N seconds, replaces all polling

Runs as: aiol-dashboard (port 8080)
"""
import sys
import json
import asyncio
from pathlib import Path
from contextlib import asynccontextmanager

import httpx
import uvicorn
import aiosqlite
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import HTMLResponse, StreamingResponse
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))
from core import config, database

cfg  = config.load_config()
PORT = cfg["ports"]["dashboard"]
SSE_INTERVAL = cfg.get("dashboard", {}).get("sse_interval_seconds", 2)

# Port map for every microservice
SERVICES = {
    "telemetry":       cfg["ports"]["telemetry"],
    "ai_engine":       cfg["ports"]["ai_engine"],
    "decision_engine": cfg["ports"]["decision_engine"],
    "self_heal":       cfg["ports"]["self_heal"],
    "security_guard":  cfg["ports"]["security_guard"],
    "update_intel":    cfg["ports"]["update_intel"],
}

STATIC_DIR = Path(__file__).parent / "static"


# ── App setup ─────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    await database.init_db()
    logger.success(f"AIOL Dashboard → http://localhost:{PORT}")
    yield

app = FastAPI(title="AIOL Dashboard", version="2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)


# ── Internal helpers ──────────────────────────────────────────────────────────

async def _get(service: str, path: str, timeout: float = 3.0):
    """Fetch JSON from a microservice. Returns None on any error."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"http://127.0.0.1:{SERVICES[service]}{path}")
            return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def _svc_status(data) -> dict:
    """
    Normalise service health data into a consistent status object.
    Always has: running (bool), status (str)
    """
    if data is None:
        return {"running": False, "status": "offline"}
    result = {"running": True, "status": data.get("status", "running")}
    result.update(data)
    return result


async def _build_live_frame() -> dict:
    """
    Build one complete dashboard snapshot in parallel.
    Pushed over SSE every SSE_INTERVAL seconds.
    """
    snap, procs, alerts, ai, sec, upd = await asyncio.gather(
        _get("telemetry",      "/snapshot"),
        _get("telemetry",      "/processes"),
        database.get_recent_alerts(20),
        _get("ai_engine",      "/health"),
        _get("security_guard", "/health"),
        _get("update_intel",   "/health"),
    )

    # Decisions from local DB (fast, no inter-service call)
    async with aiosqlite.connect(database._get_db_path()) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM decisions ORDER BY timestamp DESC LIMIT 15"
        ) as c:
            decisions = [dict(r) for r in await c.fetchall()]

    # Normalise all service statuses into {running, status, ...extra}
    services = {
        "telemetry":      _svc_status(snap),
        "ai_engine":      _svc_status(ai),
        "security_guard": _svc_status(sec),
        "update_intel":   _svc_status(upd),
    }

    return {
        "snapshot":       snap       or {},
        "top_processes":  (procs or [])[:15],
        "recent_alerts":  alerts,
        "decisions":      decisions,
        "services":       services,
        # Direct health blobs still available for Control panel detail
        "ai_engine":      ai         or {},
        "security_guard": sec        or {},
        "update_intel":   upd        or {},
    }


# ── SSE — real-time stream ────────────────────────────────────────────────────

@app.get("/api/stream")
async def stream(request: Request):
    """
    Server-Sent Events endpoint.
    Browser connects once; server pushes a JSON frame every SSE_INTERVAL seconds.
    """
    async def event_generator():
        while True:
            if await request.is_disconnected():
                break
            try:
                frame = await _build_live_frame()
                yield f"data: {json.dumps(frame)}\n\n"
            except Exception as e:
                yield f"data: {json.dumps({'error': str(e)})}\n\n"
            await asyncio.sleep(SSE_INTERVAL)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control":     "no-cache",
            "Connection":        "keep-alive",
            "X-Accel-Buffering": "no",   # disable nginx buffering
        },
    )


# ── REST endpoints ────────────────────────────────────────────────────────────

@app.get("/api/telemetry/history")
async def telemetry_history(minutes: int = 30):
    return await database.get_recent_telemetry(minutes)


@app.get("/api/security/events")
async def security_events():
    return await _get("security_guard", "/events") or []


@app.get("/api/security/quarantine")
async def quarantine_list():
    return await _get("security_guard", "/quarantine") or []


@app.post("/api/security/quarantine/{pid}/release")
async def release_quarantine(pid: int):
    async with httpx.AsyncClient(timeout=5.0) as client:
        r = await client.post(
            f"http://127.0.0.1:{SERVICES['security_guard']}/quarantine/{pid}/release"
        )
        return r.json()


@app.post("/api/alerts/{alert_id}/resolve")
async def resolve_alert(alert_id: int):
    async with aiosqlite.connect(database._get_db_path()) as db:
        await db.execute("UPDATE alerts SET resolved=1 WHERE id=?", (alert_id,))
        await db.commit()
    return {"status": "resolved"}


@app.post("/api/decisions/{decision_id}/approve")
async def approve_decision(decision_id: int):
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.post(
                f"http://127.0.0.1:{SERVICES['decision_engine']}/approve/{decision_id}"
            )
            if r.status_code == 200 and r.content:
                return r.json()
            return {"status": "sent"}
    except Exception as e:
        return {"status": "error", "detail": str(e)}


@app.get("/api/update/schedule")
async def update_schedule():
    return await _get("update_intel", "/schedule") or {}


@app.post("/api/update/run")
async def trigger_update():
    async with httpx.AsyncClient(timeout=5.0) as client:
        r = await client.post(f"http://127.0.0.1:{SERVICES['update_intel']}/run")
        return r.json()


@app.put("/api/safe_mode")
async def set_safe_mode(enabled: bool):
    async with httpx.AsyncClient(timeout=5.0) as client:
        r = await client.put(
            f"http://127.0.0.1:{SERVICES['decision_engine']}/policies/safe_mode",
            params={"enabled": enabled},
        )
        return r.json()


@app.post("/api/ai/retrain")
async def trigger_retrain():
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.post(f"http://127.0.0.1:{SERVICES['ai_engine']}/retrain")
        return r.json()


@app.post("/api/emergency/stop")
async def emergency_stop():
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(
                f"http://127.0.0.1:{SERVICES['self_heal']}/emergency/stop_all_autonomous"
            )
    except Exception:
        pass
    await database.insert_alert(
        "dashboard", "critical",
        "EMERGENCY STOP activated — autonomous mode suspended"
    )
    return {"status": "emergency_stop_activated"}


# ── Static files & HTML ───────────────────────────────────────────────────────

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    return HTMLResponse(
        content=(STATIC_DIR / "index.html").read_text(encoding="utf-8"),
        status_code=200,
    )


if __name__ == "__main__":
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    uvicorn.run("dashboard.api:app", host="0.0.0.0", port=PORT, log_level="warning")
