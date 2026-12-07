"""earnings_surprise.py — the historical beat/miss record, so drift can be MEASURED.

Why this exists
---------------
`earnings_calendar.surprise_pct` was populated in **0 of 1327 rows**. The schema was written and
nothing ever filled it, because the calendar's refresh path only stores FUTURE dates and DELETEs a
ticker's rows on every successful fetch (correctly — a reported quarter left behind reads as
forward coverage, which is how AVGO looked covered by a June date in August). So any history
written there is destroyed on the next run.

Post-earnings-announcement drift — beats keep drifting up for weeks — is about as well-established
in the literature as momentum, and momentum is the only factor this terminal has validated. It is
not among the nine factors. This module supplies the raw material to test whether it is real *in
this universe*, which is the only question that matters: low-volatility was equally plausible and
measured BACKWARDS here (Q5-Q1 -2.71%/mo, t=-2.25, 0/4 monotonic).

Nothing here touches the composite. It stores data. `backtest_surprise.py` grades it. A weight is
a separate decision that has to be earned.

Source: Yahoo `get_earnings_dates()` (keyless) -> EPS Estimate / Reported EPS / Surprise(%).
Accumulates: rows are upserted, never wiped, so the record deepens every run.
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from data.yf_client import fetch_earnings_dates
from database import get_conn

log = logging.getLogger(__name__)

# Yahoo tolerates modest concurrency; this mirrors the other weekly fetchers. Raising it trades a
# faster run for throttling, and a throttled fetch returns None, which here means "no data" —
# indistinguishable from a company that never reported. Keep it conservative.
MAX_WORKERS = 6
QUARTERS = 12          # ~3 years of history per name — enough for a quintile study


def _rows_for(ticker: str) -> list[tuple]:
    """(ticker, date, est, actual, surprise%) for every REPORTED quarter we can see.

    Rows with no Reported EPS are future/unreported and are skipped — a scheduled print is not a
    surprise, and storing it with a null actual would let a lookahead sneak into any join later.
    """
    df = fetch_earnings_dates(ticker, limit=QUARTERS)
    if df is None or df.empty:
        return []
    out = []
    for ts, r in df.iterrows():
        try:
            est, act, sur = r.get("EPS Estimate"), r.get("Reported EPS"), r.get("Surprise(%)")
            if act is None or act != act:          # NaN -> not reported yet
                continue
            d = ts.date() if hasattr(ts, "date") else ts
            out.append((ticker, str(d),
                        None if (est is None or est != est) else float(est),
                        float(act),
                        None if (sur is None or sur != sur) else float(sur)))
        except Exception as e:
            log.debug("earnings_surprise parse %s: %s", ticker, e)
    return out


def fetch_surprises(tickers: list[str]) -> dict:
    """Fetch + upsert the reported-quarter history for `tickers`. Returns a summary dict.

    Reports how many names came back with NOTHING. A silent gap is the failure mode this whole
    area already has form for, so it is counted out loud rather than left to look like coverage.
    """
    tickers = [t for t in dict.fromkeys(tickers) if t]
    if not tickers:
        return {"tickers": 0, "rows": 0, "no_data": 0}
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stored, no_data = 0, []

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        results = list(ex.map(lambda t: (t, _rows_for(t)), tickers))

    with get_conn() as conn:
        for tk, rows in results:
            if not rows:
                no_data.append(tk)
                continue
            conn.executemany(
                "INSERT OR REPLACE INTO earnings_surprise "
                "(ticker, earnings_date, estimate_eps, actual_eps, surprise_pct, updated_at) "
                "VALUES (?,?,?,?,?,?)", [r + (now,) for r in rows])
            stored += len(rows)

    if no_data:
        log.info("earnings_surprise: no history for %d name(s)%s", len(no_data),
                 (" incl. " + ", ".join(no_data[:8])) if len(no_data) <= 8 else "")
    log.info("earnings_surprise: %d row(s) across %d ticker(s)",
             stored, len(tickers) - len(no_data))
    return {"tickers": len(tickers), "rows": stored, "no_data": len(no_data)}


def stale_tickers(tickers: list[str], days: int = 30) -> list[str]:
    """Names whose stored history is older than `days` (or absent). Lets the weekly step run
    INCREMENTALLY over a 1500-name universe instead of re-fetching everything every time."""
    with get_conn() as conn:
        fresh = {r[0] for r in conn.execute(
            "SELECT ticker FROM earnings_surprise WHERE updated_at >= date('now', ?)",
            (f"-{int(days)} day",))}
    return [t for t in tickers if t not in fresh]


def coverage() -> dict:
    with get_conn() as conn:
        n, tk = conn.execute(
            "SELECT COUNT(*), COUNT(DISTINCT ticker) FROM earnings_surprise").fetchone()
        withs = conn.execute(
            "SELECT COUNT(*) FROM earnings_surprise WHERE surprise_pct IS NOT NULL").fetchone()[0]
    return {"rows": n, "tickers": tk, "with_surprise": withs}
