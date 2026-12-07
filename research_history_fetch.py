"""Build the long-horizon MONTHLY price panel used by the multibagger study.

Why separate (2026-08-13): the live cache holds 3 years of DAILY bars for ~1,600 names. Studying
what precedes a 3x needs decades, not years — but 20y of daily bars for 1,600 names is ~7.5M rows
and would bloat the file the daily pipeline reads on every refresh. Monthly bars answer the same
question (multibagger moves take years, not days) at ~1/21 the size, so they live in their OWN
database: cache/research_history.db. Nothing in the daily pipeline reads it.

Keyless/free (yfinance, same provider as everything else). Idempotent — re-running refreshes.

    python research_history_fetch.py
"""
from __future__ import annotations

import logging
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from data.yf_client import download_ohlcv_batch
from database import get_conn

ROOT = Path(__file__).resolve().parent
RDB = ROOT / "cache" / "research_history.db"
CHUNK = 60

log = logging.getLogger("research_fetch")


def _init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS monthly_prices (
        ticker TEXT NOT NULL, date TEXT NOT NULL, close REAL,
        PRIMARY KEY (ticker, date))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mp_ticker ON monthly_prices(ticker)")


def universe() -> list[str]:
    """Every name we track, plus SPY. NOTE the survivorship problem this creates: these are the
    tickers that EXIST TODAY. Names that went to zero or were acquired are absent, so any base
    rate computed from this panel overstates good outcomes and understates bad ones. Comparisons
    BETWEEN buckets inside the panel are far more trustworthy than any single level."""
    with get_conn() as c:
        u = [r[0] for r in c.execute("SELECT DISTINCT ticker FROM universe")]
        p = [r[0] for r in c.execute("SELECT DISTINCT ticker FROM daily_prices")]
    seen, out = set(), []
    for t in u + p + ["SPY"]:
        if t and t not in seen and not t.startswith("^"):
            seen.add(t)
            out.append(t)
    return out


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    tickers = universe()
    log.info("Fetching MAX monthly history for %d tickers -> %s", len(tickers), RDB.name)

    conn = sqlite3.connect(RDB)
    _init(conn)
    stored = fails = 0
    for i in range(0, len(tickers), CHUNK):
        group = tickers[i:i + CHUNK]
        try:
            got = download_ohlcv_batch(group, period="max", interval="1mo")
        except Exception as e:
            log.warning("batch %d failed: %s", i, e)
            fails += len(group)
            continue
        rows = []
        for t in group:
            df = got.get(t)
            if df is None or df.empty:
                fails += 1
                continue
            col = "Close" if "Close" in df.columns else df.columns[0]
            for dt, v in df[col].dropna().items():
                if v and v > 0:
                    rows.append((t, str(dt)[:10], float(v)))
        if rows:
            conn.executemany("INSERT OR REPLACE INTO monthly_prices VALUES (?,?,?)", rows)
            conn.commit()
            stored += len(rows)
        log.info("  %d/%d tickers · %d bars stored", min(i + CHUNK, len(tickers)),
                 len(tickers), stored)

    n_t, n_r, d0, d1 = conn.execute(
        "SELECT COUNT(DISTINCT ticker), COUNT(*), MIN(date), MAX(date) FROM monthly_prices"
    ).fetchone()
    log.info("\nDONE — %d tickers · %d monthly bars · %s -> %s (%d tickers returned nothing)",
             n_t, n_r, d0, d1, fails)
    conn.close()


if __name__ == "__main__":
    main()
