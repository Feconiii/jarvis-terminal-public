"""
data/dix_gex.py — institutional dark-pool positioning (DIX) + market gamma (GEX).

Source: SqueezeMetrics' free daily CSV (https://squeezemetrics.com/monitor/static/DIX.csv)
— $0, keyless, updated after each close, history to 2011. The one genuinely respected
institutional-positioning read available free (the owner ask 2026-07-13 after the July
momentum unwind: "we lack institutional buying/selling edges").

What the numbers mean (plain English):
  DIX  = share of dark-pool volume that's buying. Institutions do their real accumulation
         off-exchange, so HIGH DIX (>~45%) = big money quietly buying the dip; LOW (<~40%)
         = big money quietly selling into strength.
  GEX  = dealers' gamma exposure. HIGH = dealers dampen every move (calm tape);
         LOW/NEGATIVE = dealers amplify moves (fragile tape, rotations get violent).

Honesty: fetch failure or stale data -> n/a, never a plausible default. Context signal
only — NEVER a weighted regime vote (unbacktested, per the house rule).
"""
import csv
import io
import logging
from datetime import date, timedelta

from database import get_conn

log = logging.getLogger(__name__)

URL = "https://squeezemetrics.com/monitor/static/DIX.csv"


def _ensure_table():
    with get_conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS dix_gex (
            date TEXT PRIMARY KEY, spx REAL, dix REAL, gex REAL)""")


def refresh():
    """Pull the full CSV (small, ~1MB) and upsert. Returns rows stored, or 0 on failure."""
    _ensure_table()
    try:
        import requests
        r = requests.get(URL, timeout=30, headers={"User-Agent": "jarvis-terminal (personal)"})
        r.raise_for_status()
        rows = list(csv.DictReader(io.StringIO(r.text)))
    except Exception as e:
        log.warning("DIX/GEX fetch failed: %s", e)
        return 0
    if not rows or "dix" not in rows[0]:
        log.warning("DIX/GEX: unexpected CSV shape — source may have changed, storing nothing")
        return 0
    with get_conn() as c:
        c.executemany(
            "INSERT OR REPLACE INTO dix_gex (date, spx, dix, gex) VALUES (?,?,?,?)",
            [(r["date"], float(r["price"]), float(r["dix"]), float(r["gex"])) for r in rows])
    return len(rows)


def latest(max_age_days=5):
    """Latest reading + 1-yr percentile context and a plain-English read.
    Returns None when data is missing or stale (weekend-tolerant) — never a default."""
    _ensure_table()
    with get_conn() as c:
        row = c.execute("SELECT * FROM dix_gex ORDER BY date DESC LIMIT 1").fetchone()
        if not row:
            return None
        if (date.today() - date.fromisoformat(row["date"])).days > max_age_days:
            return None   # stale -> n/a, the dashboard shows nothing rather than an old read
        yr_ago = (date.fromisoformat(row["date"]) - timedelta(days=365)).isoformat()
        hist = c.execute("SELECT dix, gex FROM dix_gex WHERE date >= ?", (yr_ago,)).fetchall()
    dixes = sorted(h["dix"] for h in hist)
    gexes = sorted(h["gex"] for h in hist)

    def _pct(sorted_vals, v):
        if not sorted_vals:
            return None
        return round(100 * sum(1 for x in sorted_vals if x <= v) / len(sorted_vals))

    dix, gex = row["dix"], row["gex"]
    dix_pct, gex_pct = _pct(dixes, dix), _pct(gexes, gex)
    if dix >= 0.45:
        dix_read = "institutions quietly BUYING (dark pools)"
    elif dix <= 0.40:
        dix_read = "institutions quietly SELLING (dark pools)"
    else:
        dix_read = "institutional dark-pool flow neutral"
    gex_read = ("fragile tape — dealers AMPLIFY moves" if (gex_pct is not None and gex_pct <= 25)
                else "calm tape — dealers dampen moves" if (gex_pct is not None and gex_pct >= 60)
                else "gamma mid-range")
    return {"date": row["date"], "dix": round(dix * 100, 1), "dix_pctile": dix_pct,
            "gex": round(gex / 1e9, 2), "gex_pctile": gex_pct,
            "dix_read": dix_read, "gex_read": gex_read}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    n = refresh()
    print(f"stored {n} rows")
    print(latest())
