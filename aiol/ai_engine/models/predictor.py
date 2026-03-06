"""
AIOL LSTM Crash/Overload Predictor
Predicts CPU/Memory overload and crash probability 60 seconds ahead.

Architecture:
  Input:  Sliding window of last 20 telemetry snapshots (time-series)
  Model:  LSTM → Linear → Sigmoid
  Output: Probability (0-1) that system will exceed 90% CPU/Memory
          within next 60 seconds.

Training: Online — retrained every 6 hours from SQLite history.
Inference: ONNX runtime for fast, dependency-light prediction.
"""
import os
import numpy as np
import torch
import torch.nn as nn
from pathlib import Path
from typing import List, Dict, Tuple, Optional
from loguru import logger

try:
    import onnx
    import onnxruntime as ort
    ONNX_AVAILABLE = True
except ImportError:
    ONNX_AVAILABLE = False
    logger.warning("ONNX not available; using PyTorch directly for inference")

MODEL_DIR = Path(__file__).parent.parent / "model_store"
MODEL_DIR.mkdir(parents=True, exist_ok=True)

LSTM_MODEL_PATH = MODEL_DIR / "crash_predictor.pt"
ONNX_MODEL_PATH = MODEL_DIR / "crash_predictor.onnx"

SEQUENCE_LEN = 20   # Use last 20 snapshots (~100 seconds at 5s interval)
FEATURES = 5        # cpu, mem, load_1, disk_read, net_recv
HIDDEN_SIZE = 64
NUM_LAYERS = 2
PREDICTION_HORIZON = 12  # Predict 60s ahead (12 × 5s)


# ── Model Definition ──────────────────────────────────────────────────────────
class CrashPredictorLSTM(nn.Module):
    """
    LSTM that takes a sequence of system metrics and predicts
    probability of overload/crash in the next prediction horizon.
    """
    def __init__(self):
        super().__init__()
        self.lstm = nn.LSTM(
            input_size=FEATURES,
            hidden_size=HIDDEN_SIZE,
            num_layers=NUM_LAYERS,
            batch_first=True,
            dropout=0.2,
        )
        self.classifier = nn.Sequential(
            nn.Linear(HIDDEN_SIZE, 32),
            nn.ReLU(),
            nn.Dropout(0.3),
            nn.Linear(32, 1),
            nn.Sigmoid(),
        )

    def forward(self, x):
        # x shape: (batch, seq_len, features)
        out, _ = self.lstm(x)
        last_hidden = out[:, -1, :]  # Take last time step
        return self.classifier(last_hidden).squeeze(-1)


# ── Data Preparation ──────────────────────────────────────────────────────────
def _rows_to_sequences(rows: List[Dict]) -> Tuple[np.ndarray, np.ndarray]:
    """
    Convert telemetry rows into (X sequences, y labels).
    Label y=1 if CPU or Memory exceeds 90% within next PREDICTION_HORIZON steps.
    """
    if len(rows) < SEQUENCE_LEN + PREDICTION_HORIZON:
        return np.array([]), np.array([])

    raw = np.array([
        [r.get("cpu_percent", 0) / 100,
         r.get("mem_percent", 0) / 100,
         min(r.get("load_1", 0) / 8.0, 1.0),  # normalize by 8 cores
         min(r.get("disk_read", 0) / 500.0, 1.0),
         min(r.get("net_recv", 0) / 100.0, 1.0)]
        for r in rows
    ], dtype=np.float32)

    X, y = [], []
    for i in range(len(raw) - SEQUENCE_LEN - PREDICTION_HORIZON):
        seq = raw[i:i + SEQUENCE_LEN]
        future = raw[i + SEQUENCE_LEN: i + SEQUENCE_LEN + PREDICTION_HORIZON]
        # Label: will CPU or memory be > 90% in the future window?
        label = float(np.any(future[:, 0] > 0.90) or np.any(future[:, 1] > 0.90))
        X.append(seq)
        y.append(label)

    return np.array(X), np.array(y, dtype=np.float32)


