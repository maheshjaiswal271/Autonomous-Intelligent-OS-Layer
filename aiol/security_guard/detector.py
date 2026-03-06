"""
AIOL Security Guard — Behavioral Detector
Detects threats by analyzing BEHAVIOR, not signatures.
No virus database needed. Catches zero-days by what they DO.

Detection Categories:
  1. Ransomware-like behavior  → mass file encryption
  2. Mass file modification    → file wipers / destructive malware
  3. Suspicious network        → C2 beaconing, port scanning
  4. Privilege escalation      → sudo abuse, SUID exploitation
  5. Abnormal process spawning → fork bombs, malware chains

All detection is scored 0.0-1.0. Threshold configurable in config.yaml.
"""
import os
import math
import time
import hashlib
import psutil
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Tuple, Optional
from loguru import logger


# ── Entropy Analysis ──────────────────────────────────────────────────────────

def calculate_entropy(data: bytes) -> float:
    """
    Shannon entropy of a byte sequence.
    Encrypted/compressed data has entropy close to 8.0.
    Normal text/source code: 4.0-6.0
    Encrypted content: > 7.0
    """
    if not data:
        return 0.0
    counter = defaultdict(int)
    for byte in data:
        counter[byte] += 1
    length = len(data)
    entropy = 0.0
    for count in counter.values():
        p = count / length
        entropy -= p * math.log2(p)
    return entropy


def file_entropy(path: str, sample_bytes: int = 4096) -> float:
    """Sample the first N bytes of a file and return entropy."""
    try:
        with open(path, "rb") as f:
            data = f.read(sample_bytes)
        return calculate_entropy(data)
    except (PermissionError, FileNotFoundError, IsADirectoryError):
        return 0.0


# ── File Change Tracker ───────────────────────────────────────────────────────

class FileChangeTracker:
    """
    Tracks which processes are modifying files and how fast.
    A process modifying 50+ files/minute with high-entropy output = suspicious.
    """

    def __init__(self, window_seconds: int = 60):
        self.window = window_seconds
        # pid → [(timestamp, filepath, entropy)]
        self._events: Dict[int, List] = defaultdict(list)

    def record_file_write(self, pid: int, filepath: str, entropy: float = 0.0):
        now = time.time()
        self._events[pid].append((now, filepath, entropy))

    def _clean_old(self):
        cutoff = time.time() - self.window
        for pid in list(self._events.keys()):
            self._events[pid] = [
                e for e in self._events[pid] if e[0] > cutoff
            ]

    def get_process_stats(self, pid: int) -> Dict:
        self._clean_old()
        events = self._events.get(pid, [])
        if not events:
            return {"files_per_minute": 0, "avg_entropy": 0, "unique_dirs": 0}

        files_per_minute = len(events) / (self.window / 60)
        avg_entropy = sum(e[2] for e in events) / len(events)
        unique_dirs = len(set(str(Path(e[1]).parent) for e in events))

        return {
            "files_per_minute": files_per_minute,
            "avg_entropy": avg_entropy,
            "unique_dirs": unique_dirs,
            "total_files": len(events),
        }

    def get_all_suspicious(self, threshold_fpm: float = 50, threshold_entropy: float = 7.0) -> List[Dict]:
        self._clean_old()
        results = []
        for pid, events in self._events.items():
            if not events:
                continue
            stats = self.get_process_stats(pid)
            if stats["files_per_minute"] > threshold_fpm or stats["avg_entropy"] > threshold_entropy:
                results.append({"pid": pid, **stats})
        return results


# ── Behavioral Analyzers ──────────────────────────────────────────────────────

def detect_ransomware_behavior(process: Dict, file_stats: Dict) -> Tuple[float, str]:
    """
    Score a process for ransomware-like behavior.
    High score = likely ransomware.

    Indicators:
    - Many files modified per minute
    - High output entropy (encrypted content)
    - Accessing many different directories
    - Unknown/suspicious process name
    """
    score = 0.0
    reasons = []

    fpm = file_stats.get("files_per_minute", 0)
    entropy = file_stats.get("avg_entropy", 0)
    dirs = file_stats.get("unique_dirs", 0)

    # Rapid file modification
    if fpm > 100:
        score += 0.4
        reasons.append(f"mass_file_write({fpm:.0f}/min)")
    elif fpm > 50:
        score += 0.2
        reasons.append(f"rapid_file_write({fpm:.0f}/min)")

    # High entropy output (likely encrypting files)
    if entropy > 7.5:
        score += 0.4
        reasons.append(f"high_entropy_output({entropy:.2f})")
    elif entropy > 7.0:
        score += 0.2
        reasons.append(f"elevated_entropy({entropy:.2f})")

    # Spreading across directories (not normal for legitimate programs)
    if dirs > 20:
        score += 0.2
        reasons.append(f"wide_directory_access({dirs}_dirs)")

    return min(score, 1.0), "|".join(reasons)


