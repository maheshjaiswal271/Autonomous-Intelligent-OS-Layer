"""
AIOL Anomaly Detection Model
Uses Isolation Forest to detect abnormal system resource patterns.

Isolation Forest works by randomly partitioning data; anomalies
require fewer partitions to isolate (shorter path = more anomalous).

No labels needed — fully unsupervised. Perfect for "learn normal, flag weird."
"""
import os
import time
import numpy as np
import joblib
from pathlib import Path
from typing import Dict, List, Tuple, Optional
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler
from loguru import logger

MODEL_DIR = Path(__file__).parent.parent / "model_store"
MODEL_DIR.mkdir(parents=True, exist_ok=True)

SYSTEM_MODEL_PATH = MODEL_DIR / "system_anomaly.joblib"
PROCESS_MODEL_PATH = MODEL_DIR / "process_anomaly.joblib"
SCALER_PATH = MODEL_DIR / "system_scaler.joblib"

# Feature vector for system-level anomaly detection
SYSTEM_FEATURES = [
    "cpu_percent", "mem_percent", "disk_read_mb", "disk_write_mb",
    "net_sent_mb", "net_recv_mb", "load_1", "load_5", "process_count"
]

# Feature vector for process-level anomaly detection
PROCESS_FEATURES = ["cpu_percent", "mem_percent", "threads"]


class SystemAnomalyDetector:
    """
    Detects system-wide anomalies using Isolation Forest.
    Trained on historical telemetry; scores each new snapshot.
    """

    def __init__(self, contamination: float = 0.05):
        """
        contamination: expected fraction of anomalies in training data (5%).
        Lower = more conservative, higher = more sensitive.
        """
        self.contamination = contamination
        self.model: Optional[IsolationForest] = None
        self.scaler: Optional[StandardScaler] = None
        self._load()

    def _load(self):
        if SYSTEM_MODEL_PATH.exists() and SCALER_PATH.exists():
            try:
                self.model = joblib.load(SYSTEM_MODEL_PATH)
                self.scaler = joblib.load(SCALER_PATH)
                logger.info("Loaded existing system anomaly model")
            except Exception as e:
                logger.warning(f"Could not load model: {e}. Will train fresh.")

    def _extract_features(self, telemetry_rows: List[Dict]) -> np.ndarray:
        """Convert telemetry dicts into feature matrix."""
        features = []
        for row in telemetry_rows:
            vec = [
                row.get("cpu_percent", 0) or 0,
                row.get("mem_percent", 0) or 0,
                row.get("disk_read", 0) or 0,
                row.get("disk_write", 0) or 0,
                row.get("net_sent", 0) or 0,
                row.get("net_recv", 0) or 0,
                row.get("load_1", 0) or 0,
                row.get("load_5", 0) or 0,
                row.get("process_count", 0) or 0,
            ]
            features.append(vec)
        return np.array(features, dtype=np.float32)

    def train(self, telemetry_rows: List[Dict]) -> bool:
        """
        Train on historical data.
        Returns True if training succeeded.
        """
        if len(telemetry_rows) < 50:
            logger.warning(f"Too few samples ({len(telemetry_rows)}) to train. Need at least 50.")
            return False

        X = self._extract_features(telemetry_rows)

        # Remove rows with all zeros (no data)
        X = X[~np.all(X == 0, axis=1)]
        if len(X) < 50:
            return False

        self.scaler = StandardScaler()
        X_scaled = self.scaler.fit_transform(X)

        self.model = IsolationForest(
            n_estimators=200,
            contamination=self.contamination,
            random_state=42,
            n_jobs=-1,
        )
        self.model.fit(X_scaled)

        joblib.dump(self.model, SYSTEM_MODEL_PATH)
        joblib.dump(self.scaler, SCALER_PATH)
        logger.success(f"System anomaly model trained on {len(X)} samples")
        return True

    def score(self, snapshot: Dict) -> Tuple[float, bool]:
        """
        Score a single telemetry snapshot.

        Returns:
            (anomaly_score 0.0-1.0, is_anomaly bool)
            Higher score = more anomalous.
        """
        if self.model is None or self.scaler is None:
            return 0.0, False

        X = self._extract_features([snapshot])
        X_scaled = self.scaler.transform(X)

        # IsolationForest.score_samples returns negative values
        # More negative = more anomalous
        raw_score = self.model.score_samples(X_scaled)[0]

        # Normalize to 0-1 range (flip: higher = more anomalous)
        # Typical range: -0.5 (normal) to -0.7 (anomaly)
        normalized = max(0.0, min(1.0, (-raw_score - 0.3) / 0.5))

        prediction = self.model.predict(X_scaled)[0]  # 1=normal, -1=anomaly
        is_anomaly = prediction == -1

        return round(normalized, 4), is_anomaly

    def is_trained(self) -> bool:
        return self.model is not None


class ProcessAnomalyDetector:
    """
    Per-process anomaly detection.
    Learns normal behavior for each named process and flags outliers.
    Separate model per process name to capture process-specific norms.
    """

    def __init__(self):
        self.models: Dict[str, IsolationForest] = {}
        self.scalers: Dict[str, StandardScaler] = {}
        self._load_all()

    def _model_path(self, process_name: str) -> Path:
        safe_name = process_name.replace("/", "_").replace(" ", "_")[:50]
        return MODEL_DIR / f"proc_{safe_name}.joblib"

    def _scaler_path(self, process_name: str) -> Path:
        safe_name = process_name.replace("/", "_").replace(" ", "_")[:50]
        return MODEL_DIR / f"proc_scaler_{safe_name}.joblib"

    def _load_all(self):
        for path in MODEL_DIR.glob("proc_*.joblib"):
            if "scaler" in path.name:
                continue
            name = path.stem.replace("proc_", "", 1)
            try:
                self.models[name] = joblib.load(path)
                scaler_p = MODEL_DIR / f"proc_scaler_{name}.joblib"
                if scaler_p.exists():
                    self.scalers[name] = joblib.load(scaler_p)
            except Exception:
                pass

    def train_process(self, process_name: str, history: List[Dict]) -> bool:
        """Train model for a specific process."""
        if len(history) < 30:
            return False

        X = np.array([
            [p.get("cpu_percent", 0) or 0,
             p.get("mem_percent", 0) or 0,
             p.get("threads", 1) or 1]
            for p in history
        ], dtype=np.float32)

        scaler = StandardScaler()
        X_scaled = scaler.fit_transform(X)

        model = IsolationForest(n_estimators=100, contamination=0.05, random_state=42)
        model.fit(X_scaled)

        self.models[process_name] = model
        self.scalers[process_name] = scaler

        joblib.dump(model, self._model_path(process_name))
        joblib.dump(scaler, self._scaler_path(process_name))
        return True

    def score_process(self, process: Dict) -> Tuple[float, bool]:
        """Score a single process snapshot. Returns (score, is_anomaly)."""
        name = process.get("name", "unknown")
        if name not in self.models or name not in self.scalers:
            return 0.0, False

        X = np.array([[
            process.get("cpu_percent", 0) or 0,
            process.get("mem_percent", 0) or 0,
            process.get("threads", 1) or 1,
        ]], dtype=np.float32)

        X_scaled = self.scalers[name].transform(X)
        raw = self.model[name].score_samples(X_scaled)[0]
        normalized = max(0.0, min(1.0, (-raw - 0.3) / 0.5))
        is_anomaly = self.models[name].predict(X_scaled)[0] == -1
        return round(normalized, 4), is_anomaly