# ── Trainer ───────────────────────────────────────────────────────────────────
def train_predictor(telemetry_rows: List[Dict], epochs: int = 30) -> bool:
    """Train the LSTM predictor on historical data."""
    X, y = _rows_to_sequences(telemetry_rows)
    if len(X) == 0:
        logger.warning("Not enough data to train LSTM predictor")
        return False

    logger.info(f"Training LSTM on {len(X)} sequences ({y.sum():.0f} positive labels)")

    X_tensor = torch.tensor(X)
    y_tensor = torch.tensor(y)

    model = CrashPredictorLSTM()
    optimizer = torch.optim.Adam(model.parameters(), lr=0.001, weight_decay=1e-4)
    criterion = nn.BCELoss()

    # Class weight for imbalanced data (overloads are rare)
    pos_weight = max(1.0, (len(y) - y.sum()) / max(y.sum(), 1))

    model.train()
    for epoch in range(epochs):
        optimizer.zero_grad()
        preds = model(X_tensor)
        # Weighted BCE
        weights = torch.where(y_tensor == 1,
                              torch.tensor(pos_weight),
                              torch.tensor(1.0))
        loss = (criterion(preds, y_tensor) * weights).mean()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()

        if (epoch + 1) % 10 == 0:
            logger.debug(f"Epoch {epoch+1}/{epochs}  loss={loss.item():.4f}")

    torch.save(model.state_dict(), LSTM_MODEL_PATH)
    logger.success("LSTM predictor trained and saved")

    # Export to ONNX for fast inference
    if ONNX_AVAILABLE:
        _export_onnx(model)

    return True


def _export_onnx(model: CrashPredictorLSTM):
    """Export trained model to ONNX for faster inference."""
    model.eval()
    dummy_input = torch.zeros(1, SEQUENCE_LEN, FEATURES)
    try:
        torch.onnx.export(
            model, dummy_input, str(ONNX_MODEL_PATH),
            export_params=True,
            opset_version=14,
            input_names=["telemetry_sequence"],
            output_names=["crash_probability"],
            dynamic_axes={"telemetry_sequence": {0: "batch_size"}},
        )
        logger.success(f"ONNX model exported to {ONNX_MODEL_PATH}")
    except Exception as e:
        logger.warning(f"ONNX export failed: {e}")


# ── Inference ─────────────────────────────────────────────────────────────────
class CrashPredictor:
    """
    Inference wrapper.
    Uses ONNX runtime if available (faster), falls back to PyTorch.
    """

    def __init__(self):
        self._ort_session: Optional[ort.InferenceSession] = None
        self._torch_model: Optional[CrashPredictorLSTM] = None
        self._load()

    def _load(self):
        # Try ONNX first
        if ONNX_AVAILABLE and ONNX_MODEL_PATH.exists():
            try:
                self._ort_session = ort.InferenceSession(str(ONNX_MODEL_PATH))
                logger.info("Crash predictor loaded (ONNX runtime)")
                return
            except Exception as e:
                logger.warning(f"ONNX load failed: {e}")

        # Fall back to PyTorch
        if LSTM_MODEL_PATH.exists():
            try:
                model = CrashPredictorLSTM()
                model.load_state_dict(torch.load(LSTM_MODEL_PATH, map_location="cpu"))
                model.eval()
                self._torch_model = model
                logger.info("Crash predictor loaded (PyTorch)")
            except Exception as e:
                logger.warning(f"PyTorch model load failed: {e}")

    def is_trained(self) -> bool:
        return self._ort_session is not None or self._torch_model is not None

    def predict(self, recent_snapshots: List[Dict]) -> Tuple[float, str]:
        """
        Predict crash/overload probability from last N snapshots.

        Args:
            recent_snapshots: List of telemetry dicts (most recent SEQUENCE_LEN)

        Returns:
            (probability 0-1, risk_level 'low'|'medium'|'high'|'critical')
        """
        if not self.is_trained():
            return 0.0, "unknown"

        if len(recent_snapshots) < SEQUENCE_LEN:
            # Pad with zeros if not enough history
            pad_count = SEQUENCE_LEN - len(recent_snapshots)
            padding = [{}] * pad_count
            recent_snapshots = padding + list(recent_snapshots)

        seq = np.array([
            [r.get("cpu_percent", 0) / 100,
             r.get("mem_percent", 0) / 100,
             min(r.get("load_1", 0) / 8.0, 1.0),
             min(r.get("disk_read", 0) / 500.0, 1.0),
             min(r.get("net_recv", 0) / 100.0, 1.0)]
            for r in recent_snapshots[-SEQUENCE_LEN:]
        ], dtype=np.float32)

        seq_batch = seq[np.newaxis, ...]  # (1, seq_len, features)

        if self._ort_session:
            prob = float(self._ort_session.run(
                None, {"telemetry_sequence": seq_batch}
            )[0][0])
        else:
            with torch.no_grad():
                prob = float(self._torch_model(torch.tensor(seq_batch)))

        if prob >= 0.85:
            level = "critical"
        elif prob >= 0.70:
            level = "high"
        elif prob >= 0.50:
            level = "medium"
        else:
            level = "low"

        return round(prob, 4), level

    def reload(self):
        self._ort_session = None
        self._torch_model = None
        self._load()
