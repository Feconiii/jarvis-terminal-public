"""
data/earnings_calendar.py — when does each name report?

FIXED 2026-07-31 after the owner noticed held names with no earnings date. He was right, and the cause was worse than missing data — the data
was fetched and then THROWN AWAY.

  1. THE 30-DAY DISCARD (the real bug). The old code did `if today <= ed <= cutoff` with a 30-day
     cutoff and simply dropped anything further out. Yahoo was returning correct
     dates one to three months out, and all were binned. Large, widely followed names looked
     like they had no earnings date because the fetcher
     deleted it. A calendar that only knows the next 30 days cannot answer "what am I holding into
     a print", which is the entire reason it exists.
  2. STALE ROWS WERE NEVER PURGED. The primary key is (ticker, earnings_date), so old dates
     accumulate forever. AVGO's row still read 2026-06-03 — a quarter it had already reported —
     which is worse than an empty row: it looks like coverage. Storing a new date now clears that
     ticker's past dates.
  3. GENUINE GAPS ARE NOW RECORDED, NOT SILENT. DRAM and POW return HTTP 404 from Yahoo ("no
     fundamentals data found"). That is a real, permanent gap for those symbols and it must be
     reportable as "we have no source", never as "nothing scheduled".

Yahoo often returns a RANGE of candidate dates for one quarter (AXON came back 08-03 and 08-05).
All candidates are stored; consumers take the earliest and show the spread rather than pretending
to a precision the source does not have.
"""
from datetime import datetime, timedelta
import logging

from database import get_conn
from data.yf_client import fetch_calendar

log = logging.getLogger(__name__)

# Look this far ahead. Covers a full annual cycle so a name that just reported still carries its
# next date, instead of vanishing from the calendar for two months.
HORIZON_DAYS = 400


def _dates_from(cal):
    """Every candidate 'Earnings Date' Yahoo offers, as date objects. Yahoo returns a DataFrame,
    a dict, or a bare value depending on version — handle all three rather than assuming."""
    vals = []
    try:
        if cal is None:
            return vals
        if hasattr(cal, "columns") and "Earnings Date" in getattr(cal, "columns", []):
            vals = list(cal["Earnings Date"])
        elif isinstance(cal, dict):
            v = cal.get("Earnings Date")
            vals = list(v) if isinstance(v, (list, tuple)) else ([v] if v else [])
    except Exception:
        return []
    out = []
    for v in vals:
        if v is None:
            continue
        try:
            out.append(v.date() if hasattr(v, "date") else v)
        except Exception:
            continue
    return out


def fetch_earnings_calendar(tickers: list[str]) -> list[dict]:
    """Refresh earnings dates. Returns the rows stored; also logs how many names had NO source at
    all, because a silent gap on a held name is what caused the BTSG surprise."""
    today = datetime.now().date()
    horizon = today + timedelta(days=HORIZON_DAYS)
    stored, no_data = [], []

    for ticker in tickers:
        try:
            dates = _dates_from(fetch_calendar(ticker))
        except Exception as e:
            log.debug("earnings_calendar %s: %s", ticker, e)
            no_data.append(ticker)
            continue
        # keep every FUTURE candidate; the far cutoff only rejects obvious garbage
        future = sorted({d for d in dates if today <= d <= horizon})
        if not future:
            no_data.append(ticker)
            continue
        try:
            with get_conn() as conn:
                # A successful fetch is AUTHORITATIVE for this ticker, so clear its rows and write
                # the fresh set. This drops (a) reported quarters — a past date left in the table
                # reads as coverage, which is how AVGO looked "covered" by a June date in August —
                # and (b) superseded candidates when Yahoo narrows a range to one day. Only reached
                # when `future` is non-empty, so a failed fetch never destroys good data.
                conn.execute("DELETE FROM earnings_calendar WHERE ticker=?", (ticker,))
                for ed in future:
                    conn.execute("INSERT OR REPLACE INTO earnings_calendar "
                                 "(ticker, earnings_date) VALUES (?,?)", (ticker, str(ed)))
        except Exception as e:
            log.warning("earnings_calendar store %s: %s", ticker, e)
            continue
        for ed in future:
            stored.append({"ticker": ticker, "earnings_date": str(ed),
                           "days_until": (ed - today).days})

    if no_data:
        log.info("earnings_calendar: no date available for %d name(s)%s",
                 len(no_data),
                 (" incl. " + ", ".join(no_data[:8])) if len(no_data) <= 8 else "")
    log.info("earnings_calendar: %d date(s) across %d ticker(s) (horizon %dd)",
             len(stored), len({s["ticker"] for s in stored}), HORIZON_DAYS)
    return sorted(stored, key=lambda x: x["earnings_date"])


def purge_past(before=None):
    """Delete earnings dates that have already happened. Safe to run any time; returns the count.
    Without this, past rows accumulate forever and masquerade as coverage."""
    d = (before or datetime.now().date()).isoformat()
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM earnings_calendar WHERE earnings_date < ?", (d,))
        return cur.rowcount or 0


def get_upcoming_earnings(days: int = 30) -> list[dict]:
    today = datetime.now().date().isoformat()
    cutoff = (datetime.now().date() + timedelta(days=days)).isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT ticker, earnings_date FROM earnings_calendar "
            "WHERE earnings_date BETWEEN ? AND ? ORDER BY earnings_date", (today, cutoff)
        ).fetchall()
    return [dict(r) for r in rows]


def get_earnings_date(ticker: str) -> str | None:
    """The NEXT scheduled date for one ticker, however far out. None = we have no date, which is
    'unknown', NOT 'nothing scheduled'."""
    today = datetime.now().date().isoformat()
    with get_conn() as conn:
        r = conn.execute("SELECT earnings_date FROM earnings_calendar WHERE ticker=? "
                         "AND earnings_date>=? ORDER BY earnings_date LIMIT 1",
                         (ticker, today)).fetchone()
    return r["earnings_date"] if r else None


if __name__ == "__main__":
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # run as a script from data/
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = [a.upper() for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        for r in fetch_earnings_calendar(args):
            print(f"  {r['ticker']:<6} {r['earnings_date']}  (+{r['days_until']}d)")
    else:
        print(f"purged {purge_past()} past row(s)")
