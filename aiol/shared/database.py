"""
AIOL Shared Database Layer
SQLite-backed time-series telemetry store + event log.
All services read/write through this module.
"""
import json
import time
import asyncio
import aiosqlite
from pathlib import Path
from typing import List, Dict, Any, Optional
from loguru import logger

# Database files live in /var/lib/aiol/ on Linux or ./data/ in dev mode
_DB_PATH: Optional[Path] = None


def _get_db_path() -> Path:
    global _DB_PATH
    if _DB_PATH:
        return _DB_PATH
    # Try system path first; fall back to local ./data/
    system_path = Path("/var/lib/aiol")
    if system_path.exists() and os.access(str(system_path), os.W_OK):
        _DB_PATH = system_path / "aiol.db"
    else:
        local_path = Path(__file__).parent.parent / "data"
        local_path.mkdir(exist_ok=True)
        _DB_PATH = local_path / "aiol.db"
    return _DB_PATH


import os


async def init_db():
    """Create all tables if they don't exist."""
    db_path = _get_db_path()
    async with aiosqlite.connect(db_path) as db:
        await db.executescript("""
            -- Raw system telemetry snapshots
            CREATE TABLE IF NOT EXISTS telemetry (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp   REAL    NOT NULL,
                cpu_percent REAL,
                mem_percent REAL,
                disk_read   REAL,
                disk_write  REAL,
                net_sent    REAL,
                net_recv    REAL,
                load_1      REAL,
                load_5      REAL,
                load_15     REAL,
                process_count INTEGER,
                raw_json    TEXT
            );

            -- Per-process snapshots
            CREATE TABLE IF NOT EXISTS process_telemetry (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp   REAL    NOT NULL,
                pid         INTEGER,
                name        TEXT,
                cpu_percent REAL,
                mem_percent REAL,
                status      TEXT,
                username    TEXT,
                cmdline     TEXT
            );

            -- AI analysis results
            CREATE TABLE IF NOT EXISTS ai_analysis (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp       REAL    NOT NULL,
                analysis_type   TEXT,   -- 'anomaly' | 'crash_risk' | 'security'
                target          TEXT,   -- process name or 'system'
                score           REAL,
                is_anomaly      INTEGER,
                details         TEXT    -- JSON
            );

            -- Decision engine actions
            CREATE TABLE IF NOT EXISTS decisions (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp       REAL    NOT NULL,
                trigger_type    TEXT,
                target          TEXT,
                action          TEXT,
                action_params   TEXT,   -- JSON
                executed        INTEGER DEFAULT 0,
                result          TEXT,
                approved_by     TEXT DEFAULT 'ai'
            );

            -- Security events
            CREATE TABLE IF NOT EXISTS security_events (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp   REAL    NOT NULL,
                severity    TEXT,   -- 'low' | 'medium' | 'high' | 'critical'
                event_type  TEXT,
                target_pid  INTEGER,
                target_name TEXT,
                description TEXT,
                action_taken TEXT
            );

            -- System alerts (shown on dashboard)
            CREATE TABLE IF NOT EXISTS alerts (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp   REAL    NOT NULL,
                level       TEXT,   -- 'info' | 'warning' | 'critical'
                service     TEXT,
                message     TEXT,
                resolved    INTEGER DEFAULT 0
            );

            -- Indexes for fast time-range queries
            CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON telemetry(timestamp);
            CREATE INDEX IF NOT EXISTS idx_process_ts   ON process_telemetry(timestamp);
            CREATE INDEX IF NOT EXISTS idx_ai_ts        ON ai_analysis(timestamp);
            CREATE INDEX IF NOT EXISTS idx_decisions_ts ON decisions(timestamp);
            CREATE INDEX IF NOT EXISTS idx_alerts_ts    ON alerts(timestamp);
        """)
        await db.commit()
    logger.info(f"Database initialized at {db_path}")


