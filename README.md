<div align="center">

# 🤖 AIOL — Autonomous Intelligent Operating Layer

**An AI-powered system governance platform that monitors, protects, and self-heals your computer — automatically.**

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue?style=for-the-badge&logo=python)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.134%2B-009688?style=for-the-badge&logo=fastapi)](https://fastapi.tiangolo.com)
[![PyTorch](https://img.shields.io/badge/PyTorch-2.10%2B-EE4C2C?style=for-the-badge&logo=pytorch)](https://pytorch.org)
[![License](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux-lightgrey?style=for-the-badge)](https://github.com)

<br/>

> *"Like a doctor, bodyguard, and mechanic for your computer — running 24/7 in the background."*

</div>

---

## 📖 What is AIOL?

AIOL is a production-grade **AI-powered autonomous system governance platform** built as a distributed microservices architecture. It runs silently in the background, continuously learning your system's normal behavior and automatically responding to anomalies, threats, and performance degradation — **without any human intervention**.

No more manual monitoring. No more system crashes you didn't see coming. AIOL handles it all.

---

## ✨ Key Features

- 🧠 **AI Anomaly Detection** — Neural networks learn your system's normal patterns and detect deviations in real time
- 🔮 **Predictive Health Forecasting** — Predicts problems *before* they happen using trained ML models
- 🔧 **Autonomous Self-Healing** — Automatically restarts crashed processes, frees memory, and balances resources
- 🔒 **Real-time Security Monitoring** — Detects suspicious processes and anomalous network activity
- 🔄 **Smart Update Scheduling** — Applies updates only when your system is idle — never during heavy work
- 📊 **Live Dashboard** — Beautiful real-time web UI showing everything at a glance
- ⚡ **ONNX Inference** — Models exported to ONNX for blazing-fast runtime inference
- 🖥️ **Cross-platform** — Runs on Windows (PowerShell) and Linux (systemd)

---

## 🏗️ Architecture

AIOL is built as **7 independent microservices**, each with a single responsibility:

```
┌─────────────────────────────────────────────────────────────┐
│                        Your System                          │
└──────────────────────────┬──────────────────────────────────┘
                           │
              ┌────────────▼────────────┐
              │   📡 Telemetry Service  │  :8001
              │  CPU · RAM · Disk · Net │
              └────────────┬────────────┘
                           │
              ┌────────────▼────────────┐
              │    🧠 AI Engine         │  :8002
              │  Anomaly · Prediction   │
              └────────────┬────────────┘
                           │
              ┌────────────▼────────────┐
              │  ⚡ Decision Engine     │  :8003
              │   Rules · AI Actions   │
              └──────┬──────────┬───────┘
                     │          │
        ┌────────────▼──┐  ┌────▼────────────┐
        │ 🔧 Self-Heal  │  │ 🔒 Security     │
        │    :8004      │  │    Guard :8005  │
        └───────────────┘  └─────────────────┘
                     │
        ┌────────────▼──────────────┐
        │  🔄 Update Intelligence   │  :8006
        └────────────┬──────────────┘
                     │
        ┌────────────▼──────────────┐
        │    📊 Dashboard API       │  :8080
        └───────────────────────────┘
```

### Service Overview

| Service | Port | Responsibility |
|---|---|---|
| 📡 **Telemetry** | 8001 | Collects live system metrics every second |
| 🧠 **AI Engine** | 8002 | Anomaly detection & predictive forecasting |
| ⚡ **Decision Engine** | 8003 | Evaluates data and triggers automated actions |
| 🔧 **Self-Heal** | 8004 | Executes remediation — restarts, cleanups, rebalancing |
| 🔒 **Security Guard** | 8005 | Monitors for threats and suspicious behavior |
| 🔄 **Update Intelligence** | 8006 | Smart update scheduling based on load trends |
| 📊 **Dashboard** | 8080 | Real-time web UI for full system visibility |

---

## 🛠️ Tech Stack

### Core
| Technology | Version | Purpose |
|---|---|---|
| **Python** | 3.10+ | Primary language |
| **FastAPI** | 0.134+ | REST API framework for all services |
| **Uvicorn** | 0.27+ | ASGI web server |
| **httpx** | 0.27+ | Async HTTP client for inter-service communication |

### AI / Machine Learning
| Technology | Version | Purpose |
|---|---|---|
| **PyTorch** | 2.10+ | Neural network training & inference |
| **scikit-learn** | 1.8+ | Anomaly detection models |
| **ONNX** | 1.20+ | Model export format |
| **ONNX Runtime** | 1.24+ | Fast model inference at runtime |
| **skl2onnx** | 1.20+ | Convert sklearn models to ONNX |
| **NumPy** | 2.2+ | Numerical computing |
| **Pandas** | 2.2+ | Data manipulation & analysis |
| **joblib** | 1.3+ | Model serialization |

### Data & Storage
| Technology | Version | Purpose |
|---|---|---|
| **SQLite + aiosqlite** | 0.22+ | Async local database for telemetry history |

### Utilities
| Technology | Version | Purpose |
|---|---|---|
| **psutil** | 5.9+ | System metrics (CPU, RAM, disk, network) |
| **APScheduler** | 3.10+ | Background task scheduling |
| **aiofiles** | 23.2+ | Async file I/O |
| **Loguru** | 0.7+ | Structured logging |
| **Rich** | 13.7+ | Beautiful terminal output |
| **PyYAML** | 6.0+ | Configuration file parsing |
| **python-dotenv** | 1.0+ | Environment variable management |

---

## 🚀 Getting Started

### Prerequisites

- **Python 3.10+** — [Download here](https://python.org/downloads)
- **Windows 10/11** or **Ubuntu/Debian/Fedora**
- 4GB RAM minimum (8GB recommended for PyTorch)

### Windows

```powershell
# Clone the repo
git clone https://github.com/your-username/aiol.git
cd aiol

# Run — it auto-creates venv, installs dependencies, and starts all services
.\start_windows.ps1
```

That's it. The script handles everything automatically.

### Linux

```bash
# Clone the repo
git clone https://github.com/your-username/aiol.git
cd aiol

# Run setup (installs system deps, creates venv, registers systemd services)
sudo bash setup.sh
```

### First Run

On first launch, AIOL will:
1. ✅ Create a Python virtual environment
2. ✅ Install all dependencies (shows live progress)
3. ✅ Initialize the SQLite database
4. ✅ Start all 7 services in the correct order
5. ✅ Open the dashboard at **http://localhost:8080**

---

## 📊 Dashboard

Once running, open your browser and go to:

```
http://localhost:8080
```

The dashboard shows:
- Live CPU, RAM, disk, and network graphs
- AI anomaly scores in real time
- Active decisions and actions taken
- Security alerts
- Service health status

---

## 🧠 How the AI Works

```
1. COLLECT   →  Telemetry gathers thousands of data points/sec
                (CPU%, RAM%, processes, network bytes, etc.)

2. TRAIN     →  AI Engine trains a PyTorch neural network
                on historical telemetry to learn "normal"

3. EXPORT    →  Trained model is exported to ONNX format
                for fast, lightweight inference

4. DETECT    →  Every few seconds, live data is scored:
                0.0 = normal  |  1.0 = anomaly

5. DECIDE    →  Decision Engine evaluates the score + rules
                and triggers the appropriate service

6. ACT       →  Self-Heal fixes it / Security Guard blocks it
                — automatically, no human needed
```

---

## 📁 Project Structure

```
aiol/
├── telemetry/          # System metrics collection service
├── ai_engine/          # ML models, training, ONNX inference
│   └── models/         # Anomaly detector, predictor
├── decision_engine/    # Rules engine + AI-driven decisions
├── self_heal/          # Automated remediation actions
├── security_guard/     # Threat detection & response
├── update_intelligence/# Smart update scheduling
├── dashboard/          # FastAPI web dashboard
├── core/               # Shared database, config, compat
├── shared/             # Common utilities
├── config/             # system.yaml, policies.yaml
├── requirements.txt    # All Python dependencies
├── start_windows.ps1   # Windows one-click launcher
└── setup.sh            # Linux setup script
```

---

## 🔌 API Endpoints

Each service exposes a REST API:

```
GET  http://localhost:8001/snapshot      # Live telemetry data
GET  http://localhost:8002/health        # AI Engine status
GET  http://localhost:8002/anomaly       # Current anomaly score
GET  http://localhost:8003/decisions     # Recent decisions
GET  http://localhost:8004/actions       # Self-heal actions log
GET  http://localhost:8005/alerts        # Security alerts
GET  http://localhost:8006/updates       # Pending updates
GET  http://localhost:8080               # Web dashboard
```

---

## ⚙️ Configuration

Edit `config/system.yaml` to tune AIOL behavior:

```yaml
# Anomaly detection sensitivity (0.0 - 1.0)
ai_engine:
  anomaly_threshold: 0.75

# Self-heal triggers
self_heal:
  cpu_threshold: 90      # % before action
  memory_threshold: 85   # % before cleanup

# Security monitoring
security_guard:
  scan_interval: 30      # seconds
```

---

## 📋 Requirements

```
Python 3.10+
fastapi >= 0.134.0
uvicorn[standard] >= 0.27.1
torch >= 2.10.0
scikit-learn >= 1.8.0
onnxruntime >= 1.24.2
psutil >= 5.9.8
aiosqlite >= 0.22.1
loguru >= 0.7.2
```
> Full list in [requirements.txt](requirements.txt)

---

## 🤝 Contributing

Contributions are welcome!

1. Fork the repo
2. Create your branch (`git checkout -b feature/amazing-feature`)
3. Commit your changes (`git commit -m 'Add amazing feature'`)
4. Push to the branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

---

## 👤 Author

Built with ❤️ — feel free to connect on [LinkedIn]([https://linkedin.com](https://www.linkedin.com/in/mahesh-jaiswal-3b40611bb/))

---

<div align="center">

**⭐ If you found this project useful, please give it a star!**

</div>
