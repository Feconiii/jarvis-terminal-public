"""Jarvis Sentinel — data-source feasibility probe (build step 1 of ARCHITECTURE.md).

Runs alone on the droplet for 2-3 market days BEFORE any real Sentinel code is built.
Every cycle it attempts each candidate data source and logs success/latency/error to
SQLite — producing hard evidence of what a DigitalOcean IP can actually sustain
(Yahoo is known to block datacenter IPs; we prove instead of assume).

Usage:
    python3 probe.py            # run the probe loop (systemd runs this)
    python3 probe.py --once     # single cycle, print results (smoke test)
    python3 probe.py --report   # aggregate what we've learned so far
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

RUNTIME = Path(os.environ.get("SENTINEL_RUNTIME", Path(__file__).resolve().parent.parent / "runtime"))
DB_PATH = RUNTIME / "probe.db"
ET = ZoneInfo("America/New_York")

# Representative tactical universe (TAPE + SEMIS + theme/book sample) — connectivity test,
# sized like the real collector's single batched request will be.
UNIVERSE = [
    "SPY", "QQQ", "IWM", "RSP", "TLT", "HYG", "LQD", "^VIX",
    "SOXX", "SMH", "NVDA", "AMD", "AVGO", "TSM", "MU", "AMAT", "ASML", "LRCX",
    "KLAC", "MRVL", "INTC", "TXN", "ON", "MPWR", "TER", "ENTG",
    "MSFT", "GOOGL", "AMZN", "META", "AAPL", "TSLA",
    "VRT", "ETN", "PWR", "ANET", "CLS", "SMCI", "DELL", "CIEN",
    "OUST", "TWLO", "NBIS", "EXEL", "AMSC", "POWL", "BE", "GEV",
    "CCJ", "OKLO", "SMR", "VST", "CEG", "NRG", "FLR", "BWXT",
    "RKLB", "ASTS", "PL", "KTOS",
]

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) JarvisSentinelProbe/1.0"}


def _conn() -> sqlite3.Connection:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.execute(
        """CREATE TABLE IF NOT EXISTS probe_results (
               ts_utc TEXT NOT NULL, source TEXT NOT NULL, ok INTEGER NOT NULL,
               latency_ms INTEGER, detail TEXT)"""
    )
    return c


def _log(c: sqlite3.Connection, source: str, ok: bool, ms: int, detail: str) -> None:
    c.execute(
        "INSERT INTO probe_results VALUES (?,?,?,?,?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"), source, int(ok), ms, detail[:500]),
    )
    c.commit()
    print(f"  {'OK ' if ok else 'FAIL'} {source:16s} {ms:5d}ms  {detail[:110]}", flush=True)


def _timed(fn):
    t0 = time.monotonic()
    try:
        detail = fn()
        return True, int((time.monotonic() - t0) * 1000), detail
    except Exception as e:  # every failure mode is a data point here, none should kill the loop
        return False, int((time.monotonic() - t0) * 1000), f"{type(e).__name__}: {e}"


def probe_yf_batch() -> tuple[bool, int, str]:
    def go():
        import yfinance as yf

        df = yf.download(UNIVERSE, period="1d", interval="15m", progress=False, threads=False, group_by="ticker")
        if df is None or df.empty:
            raise RuntimeError("empty frame")
        # count tickers that actually returned bars — partial blocks matter, not just total failure
        got = sum(1 for t in UNIVERSE if t in df.columns.get_level_values(0) and df[t]["Close"].notna().any())
        if got == 0:
            raise RuntimeError("frame returned but zero tickers had data")
        return f"{got}/{len(UNIVERSE)} tickers returned 15m bars"

    return _timed(go)


def probe_yf_single() -> tuple[bool, int, str]:
    """Single-ticker path uses different Yahoo endpoints than batch — test separately."""
    def go():
        import yfinance as yf

        h = yf.Ticker("SPY").history(period="1d", interval="15m")
        if h is None or h.empty:
            raise RuntimeError("empty history")
        return f"SPY {len(h)} bars, last close {h['Close'].iloc[-1]:.2f}"

    return _timed(go)


def probe_fred() -> tuple[bool, int, str]:
    def go():
        url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2"
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
            lines = r.read().decode("utf-8", "replace").strip().splitlines()
        if len(lines) < 2:
            raise RuntimeError("no rows")
        return f"HY spread rows={len(lines) - 1}, last: {lines[-1]}"

    return _timed(go)


def probe_cboe() -> tuple[bool, int, str]:
    def go():
        url = "https://cdn.cboe.com/api/global/delayed_quotes/quotes/_VIX.json"
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
            d = json.load(r)
        px = d.get("data", {}).get("current_price")
        if px is None:
            raise RuntimeError(f"no current_price in payload keys={list(d)[:5]}")
        return f"VIX {px}"

    return _timed(go)


def probe_finnhub() -> tuple[bool, int, str]:
    key = os.environ.get("FINNHUB_KEY")

    def go():
        if not key:
            raise RuntimeError("no FINNHUB_KEY set — skipped (add to env to test fallback)")
        url = f"https://finnhub.io/api/v1/quote?symbol=NVDA&token={key}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
            d = json.load(r)
        if not d.get("c"):
            raise RuntimeError(f"no price in {d}")
        return f"NVDA quote {d['c']}"

    return _timed(go)


PROBES = {
    "yf_batch": probe_yf_batch,
    "yf_single": probe_yf_single,
    "fred": probe_fred,
    "cboe_vix": probe_cboe,
    "finnhub": probe_finnhub,
}


def cycle(c: sqlite3.Connection) -> None:
    print(f"[{datetime.now(ET):%Y-%m-%d %H:%M:%S ET}] probe cycle", flush=True)
    for name, fn in PROBES.items():
        ok, ms, detail = fn()
        _log(c, name, ok, ms, detail)


def report() -> None:
    c = _conn()
    rows = c.execute(
        """SELECT source, COUNT(*) n, SUM(ok) oks, AVG(latency_ms) ms,
                  MAX(CASE WHEN ok=0 THEN detail END) last_err,
                  MIN(ts_utc) first, MAX(ts_utc) last
           FROM probe_results GROUP BY source ORDER BY source"""
    ).fetchall()
    if not rows:
        print("No probe data yet.")
        return
    print(f"{'source':16s} {'attempts':>8s} {'ok%':>6s} {'avg ms':>7s}  window")
    for src, n, oks, ms, last_err, first, last in rows:
        print(f"{src:16s} {n:8d} {100 * oks / n:5.1f}% {ms:7.0f}  {first[:16]} → {last[:16]}")
        if last_err:
            print(f"                 last error: {last_err[:120]}")


def main() -> None:
    if "--report" in sys.argv:
        report()
        return
    c = _conn()
    if "--once" in sys.argv:
        cycle(c)
        return
    while True:
        cycle(c)
        now = datetime.now(ET)
        market_window = now.weekday() < 5 and 8 <= now.hour < 17
        time.sleep(600 if market_window else 3600)


if __name__ == "__main__":
    main()
