"""
AIOL AI Engine Service
Continuously analyzes telemetry from the Telemetry Service,
runs anomaly detection and crash prediction, and forwards
results to the Decision Engine.

Runs as: aiol-ai-engine.service
Port:     8002
"""
import sys
import asyncio
import time
from pathlib import Path
from typing import List, Dict

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from apscheduler.schedulers.asyncio import AsyncIOScheduler

sys.path.insert(0, str(Path(__file__).parent.parent))

from core import config, database
from ai_engine.models.anomaly import SystemAnomalyDetector
from ai_engine.models.predictor import CrashPredictor
from ai_engine.trainer import retrain_all, initial_train_if_needed

cfg = config.load_config()
PORT = cfg["ports"]["ai_engine"]
TELEMETRY_URL = f"http://127.0.0.1:{cfg['ports']['telemetry']}"
DECISION_URL  = f"http://127.0.0.1:{cfg['ports']['decision_engine']}"
ANOMALY_THRESH   = cfg["ai_engine"]["anomaly_threshold"]
CRASH_THRESH     = cfg["ai_engine"]["crash_threshold"]
RETRAIN_HOURS    = cfg["ai_engine"]["retrain_interval_hours"]
ANALYSIS_INTERVAL = cfg["ai_engine"].get("analysis_interval_seconds", 15)

# ── Singleton models ──────────────────────────────────────────────────────────
_anomaly_detector: SystemAnomalyDetector = None
_crash_predictor: CrashPredictor = None

# In-memory rolling window of last N snapshots for LSTM
_snapshot_window: List[Dict] = []
MAX_WINDOW = 30  # keep last 30 snapshots


# ── Core Analysis Loop ────────────────────────────────────────────────────────
async def analyze_once():
    """
    Fetch latest telemetry → run AI models → store results → notify Decision Engine.
    Called every 5 seconds (same cadence as telemetry collection).
    """
    global _snapshot_window

    try:
        # ── Get latest snapshot from Telemetry Service ─────────────────────
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{TELEMETRY_URL}/snapshot")
            if resp.status_code != 200:
                return
            snapshot = resp.json()

            proc_resp = await client.get(f"{TELEMETRY_URL}/processes")
            processes = proc_resp.json() if proc_resp.status_code == 200 else []

        if not snapshot:
            return

        # ── Maintain rolling window ────────────────────────────────────────
        _snapshot_window.append(snapshot)
        if len(_snapshot_window) > MAX_WINDOW:
            _snapshot_window.pop(0)

        results = []

        # ── System Anomaly Detection ───────────────────────────────────────
        if _anomaly_detector and _anomaly_detector.is_trained():
            score, is_anomaly = _anomaly_detector.score(snapshot)
            result = {
                "type": "anomaly",
                "target": "system",
                "score": score,
                "is_anomaly": is_anomaly,
                "details": {
                    "cpu": snapshot.get("cpu"),
                    "memory": snapshot.get("memory"),
                    "threshold": ANOMALY_THRESH,
                },
                "timestamp": time.time(),
            }
            await database.insert_ai_analysis(result)
            results.append(result)

            if is_anomaly and score >= ANOMALY_THRESH:
                logger.warning(f"ANOMALY DETECTED: system score={score:.3f}")
                await database.insert_alert(
                    "ai_engine", "warning",
                    f"System anomaly detected (score={score:.3f}, "
                    f"CPU={snapshot.get('cpu'):.1f}%, MEM={snapshot.get('memory'):.1f}%)"
                )
                # Notify Decision Engine
                await _notify_decision_engine({
                    "trigger": "system_anomaly",
                    "target": "system",
                    "score": score,
                    "snapshot": snapshot,
                    "processes": processes[:5],
                })

        # ── Crash/Overload Prediction ─────────────────────────────────────
        if _crash_predictor and _crash_predictor.is_trained() and len(_snapshot_window) >= 5:
            prob, level = _crash_predictor.predict(_snapshot_window)
            result = {
                "type": "crash_risk",
                "target": "system",
                "score": prob,
                "is_anomaly": prob >= CRASH_THRESH,
                "details": {"risk_level": level, "horizon_seconds": 60},
                "timestamp": time.time(),
            }
            await database.insert_ai_analysis(result)
            results.append(result)

            if prob >= CRASH_THRESH:
                logger.warning(f"HIGH CRASH RISK: prob={prob:.3f} level={level}")
                await database.insert_alert(
                    "ai_engine", "critical",
                    f"Crash/overload predicted in ~60s (prob={prob:.3f}, level={level})"
                )
                await _notify_decision_engine({
                    "trigger": "crash_predicted",
                    "target": "system",
                    "score": prob,
                    "risk_level": level,
                    "snapshot": snapshot,
                    "processes": processes[:10],
                })

        # ── Per-Process High-CPU Spike Detection ──────────────────────────
        # Normalize by CPU count so multi-core systems don't false-alarm.
        # Also skip OS pseudo-processes (PID 0, PID 4 on Windows).
        import psutil as _psutil
        cpu_count = snapshot.get("cpu_count") or _psutil.cpu_count() or 1
        _ignored_pids  = {0, 4}
        _ignored_names = {"system idle process", "system", "registry", "memory compression"}
        for proc in processes[:10]:
            pid  = proc.get("pid", -1)
            name = proc.get("name", "")
            if pid in _ignored_pids or name.lower() in _ignored_names:
                continue
            # Normalize: psutil may return aggregate% across all cores
            raw_cpu = proc.get("cpu_percent", 0)
            norm_cpu = raw_cpu / cpu_count
            if norm_cpu > 80:
                logger.debug(f"High CPU process: {name} ({norm_cpu:.1f}% norm / {raw_cpu:.1f}% raw)")
                if norm_cpu > 95:
                    await database.insert_alert(
                        "ai_engine", "warning",
                        f"Process {name} (PID {pid}) using {norm_cpu:.1f}% CPU (normalized)"
                    )
                    await _notify_decision_engine({
                        "trigger": "process_cpu_spike",
                        "target": name,
                        "pid": pid,
                        "score": min(norm_cpu / 100, 1.0),
                        "process": proc,
                    })

    except httpx.ConnectError:
        logger.debug("Telemetry service not yet available, retrying...")
    except Exception as e:
        logger.error(f"AI analysis error: {e}")


