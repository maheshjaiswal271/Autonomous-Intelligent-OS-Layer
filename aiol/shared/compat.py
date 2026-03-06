"""
AIOL Windows/Linux Compatibility Layer
Provides safe cross-platform wrappers so the system runs
on Windows for development/testing without crashing.

On Linux: full functionality (kill, renice, freeze, etc.)
On Windows: monitoring, AI, dashboard all work fully;
            OS-manipulation actions gracefully no-op with a message.
"""
import os
import sys
import signal
from typing import Tuple

IS_WINDOWS = sys.platform == "win32"
IS_LINUX   = sys.platform == "linux"


# ── Signal constants (SIGSTOP / SIGCONT don't exist on Windows) ────────────
SIGTERM = signal.SIGTERM
SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)   # fallback on Windows
SIGSTOP = getattr(signal, "SIGSTOP", None)             # None on Windows
SIGCONT = getattr(signal, "SIGCONT", None)             # None on Windows
SIGCHLD = getattr(signal, "SIGCHLD", None)             # None on Windows


def send_signal(pid: int, sig) -> Tuple[bool, str]:
    """Cross-platform signal sender. Gracefully skips unsupported signals."""
    if sig is None:
        return False, f"Signal not supported on {sys.platform} (Windows)"
    try:
        os.kill(pid, sig)
        return True, f"Signal {sig} sent to PID {pid}"
    except (ProcessLookupError, PermissionError) as e:
        return False, str(e)


def set_process_priority(pid: int, nice_value: int) -> Tuple[bool, str]:
    """Cross-platform priority adjustment."""
    if IS_WINDOWS:
        try:
            import psutil
            p = psutil.Process(pid)
            # Windows priority classes mapped from nice value
            if nice_value >= 15:
                p.nice(psutil.IDLE_PRIORITY_CLASS)
            elif nice_value >= 10:
                p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
            else:
                p.nice(psutil.NORMAL_PRIORITY_CLASS)
            return True, f"Priority adjusted for PID {pid} (nice={nice_value})"
        except Exception as e:
            return False, str(e)
    else:
        try:
            os.setpriority(os.PRIO_PROCESS, pid, nice_value)
            return True, f"Reniced PID {pid} to {nice_value}"
        except Exception as e:
            return False, str(e)


def kill_process_safe(pid: int, name: str = "") -> Tuple[bool, str]:
    """Cross-platform process termination."""
    try:
        import psutil
        p = psutil.Process(pid)
        p.terminate()   # SIGTERM on Linux, TerminateProcess on Windows
        return True, f"Terminated PID {pid} ({name})"
    except Exception as e:
        return False, str(e)


def log_path(filename: str) -> str:
    """Return appropriate log path for current OS."""
    if IS_WINDOWS:
        log_dir = os.path.join(os.path.dirname(__file__), "..", "logs")
        os.makedirs(log_dir, exist_ok=True)
        return os.path.join(log_dir, filename)
    else:
        return f"/var/log/aiol/{filename}"


def data_path(filename: str) -> str:
    """Return appropriate data path for current OS."""
    if IS_WINDOWS:
        data_dir = os.path.join(os.path.dirname(__file__), "..", "data")
        os.makedirs(data_dir, exist_ok=True)
        return os.path.join(data_dir, filename)
    else:
        return f"/var/lib/aiol/{filename}"