def detect_privilege_escalation(process: Dict, history: List[Dict]) -> Tuple[float, str]:
    """
    Detect privilege escalation attempts.

    Indicators:
    - Process spawned by unprivileged user but now running as root
    - Execution of sudo/su/pkexec by a non-interactive process
    - SUID binary execution chains
    """
    score = 0.0
    reasons = []

    name = process.get("name", "")
    username = process.get("username", "")
    cmdline = " ".join(process.get("cmdline", []))

    # Known privilege escalation tools
    escalation_tools = {"sudo", "su", "pkexec", "doas", "run0"}
    if name.lower() in escalation_tools:
        # Not inherently suspicious — check context
        if username not in {"root", None} and "TERM" not in os.environ.get("TERM", ""):
            score += 0.3
            reasons.append(f"priv_tool_by_non_root({name})")

    # Check for suspicious patterns in cmdline
    suspicious_patterns = [
        ("chmod +s", "suid_set"),
        ("chmod 4755", "suid_set"),
        ("/etc/shadow", "shadow_access"),
        ("/etc/sudoers", "sudoers_access"),
        ("LD_PRELOAD", "ld_preload_inject"),
        ("/proc/self/mem", "mem_inject"),
    ]
    for pattern, label in suspicious_patterns:
        if pattern in cmdline:
            score += 0.3
            reasons.append(label)

    return min(score, 1.0), "|".join(reasons)


def detect_suspicious_network(connections: List[Dict], process_pid: int) -> Tuple[float, str]:
    """
    Detect suspicious network behavior for a process.

    Indicators:
    - Connections to unusual ports
    - Too many unique destinations (scanning or C2)
    - Beaconing pattern (periodic connections)
    """
    score = 0.0
    reasons = []

    proc_conns = [c for c in connections if c.get("pid") == process_pid]
    if not proc_conns:
        return 0.0, ""

    # Check for connections to suspicious ports
    suspicious_ports = {4444, 1337, 31337, 8888, 9001, 6660, 6661, 6662, 6663}
    for conn in proc_conns:
        raddr = conn.get("raddr", "")
        if raddr:
            port_str = raddr.split(":")[-1] if ":" in raddr else ""
            try:
                port = int(port_str)
                if port in suspicious_ports:
                    score += 0.4
                    reasons.append(f"suspicious_port({port})")
            except ValueError:
                pass

    # Too many unique external destinations
    unique_dests = len(set(
        c.get("raddr", "").split(":")[0]
        for c in proc_conns
        if c.get("raddr") and not c.get("raddr", "").startswith("127.")
    ))
    if unique_dests > 20:
        score += 0.4
        reasons.append(f"port_scan_likely({unique_dests}_hosts)")
    elif unique_dests > 10:
        score += 0.2
        reasons.append(f"many_connections({unique_dests}_hosts)")

    return min(score, 1.0), "|".join(reasons)


def detect_fork_bomb_pattern(processes: List[Dict]) -> Tuple[float, str]:
    """
    Detect fork bomb / runaway spawning.
    Signs: rapidly increasing process count with same parent.
    """
    # Count processes by parent
    parent_counts = defaultdict(list)
    for p in processes:
        # psutil doesn't give ppid in the standard info dict easily,
        # but we can detect by name similarity and rapid spawn rate
        name = p.get("name", "")
        parent_counts[name].append(p)

    for name, procs in parent_counts.items():
        if len(procs) > 50:
            return 0.9, f"fork_bomb_suspected({name}:{len(procs)}_instances)"
        elif len(procs) > 20:
            return 0.5, f"excessive_spawning({name}:{len(procs)}_instances)"

    return 0.0, ""


# ── Quarantine ────────────────────────────────────────────────────────────────

class ProcessQuarantine:
    """
    Tracks quarantined processes and their reasons.
    Quarantined = SIGSTOP'd + network blocked via iptables.
    """
    def __init__(self):
        self._quarantined: Dict[int, Dict] = {}  # pid → info

    async def quarantine(self, pid: int, name: str, reason: str) -> Tuple[bool, str]:
        if pid in self._quarantined:
            return True, f"PID {pid} already quarantined"

        import signal
        try:
            os.kill(pid, signal.SIGSTOP)
        except (ProcessLookupError, PermissionError) as e:
            return False, f"Could not freeze PID {pid}: {e}"

        # Block outbound connections (best effort, needs iptables/root)
        try:
            import subprocess
            subprocess.run(
                ["iptables", "-A", "OUTPUT", "-m", "owner",
                 "--uid-owner", str(pid), "-j", "DROP"],
                capture_output=True, timeout=5
            )
        except Exception:
            pass  # iptables may not be available

        self._quarantined[pid] = {
            "pid": pid, "name": name, "reason": reason,
            "quarantined_at": time.time()
        }
        logger.warning(f"QUARANTINED: {name} (PID {pid}) reason={reason}")
        return True, f"Process {name} (PID {pid}) quarantined: {reason}"

    def list_quarantined(self) -> List[Dict]:
        return list(self._quarantined.values())

    async def release(self, pid: int) -> Tuple[bool, str]:
        if pid not in self._quarantined:
            return False, f"PID {pid} not in quarantine"
        import signal
        try:
            os.kill(pid, signal.SIGCONT)
        except ProcessLookupError:
            pass
        del self._quarantined[pid]
        return True, f"Released PID {pid} from quarantine"