async def _notify_decision_engine(event: Dict):
    """Send an analysis result to the Decision Engine."""
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(f"{DECISION_URL}/event", json=event)
    except Exception:
        pass  # Decision engine may not be running yet


# ── FastAPI App ───────────────────────────────────────────────────────────────
app = FastAPI(title="AIOL AI Engine", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
async def health():
    return {
        "status": "running",
        "anomaly_model_ready": _anomaly_detector.is_trained() if _anomaly_detector else False,
        "predictor_model_ready": _crash_predictor.is_trained() if _crash_predictor else False,
        "window_size": len(_snapshot_window),
    }


@app.get("/latest_analysis")
async def latest_analysis():
    rows = await database.get_recent_telemetry(minutes=1)
    return rows[-5:] if rows else []


@app.post("/retrain")
async def trigger_retrain():
    """Manually trigger model retraining."""
    report = await retrain_all()
    if _anomaly_detector:
        _anomaly_detector._load()
    if _crash_predictor:
        _crash_predictor.reload()
    return {"status": "retrained", "report": report}


@app.get("/models")
async def model_status():
    return {
        "anomaly_detector": _anomaly_detector.is_trained() if _anomaly_detector else False,
        "crash_predictor": _crash_predictor.is_trained() if _crash_predictor else False,
    }


# ── Startup / Shutdown ────────────────────────────────────────────────────────
@app.on_event("startup")
async def startup():
    global _anomaly_detector, _crash_predictor
    logger.info("AI Engine starting up...")
    await database.init_db()

    _anomaly_detector = SystemAnomalyDetector()
    _crash_predictor  = CrashPredictor()

    # Try to train from existing data
    await initial_train_if_needed()

    scheduler = AsyncIOScheduler()

    # Analyze every N seconds (staggered from telemetry to avoid thundering herd)
    scheduler.add_job(analyze_once, "interval", seconds=ANALYSIS_INTERVAL,
                      start_date=None, id="analyze")

    # Retrain every N hours
    scheduler.add_job(
        lambda: asyncio.create_task(retrain_all()),
        "interval", hours=RETRAIN_HOURS, id="retrain"
    )

    scheduler.start()
    logger.success(f"AI Engine running on port {PORT}")


@app.on_event("shutdown")
async def shutdown():
    logger.info("AI Engine shutting down")


if __name__ == "__main__":
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    uvicorn.run("ai_engine.main:app", host="127.0.0.1", port=PORT, log_level="warning")
