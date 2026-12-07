"""
data/estimates.py — analyst estimate REVISIONS signal (the Zacks-style factor).

Pulls Yahoo's eps_revisions + eps_trend (breadth of up/down revisions + consensus drift)
and stores it in estimate_revisions for factors/revisions.py — no 90-day self-accumulation.
"""
import logging
from datetime import datetime
from database import get_conn

log = logging.getLogger(__name__)

# PK is (ticker, date), NOT ticker alone (fixed 2026-07-28). With ticker as the sole key every
# refresh's INSERT OR REPLACE silently destroyed the previous day's row, so this table held 7
# dates after months of running. revisions is a .15 weight and one of the two claimed information
# edges — and it could never be validated because its own history was being overwritten daily.
_REV_DDL = """CREATE TABLE IF NOT EXISTS estimate_revisions(
    ticker TEXT, date TEXT,
    breadth_y REAL, breadth_q REAL, drift_90d REAL, drift_30d REAL,
    up30 INTEGER, down30 INTEGER, n_analysts INTEGER,
    PRIMARY KEY (ticker, date))"""


def fetch_revision_signal(ticker: str):
    """The Zacks-style estimate-revisions signal, straight from Yahoo's earningsTrend
    (no 90-day self-accumulation needed):
      - breadth = net analysts revising UP vs down last 30d, (up-down)/(up+down) in [-1,1]
      - drift   = how far the consensus EPS estimate itself moved (current vs 30/90d ago)
    Computed for the current fiscal year (0y) and current quarter (0q). None if no coverage."""
    import yfinance as yf
    try:
        t = yf.Ticker(ticker)
        rev = t.eps_revisions
        tr = t.eps_trend
    except Exception as e:
        log.debug("fetch_revision_signal(%s): %s", ticker, e)
        return None

    def _row(df, period):
        try:
            if df is None or getattr(df, "empty", True) or period not in df.index:
                return None
            return df.loc[period]
        except Exception:
            return None

    def _f(r, k):
        try:
            v = r.get(k)
            if v is None:
                return None
            v = float(v)
            return None if v != v else v   # drop NaN (small caps return NaN counts)
        except Exception:
            return None

    def _breadth(r):
        if r is None:
            return None, 0
        up = _f(r, "upLast30days") or 0.0
        dn = _f(r, "downLast30days") or 0.0
        tot = up + dn
        return (((up - dn) / tot) if tot else None), int(tot)

    ry, rq = _row(rev, "0y"), _row(rev, "0q")
    ty = _row(tr, "0y")
    breadth_y, n_y = _breadth(ry)
    breadth_q, _ = _breadth(rq)

    drift_90d = drift_30d = None
    if ty is not None:
        cur = _f(ty, "current")
        a90, a30 = _f(ty, "90daysAgo"), _f(ty, "30daysAgo")
        if cur is not None and a90:
            drift_90d = (cur - a90) / abs(a90)
        if cur is not None and a30:
            drift_30d = (cur - a30) / abs(a30)

    if breadth_y is None and drift_90d is None and breadth_q is None:
        return None
    up = int((_f(ry, "upLast30days") or 0)) if ry is not None else 0
    dn = int((_f(ry, "downLast30days") or 0)) if ry is not None else 0
    return {"breadth_y": breadth_y, "breadth_q": breadth_q, "drift_90d": drift_90d,
            "drift_30d": drift_30d, "up30": up, "down30": dn, "n_analysts": n_y}


def store_revision_signal(ticker: str):
    """Fetch + persist the current revision signal (run weekly). The estimates step."""
    sig = fetch_revision_signal(ticker)
    if not sig:
        return
    today = datetime.now().date().isoformat()
    try:
        with get_conn() as conn:
            conn.execute(_REV_DDL)
            conn.execute(
                "INSERT OR REPLACE INTO estimate_revisions "
                "(ticker,date,breadth_y,breadth_q,drift_90d,drift_30d,up30,down30,n_analysts) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (ticker, today, sig["breadth_y"], sig["breadth_q"], sig["drift_90d"],
                 sig["drift_30d"], sig["up30"], sig["down30"], sig["n_analysts"]),
            )
    except Exception as e:
        log.debug("store_revision_signal(%s): %s", ticker, e)


def get_revision_signal(ticker: str):
    try:
        with get_conn() as conn:
            conn.execute(_REV_DDL)
            r = conn.execute("SELECT * FROM estimate_revisions WHERE ticker=?", (ticker,)).fetchone()
        return dict(r) if r else None
    except Exception:
        return None


