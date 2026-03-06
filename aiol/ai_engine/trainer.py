"""
AIOL AI Engine — Model Trainer
Periodically retrains both the anomaly detector and crash predictor
from accumulated telemetry data.

Called by the AI engine service scheduler every 6 hours.
"""
import asyncio
import sys
from pathlib import Path
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent))

from shared import database, config
from ai_engine.models.anomaly import SystemAnomalyDetector
from ai_engine.models.predictor import train_predictor, CrashPredictor

cfg = config.load_config()
MIN_SAMPLES = cfg["ai_engine"]["min_training_samples"]


async def retrain_all() -> dict:
    """
    Fetch historical data and retrain both models.
    Returns a status report dict.
    """
    logger.info("Starting model retraining cycle...")
    report = {"anomaly": False, "predictor": False, "samples": 0}

    # Fetch last 24 hours of telemetry
    rows = await database.get_recent_telemetry(minutes=1440)
    report["samples"] = len(rows)

    if len(rows) < MIN_SAMPLES:
        logger.warning(
            f"Only {len(rows)} samples available (need {MIN_SAMPLES}). "
            "Skipping retraining."
        )
        await database.insert_alert(
            "ai_engine", "info",
            f"Skipped retraining: only {len(rows)}/{MIN_SAMPLES} samples"
        )
        return report

    # ── Train Anomaly Detector ─────────────────────────────────────────────
    detector = SystemAnomalyDetector()
    success = detector.train(rows)
    report["anomaly"] = success
    if success:
        logger.success(f"Anomaly detector retrained on {len(rows)} samples")
        await database.insert_alert(
            "ai_engine", "info",
            f"Anomaly model retrained on {len(rows)} samples"
        )

    # ── Train Crash Predictor ─────────────────────────────────────────────
    predictor_success = train_predictor(rows)
    report["predictor"] = predictor_success
    if predictor_success:
        logger.success(f"Crash predictor retrained on {len(rows)} samples")

    return report


async def initial_train_if_needed():
    """
    On first startup, train with whatever data is already available.
    """
    detector = SystemAnomalyDetector()
    predictor = CrashPredictor()

    if not detector.is_trained() or not predictor.is_trained():
        logger.info("Models not found; attempting initial training...")
        await retrain_all()
    else:
        logger.info("Models already exist; skipping initial training")
