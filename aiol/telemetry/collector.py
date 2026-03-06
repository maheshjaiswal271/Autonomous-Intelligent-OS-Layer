"""
AIOL Telemetry Collector
Gathers real-time system metrics using psutil (cross-platform for dev,
Linux production adds eBPF hooks via /proc and netlink).

Collected every N seconds (default 5s from config.yaml).
"""
import os
import time
import psutil
from typing import Dict, List, Any
from loguru import logger


def collect_system() -> Dict[str, Any]:
    """
    Collect a full system telemetry snapshot.
    Returns structured dict matching the DB schema.
    """
    ts = time.time()

    # ── CPU ──────────────────────────────────────────────────────────────────
    cpu_percent = psutil.cpu_percent(interval=0)   # non-blocking; uses cached value
    cpu_freq = psutil.cpu_freq()
    cpu_count = psutil.cpu_count()

    # ── Memory ───────────────────────────────────────────────────────────────
    mem = psutil.virtual_memory()
    swap = psutil.swap_memory()

    # ── Disk I/O ─────────────────────────────────────────────────────────────
    try:
        disk_io = psutil.disk_io_counters()
        disk_read_mb = round(disk_io.read_bytes / 1e6, 2)
        disk_write_mb = round(disk_io.write_bytes / 1e6, 2)
    except Exception:
        disk_read_mb = disk_write_mb = 0.0

    disk_usage = {}
    for part in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(part.mountpoint)
            disk_usage[part.mountpoint] = {
                "total_gb": round(u.total / 1e9, 1),
                "used_gb":  round(u.used / 1e9, 1),
                "percent":  u.percent,
            }
        except PermissionError:
            pass

    # ── Network ──────────────────────────────────────────────────────────────
    try:
        net_io = psutil.net_io_counters()
        net_sent_mb = round(net_io.bytes_sent / 1e6, 2)
        net_recv_mb = round(net_io.bytes_recv / 1e6, 2)
    except Exception:
        net_sent_mb = net_recv_mb = 0.0

    # ── Load Average (Linux only) ─────────────────────────────────────────────
    try:
        load_avg = list(os.getloadavg())
    except AttributeError:
        load_avg = [0.0, 0.0, 0.0]

    # ── Temperatures (Linux/hardware dependent) ───────────────────────────────
    temperatures = {}
    try:
        temps = psutil.sensors_temperatures()
        if temps:
            for name, entries in temps.items():
                temperatures[name] = [
                    {"label": e.label, "current": e.current, "high": e.high}
                    for e in entries
                ]
    except AttributeError:
        pass

    # ── System Boot ──────────────────────────────────────────────────────────
    boot_time = psutil.boot_time()
    uptime_hours = round((ts - boot_time) / 3600, 1)

    return {
        "timestamp":     ts,
        "cpu":           cpu_percent,
        "cpu_count":     cpu_count,
        "cpu_freq_mhz":  round(cpu_freq.current, 0) if cpu_freq else 0,
        "memory":        mem.percent,
        "mem_used_gb":   round(mem.used / 1e9, 2),
        "mem_total_gb":  round(mem.total / 1e9, 2),
        "swap_percent":  swap.percent,
        "disk_read_mb":  disk_read_mb,
        "disk_write_mb": disk_write_mb,
        "disk_usage":    disk_usage,
        "net_sent_mb":   net_sent_mb,
        "net_recv_mb":   net_recv_mb,
        "load_avg":      load_avg,
        "temperatures":  temperatures,
        "uptime_hours":  uptime_hours,
        "process_count": len(psutil.pids()),
        "anomalies":     [],       # Filled in by AI engine
    }


def collect_processes(top_n: int = 15) -> List[Dict[str, Any]]:
    """
    Collect top-N processes sorted by CPU usage.
    Uses only lightweight attrs to keep psutil fast on Windows.
    """
    # Ignore Windows system pseudo-processes that show false CPU spikes
    _ignored_pids  = {0, 4}
    _ignored_names = {"system idle process", "system", "registry", "memory compression"}
    cpu_count = psutil.cpu_count() or 1

    procs = []
    for proc in psutil.process_iter(
        ["pid", "name", "cpu_percent", "memory_percent", "status", "username", "num_threads"]
    ):
        try:
            info = proc.info
            pid  = info["pid"]
            name = (info["name"] or "unknown")
            if pid in _ignored_pids or name.lower() in _ignored_names:
                continue
            # On Windows psutil already returns 0-100% total (not per-core)
            # On Linux it can exceed 100% (e.g. 200% = 2 full cores), so cap at 100
            raw_cpu = info["cpu_percent"] or 0
            cpu     = round(min(raw_cpu, 100.0), 2)
            procs.append({
                "pid":         pid,
                "name":        name,
                "cpu_percent": cpu,
                "mem_percent": round(info["memory_percent"] or 0, 2),
                "status":      info["status"] or "unknown",
                "username":    (info["username"] or "?").split("\\")[-1],  # strip domain on Windows
                "threads":     info["num_threads"] or 0,
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    procs.sort(key=lambda p: p["cpu_percent"], reverse=True)
    return procs[:top_n]


def collect_network_connections() -> List[Dict]:
    """
    Snapshot of active network connections.
    Used by security guard for suspicious traffic detection.
    """
    connections = []
    try:
        for conn in psutil.net_connections(kind="inet"):
            connections.append({
                "fd":     conn.fd,
                "family": str(conn.family),
                "type":   str(conn.type),
                "laddr":  f"{conn.laddr.ip}:{conn.laddr.port}" if conn.laddr else "",
                "raddr":  f"{conn.raddr.ip}:{conn.raddr.port}" if conn.raddr else "",
                "status": conn.status,
                "pid":    conn.pid,
            })
    except psutil.AccessDenied:
        logger.warning("Access denied reading network connections (run as root for full data)")
    return connections


def collect_open_files(pid: int) -> List[str]:
    """Return list of files opened by a specific PID."""
    try:
        proc = psutil.Process(pid)
        return [f.path for f in proc.open_files()]
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return []


def detect_zombie_processes() -> List[Dict]:
    """Find zombie/defunct processes that should be cleaned."""
    zombies = []
    for proc in psutil.process_iter(["pid", "name", "status", "ppid"]):
        try:
            if proc.info["status"] == psutil.STATUS_ZOMBIE:
                zombies.append(proc.info)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return zombies


def get_system_summary() -> Dict:
    """Quick summary for health checks."""
    cpu = psutil.cpu_percent(interval=0.1)
    mem = psutil.virtual_memory()
    return {
        "healthy": cpu < 95 and mem.percent < 95,
        "cpu": cpu,
        "memory": mem.percent,
        "timestamp": time.time(),
    }
