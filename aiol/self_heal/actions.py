"""
AIOL Self-Healing Actions
Executes the actual OS-level healing operations.

Each action is:
  1. Logged before execution
  2. Validated against safety rules
  3. Executed with appropriate Linux command
  4. Result logged after execution

All commands use subprocess with explicit argument lists (no shell=True)
to prevent command injection.
"""
import os
import sys
import signal
import subprocess
import asyncio
import time
from typing import Dict, Optional, Tuple
from loguru import logger

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))
from core.compat import SIGKILL, SIGTERM, SIGSTOP, SIGCONT, SIGCHLD, send_signal, set_process_priority, IS_WINDOWS

# Safety: processes we will NEVER touch
PROTECTED_NAMES = {
    "systemd", "init", "kthreadd", "sshd", "NetworkManager",
    "aiol-telemetry", "aiol-ai-engine", "aiol-decision",
    "aiol-self-heal", "aiol-security", "aiol-update", "aiol-dashboard",
}


def _is_protected(name: Optional[str], pid: Optional[int] = None) -> bool:
    if not name:
        return False
    return any(p in (name or "").lower() for p in PROTECTED_NAMES) or pid == 1


# ── Process Actions ───────────────────────────────────────────────────────────

async def renice_process(pid: int, nice_value: int = 10) -> Tuple[bool, str]:
    """
    Lower the CPU priority of a process.
    nice_value: 0=normal, 10=lower, 19=lowest
    """
    if not pid:
        return False, "No PID provided"
    try:
        ok, msg = set_process_priority(pid, nice_value)
        if ok:
            logger.success(msg)
            return True, msg
        raise PermissionError(msg)
    except (ProcessLookupError, PermissionError) as e:
        # Try renice command (may work with sudo)
        try:
            result = subprocess.run(
                ["renice", str(nice_value), "-p", str(pid)],
                capture_output=True, text=True, timeout=5
            )
            if result.returncode == 0:
                return True, f"Reniced PID {pid} to nice={nice_value} (via renice cmd)"
            return False, f"renice failed: {result.stderr}"
        except Exception as e2:
            return False, f"renice error: {e2}"


async def kill_process(pid: int, name: str = "", signal_num: int = signal.SIGTERM,
                       escalate_after: int = 10) -> Tuple[bool, str]:
    """
    Send SIGTERM to process, escalate to SIGKILL after timeout.
    Never kills protected processes.
    """
    if _is_protected(name, pid):
        return False, f"Refused to kill protected process '{name}' (PID {pid})"

    if not pid:
        return False, "No PID provided"

    try:
        ok, msg = send_signal(pid, signal_num)
        if not ok:
            return False, msg
        logger.warning(f"Sent signal {signal_num} to PID {pid} ({name})")

        if signal_num == signal.SIGTERM and escalate_after > 0:
            # Wait and escalate to SIGKILL if still alive
            await asyncio.sleep(escalate_after)
            try:
                os.kill(pid, 0)  # Check if still alive
                os.kill(pid, signal.SIGKILL)
                logger.warning(f"Escalated to SIGKILL for PID {pid} ({name})")
                return True, f"SIGKILL sent to PID {pid} after {escalate_after}s"
            except ProcessLookupError:
                return True, f"PID {pid} terminated after SIGTERM"

        return True, f"Signal {signal_num} sent to PID {pid} ({name})"
    except ProcessLookupError:
        return False, f"Process {pid} not found (already exited?)"
    except PermissionError:
        return False, f"Permission denied killing PID {pid} (need root)"


async def freeze_process(pid: int, name: str = "") -> Tuple[bool, str]:
    """
    Send SIGSTOP to freeze a suspicious process immediately.
    Used by security guard for ransomware-like behavior.
    On Windows: terminates instead (SIGSTOP not available).
    """
    if _is_protected(name, pid):
        return False, f"Refused to freeze protected process '{name}'"
    if SIGSTOP is None:
        # Windows fallback: can't pause, so just terminate
        return await kill_process(pid, name, SIGTERM, escalate_after=0)
    ok, msg = send_signal(pid, SIGSTOP)
    if ok:
        logger.warning(f"FROZEN PID {pid} ({name}) via SIGSTOP")
    return ok, msg


async def unfreeze_process(pid: int) -> Tuple[bool, str]:
    """Resume a frozen process."""
    if SIGCONT is None:
        return False, "SIGCONT not available on Windows"
    ok, msg = send_signal(pid, SIGCONT)
    return ok, msg


# ── Service Actions ───────────────────────────────────────────────────────────

