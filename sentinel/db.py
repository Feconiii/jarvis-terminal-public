"""Sentinel SQLite layer — versioned schema, one file: runtime/sentinel.db.
Every table from ARCHITECTURE.md §3. Migrations are append-only: bump SCHEMA_VERSION and add
an entry to MIGRATIONS; never edit an existing DDL statement (deployed DBs already ran it)."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

DDL_V1 = [
    """CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL, applied_utc TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS bars (
        ticker TEXT NOT NULL, ts_utc TEXT NOT NULL, open REAL, high REAL, low REAL,
        close REAL NOT NULL, volume INTEGER, source TEXT NOT NULL,
        fetched_utc TEXT NOT NULL,
        PRIMARY KEY (ticker, ts_utc, source))""",
    """CREATE INDEX IF NOT EXISTS ix_bars_ts ON bars (ts_utc)""",
    """CREATE TABLE IF NOT EXISTS signals (
        cycle_utc TEXT NOT NULL, name TEXT NOT NULL, value REAL, score REAL,
        inputs_json TEXT, PRIMARY KEY (cycle_utc, name))""",
    """CREATE TABLE IF NOT EXISTS states (
        ts_utc TEXT NOT NULL, prev_state TEXT, new_state TEXT NOT NULL,
        confidence REAL, evidence_json TEXT, persistence_met INTEGER,
        market_fresh INTEGER, portfolio_fresh INTEGER)""",
    """CREATE TABLE IF NOT EXISTS health (
        ts_utc TEXT NOT NULL, component TEXT NOT NULL, ok INTEGER NOT NULL,
        latency_ms INTEGER, detail TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_health_ts ON health (ts_utc)""",
    """CREATE TABLE IF NOT EXISTS portfolio (
        received_utc TEXT NOT NULL, generated_utc TEXT, schema_version INTEGER,
        payload_json TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS alerts (
        ts_utc TEXT NOT NULL, severity TEXT NOT NULL, title TEXT NOT NULL,
        body TEXT, delivered INTEGER NOT NULL DEFAULT 0)""",
]

MIGRATIONS: dict[int, list[str]] = {1: DDL_V1}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(runtime_dir: str | Path) -> sqlite3.Connection:
    p = Path(runtime_dir)
    p.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p / "sentinel.db")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    cur_ver = 0
    try:
        row = c.execute("SELECT MAX(version) v FROM schema_version").fetchone()
        cur_ver = row["v"] or 0
    except sqlite3.OperationalError:
        pass
    for ver in range(cur_ver + 1, SCHEMA_VERSION + 1):
        for stmt in MIGRATIONS[ver]:
            c.execute(stmt)
        c.execute("INSERT INTO schema_version VALUES (?,?)", (ver, utcnow()))
    c.commit()
    return c


def log_health(c: sqlite3.Connection, component: str, ok: bool, latency_ms: int, detail: str = "") -> None:
    c.execute("INSERT INTO health VALUES (?,?,?,?,?)",
              (utcnow(), component, int(ok), latency_ms, detail[:500]))
    c.commit()


def prune(c: sqlite3.Connection, bars_days: int, health_days: int) -> None:
    c.execute(f"DELETE FROM bars WHERE ts_utc < datetime('now', '-{int(bars_days)} days')")
    c.execute(f"DELETE FROM health WHERE ts_utc < datetime('now', '-{int(health_days)} days')")
    c.commit()
