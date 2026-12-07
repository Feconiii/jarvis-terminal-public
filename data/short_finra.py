"""
data/short_finra.py — real short-pressure data from FINRA (free, no signup).

FINRA publishes daily consolidated short-sale volume as plain .txt files (no account, no
key): Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market. We sum the last ~10
trading days per ticker → short-volume ratio (shorted shares / total traded). It's fresher
than the bi-monthly short-interest-of-float number and needs zero credentials.

Baseline ratio is ~0.45–0.50 (a lot of "short volume" is market-maker mechanics). Persistently
ELEVATED ratio = real bearish pressure. Stored in the short_volume table; the short factor
reads it (replacing the crumb-flaky Yahoo short_pct_float as the primary signal).
"""
import datetime
import logging

import requests

from database import get_conn

log = logging.getLogger(__name__)
URL = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{}.txt"
HEADERS = {"User-Agent": "jarvis-terminal your-email@example.com"}
# PK (ticker, date) — see data/estimates.py. Keyed on ticker alone, combined with the
# DELETE-then-insert below, this table held exactly ONE date no matter how long it had run.
DDL = ("CREATE TABLE IF NOT EXISTS short_volume("
       "ticker TEXT, date TEXT, ratio REAL, days INTEGER, PRIMARY KEY (ticker, date))")


def _file(dstr):
    try:
        r = requests.get(URL.format(dstr), headers=HEADERS, timeout=20)
        if r.status_code == 200 and len(r.text) > 200:
            return r.text
    except Exception as e:
        log.debug("finra %s: %s", dstr, e)
    return None


def refresh_short_volume(tickers, days=10):
    """Aggregate the last `days` FINRA daily files into a per-ticker short-volume ratio."""
    uni = set(tickers)
    short, total = {}, {}
    got, tries, latest = 0, 0, None
    d = datetime.date.today() - datetime.timedelta(days=1)   # FINRA publishes ~1 day delayed
    while got < days and tries < 25:
        ds = d.strftime("%Y%m%d"); tries += 1; d -= datetime.timedelta(days=1)
        txt = _file(ds)
        if not txt:
            continue
        got += 1
        if latest is None:
            latest = ds
        for line in txt.strip().splitlines()[1:]:
            p = line.split("|")
            if len(p) < 5 or p[1] not in uni:
                continue
            try:
                short[p[1]] = short.get(p[1], 0) + float(p[2])
                total[p[1]] = total.get(p[1], 0) + float(p[4])
            except Exception:
                continue
    if not short:
        log.warning("short_finra: no data fetched")
        return 0, got
    ld = f"{latest[:4]}-{latest[4:6]}-{latest[6:]}" if latest else datetime.date.today().isoformat()
    rows = [(t, ld, round(short[t] / total[t], 4), got) for t in short if total[t] > 0]
    with get_conn() as c:
        c.execute(DDL)
        # NO wholesale DELETE (removed 2026-07-28): it wiped every prior date on each run, so the
        # short factor could never be graded. INSERT OR REPLACE on (ticker,date) already makes a
        # same-day re-run idempotent without destroying history.
        c.executemany("INSERT OR REPLACE INTO short_volume (ticker,date,ratio,days) VALUES (?,?,?,?)", rows)
    log.info("short_finra: stored %d tickers over %d days (as of %s)", len(rows), got, ld)
    return len(rows), got


def get_short_ratio(ticker):
    try:
        with get_conn() as c:
            c.execute(DDL)
            r = c.execute("SELECT ratio FROM short_volume WHERE ticker=?", (ticker,)).fetchone()
        return r["ratio"] if r else None
    except Exception:
        return None


_baseline_cache = {"val": None}


def get_short_baseline(default=0.55):
    """The universe MEDIAN short-volume ratio = the true 'normal' center. So much daily short
    volume is market-maker mechanics that the median sits ~0.55 (not 0.50) — centering the
    factor here means an average name scores ~50 instead of looking falsely bearish. Computed
    from the stored ratios, cached per process (one read per scoring run)."""
    if _baseline_cache["val"] is not None:
        return _baseline_cache["val"]
    try:
        with get_conn() as c:
            c.execute(DDL)
            rows = sorted(r[0] for r in c.execute(
                "SELECT ratio FROM short_volume WHERE ratio IS NOT NULL").fetchall())
        if len(rows) >= 50:
            med = rows[len(rows) // 2]
            _baseline_cache["val"] = med
            return med
    except Exception:
        pass
    return default


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    import sys
    sys.path.insert(0, ".")
    from data.universe import get_universe_tickers
    n, days = refresh_short_volume(get_universe_tickers())
    print(f"stored {n} tickers over {days} FINRA days")
    with get_conn() as c:
        c.row_factory = __import__("sqlite3").Row
        print("Most-shorted (by volume ratio):")
        for r in c.execute("SELECT ticker,ratio FROM short_volume ORDER BY ratio DESC LIMIT 8"):
            print(f"  {r['ticker']:6} {r['ratio']*100:.0f}% short volume")