async def insert_telemetry(data: Dict[str, Any]):
    async with aiosqlite.connect(_get_db_path()) as db:
        await db.execute("""
            INSERT INTO telemetry
              (timestamp, cpu_percent, mem_percent, disk_read, disk_write,
               net_sent, net_recv, load_1, load_5, load_15, process_count, raw_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            data.get("timestamp", time.time()),
            data.get("cpu"),
            data.get("memory"),
            data.get("disk_read_mb"),
            data.get("disk_write_mb"),
            data.get("net_sent_mb"),
            data.get("net_recv_mb"),
            data.get("load_avg", [0, 0, 0])[0],
            data.get("load_avg", [0, 0, 0])[1],
            data.get("load_avg", [0, 0, 0])[2],
            data.get("process_count"),
            json.dumps(data)
        ))
        await db.commit()


async def insert_process_telemetry(processes: List[Dict]):
    async with aiosqlite.connect(_get_db_path()) as db:
        now = time.time()
        await db.executemany("""
            INSERT INTO process_telemetry
              (timestamp, pid, name, cpu_percent, mem_percent, status, username, cmdline)
            VALUES (?,?,?,?,?,?,?,?)
        """, [
            (now, p.get("pid"), p.get("name"), p.get("cpu_percent"),
             p.get("mem_percent"), p.get("status"), p.get("username"),
             " ".join(p.get("cmdline", []))[:500])
            for p in processes
        ])
        await db.commit()


async def get_recent_telemetry(minutes: int = 30) -> List[Dict]:
    since = time.time() - (minutes * 60)
    async with aiosqlite.connect(_get_db_path()) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM telemetry WHERE timestamp > ? ORDER BY timestamp ASC",
            (since,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def get_latest_telemetry() -> Optional[Dict]:
    async with aiosqlite.connect(_get_db_path()) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM telemetry ORDER BY timestamp DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None


async def insert_ai_analysis(data: Dict):
    async with aiosqlite.connect(_get_db_path()) as db:
        await db.execute("""
            INSERT INTO ai_analysis
              (timestamp, analysis_type, target, score, is_anomaly, details)
            VALUES (?,?,?,?,?,?)
        """, (
            time.time(), data["type"], data["target"],
            data["score"], int(data["is_anomaly"]),
            json.dumps(data.get("details", {}))
        ))
        await db.commit()


async def insert_decision(data: Dict):
    async with aiosqlite.connect(_get_db_path()) as db:
        await db.execute("""
            INSERT INTO decisions
              (timestamp, trigger_type, target, action, action_params, executed, approved_by)
            VALUES (?,?,?,?,?,?,?)
        """, (
            time.time(), data["trigger"], data["target"],
            data["action"], json.dumps(data.get("params", {})),
            int(data.get("executed", False)), data.get("approved_by", "ai")
        ))
        await db.commit()


async def insert_security_event(data: Dict):
    async with aiosqlite.connect(_get_db_path()) as db:
        await db.execute("""
            INSERT INTO security_events
              (timestamp, severity, event_type, target_pid, target_name, description, action_taken)
            VALUES (?,?,?,?,?,?,?)
        """, (
            time.time(), data["severity"], data["event_type"],
            data.get("pid"), data.get("name"),
            data["description"], data.get("action_taken", "none")
        ))
        await db.commit()


async def insert_alert(service: str, level: str, message: str):
    async with aiosqlite.connect(_get_db_path()) as db:
        await db.execute(
            "INSERT INTO alerts (timestamp, level, service, message) VALUES (?,?,?,?)",
            (time.time(), level, service, message)
        )
        await db.commit()


async def get_recent_alerts(limit: int = 50) -> List[Dict]:
    async with aiosqlite.connect(_get_db_path()) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM alerts ORDER BY timestamp DESC LIMIT ?", (limit,)
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]


async def get_dashboard_summary() -> Dict:
    """Aggregate stats for the dashboard."""
    async with aiosqlite.connect(_get_db_path()) as db:
        db.row_factory = aiosqlite.Row
        # Latest telemetry
        async with db.execute(
            "SELECT * FROM telemetry ORDER BY timestamp DESC LIMIT 1"
        ) as c:
            latest = dict(await c.fetchone() or {})

        # Unresolved alerts count
        async with db.execute(
            "SELECT COUNT(*) as cnt FROM alerts WHERE resolved=0"
        ) as c:
            alert_count = (await c.fetchone())["cnt"]

        # Recent decisions
        async with db.execute(
            "SELECT COUNT(*) as cnt FROM decisions WHERE timestamp > ?",
            (time.time() - 3600,)
        ) as c:
            decisions_1h = (await c.fetchone())["cnt"]

        # Security events last 24h
        async with db.execute(
            "SELECT COUNT(*) as cnt FROM security_events WHERE timestamp > ?",
            (time.time() - 86400,)
        ) as c:
            sec_events_24h = (await c.fetchone())["cnt"]

        return {
            "latest": latest,
            "unresolved_alerts": alert_count,
            "decisions_last_hour": decisions_1h,
            "security_events_24h": sec_events_24h,
        }


async def cleanup_old_data(retention_hours: int = 72):
    """Remove data older than retention_hours."""
    cutoff = time.time() - (retention_hours * 3600)
    async with aiosqlite.connect(_get_db_path()) as db:
        await db.execute("DELETE FROM telemetry WHERE timestamp < ?", (cutoff,))
        await db.execute("DELETE FROM process_telemetry WHERE timestamp < ?", (cutoff,))
        await db.execute("DELETE FROM ai_analysis WHERE timestamp < ?", (cutoff,))
        await db.commit()
    logger.debug(f"Cleaned up data older than {retention_hours}h")