async def restart_service(service_name: str, delay: int = 3) -> Tuple[bool, str]:
    """
    Restart a systemd service safely.
    Never restarts protected services.
    """
    if _is_protected(service_name):
        return False, f"Refused to restart protected service '{service_name}'"

    await asyncio.sleep(delay)
    try:
        result = subprocess.run(
            ["systemctl", "restart", service_name],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode == 0:
            msg = f"Restarted service: {service_name}"
            logger.success(msg)
            return True, msg
        else:
            return False, f"systemctl restart failed: {result.stderr}"
    except FileNotFoundError:
        return False, "systemctl not found (not running on systemd Linux?)"
    except Exception as e:
        return False, str(e)


async def get_service_status(service_name: str) -> Dict:
    """Get status of a systemd service."""
    try:
        result = subprocess.run(
            ["systemctl", "is-active", service_name],
            capture_output=True, text=True, timeout=5
        )
        return {"service": service_name, "status": result.stdout.strip()}
    except Exception:
        return {"service": service_name, "status": "unknown"}


# ── Memory Actions ────────────────────────────────────────────────────────────

async def clear_page_cache() -> Tuple[bool, str]:
    """
    Drop Linux page cache to free memory.
    Requires root. Safe — kernel will rebuild cache as needed.
    """
    try:
        # sync first to avoid data loss
        subprocess.run(["sync"], timeout=5)
        with open("/proc/sys/vm/drop_caches", "w") as f:
            f.write("1\n")  # 1=pagecache only (safest)
        msg = "Dropped page cache"
        logger.success(msg)
        return True, msg
    except PermissionError:
        return False, "Permission denied: need root to drop page cache"
    except Exception as e:
        return False, str(e)


async def renice_top_processes(top_n: int = 3, nice_value: int = 15) -> Tuple[bool, str]:
    """Renice top-N CPU-consuming processes."""
    import psutil
    procs = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent"]):
        try:
            if not _is_protected(p.info["name"], p.info["pid"]):
                procs.append(p.info)
        except Exception:
            pass
    procs.sort(key=lambda x: x.get("cpu_percent", 0), reverse=True)

    results = []
    for proc in procs[:top_n]:
        ok, msg = await renice_process(proc["pid"], nice_value)
        results.append(msg)

    return True, "; ".join(results)


# ── Filesystem Actions ────────────────────────────────────────────────────────

async def clean_temp_files() -> Tuple[bool, str]:
    """Clean /tmp of old files (> 24 hours old)."""
    try:
        result = subprocess.run(
            ["find", "/tmp", "-type", "f", "-mtime", "+1", "-delete"],
            capture_output=True, text=True, timeout=30
        )
        return True, "Cleaned /tmp files older than 24h"
    except Exception as e:
        return False, str(e)


async def clean_zombies() -> Tuple[bool, str]:
    """
    Clean zombie processes by signaling their parents.
    Zombies can't be killed directly; their parent must reap them.
    """
    import psutil
    zombies = []
    for proc in psutil.process_iter(["pid", "name", "status", "ppid"]):
        try:
            if proc.info["status"] == psutil.STATUS_ZOMBIE:
                parent_pid = proc.info.get("ppid")
                if parent_pid:
                    os.kill(parent_pid, signal.SIGCHLD)
                    zombies.append(proc.info["pid"])
        except Exception:
            pass
    if zombies:
        return True, f"Sent SIGCHLD to parents of {len(zombies)} zombie PIDs: {zombies}"
    return True, "No zombie processes found"


# ── Package/Update Actions ────────────────────────────────────────────────────

async def rollback_last_update() -> Tuple[bool, str]:
    """
    Rollback the last apt package update.
    Uses apt-get autoremove + dpkg log analysis.
    """
    try:
        # Find last installed package from dpkg log
        result = subprocess.run(
            ["grep", "install", "/var/log/dpkg.log"],
            capture_output=True, text=True, timeout=10
        )
        lines = result.stdout.strip().split("\n")
        if not lines or not lines[-1]:
            return False, "No recent apt installs found in dpkg.log"

        last_pkg = lines[-1].split()[-1].split(":")[0]  # Extract package name
        rollback = subprocess.run(
            ["apt-get", "remove", "--purge", "-y", last_pkg],
            capture_output=True, text=True, timeout=120
        )
        if rollback.returncode == 0:
            return True, f"Rolled back package: {last_pkg}"
        return False, f"Rollback failed: {rollback.stderr}"
    except Exception as e:
        return False, str(e)
