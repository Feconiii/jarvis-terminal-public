"""
earnings_reaction.py — "if this print goes wrong, how wrong?" — sized, from each name's own history.

WHY (2026-08-01): how do we avoid another BTSG-type event? The honest answer has two halves, and the second one matters more.

**You cannot prevent the event.** BTSG beat on both lines, RAISED both FY guides, and fell 18.1%
at the low on 3.8x volume on a green tape. Nothing forecasts that. Anyone claiming a screen that
predicts it is selling something.

**You CAN stop being blind to the exposure.** Measured ex-ante — using only what was knowable on
the morning of 2026-07-31, excluding the event itself — BTSG's ten prior prints had a median
earnings-day move of **7.0%** against a book median of 2.7%, making it one of the most violent
reactors measured.

That ranking is the product. It does not say what will happen; it says **which prints can hurt**,
and it says so before the date rather than after.

**THE ORIGINAL RANKING WAS WRONG, AND WRONG IN THE DANGEROUS DIRECTION** (found 2026-08-10 while
wiring the Sentinel earnings alert). It ranked a set of held names by median reaction.

Every name at the quiet end of that list reports AFTER THE CLOSE, and the measurement was reading
the announcement day's own session — the session that ends *before* the news comes out. Corrected, the second-quietest name became the loudest (1.4% -> 14.3%). The old ordering was not a
fact about these companies at all — it was a fact about what time of day they issue a press
release, and it labelled the two most explosive names as the two safest.

THE LIMIT, STATED FIRST BECAUSE IT IS THE POINT: BTSG's worst prior reaction was **-8.7%**. The
actual move was **-18.1% — more than double anything in its history.** So this tool would have
named the right stock and still understated the damage by half. **History describes character, not
a ceiling.** Everything here is therefore framed as "typical" and "worst SEEN", never as a bound,
and the honest use is SIZING, not prediction: if a name is a 7% reactor, a 2x tail is 15%+, and the
question is whether that dollar amount is survivable on margin — not whether it will happen.

Data: yfinance `earnings_dates` (past prints) joined to our own stored closes, so the move is
measured from OUR prices. Cached, because the lookup is slow and a company's reaction character
changes over quarters, not days.

BEFORE-OPEN vs AFTER-CLOSE (fixed 2026-08-10 — this was silently inverting the whole ranking).
A company that reports at 16:00 ET has NOT moved by that day's close; the reaction is the NEXT
session. The original code always measured the announcement date's own session, so for every
after-hours reporter it measured the day BEFORE the news — pure noise — and reported it as that
name's earnings character. The distortion was not random, it was directional:

    AMAT  reports 16:00 (after close)   measured 1.6% median   actually ~5%
    MU    reports 16:00 (after close)   measured 1.1% median   MU is one of the most violent
                                                               earnings reactors in semis

Names that report BEFORE the open were measured correctly; names that report after it
were measured on the wrong day. The ranking was not a fact about these companies, it was a
fact about their press-release timing — and it made the loudest names look like the
quietest. In a tool whose entire job is "which prints can hurt", that is the worst possible
direction to be wrong.

The announcement timestamp carries the hour, so the correct session is knowable: >=16:00 ET means
measure the FOLLOWING session; anything earlier lands in that day's own close.
"""
from __future__ import annotations

import logging
import statistics
import time

log = logging.getLogger(__name__)

MIN_PRINTS = 3             # below this, "typical" is not a word that applies
LOOKBACK_PRINTS = 12       # ~3 years; older reactions describe a different company
REFRESH_DAYS = 21
TAIL_MULTIPLE = 2.0        # BTSG delivered 2.1x its worst-ever. Not a law — a documented instance.

_DDL = """CREATE TABLE IF NOT EXISTS earnings_reaction(
    ticker TEXT PRIMARY KEY, n INTEGER, median_abs REAL, worst REAL, best REAL,
    mean_abs REAL, down_rate REAL, moves TEXT, updated_at TEXT)"""


def _conn():
    from database import get_conn
    return get_conn()


def measure(ticker, before=None, limit=LOOKBACK_PRINTS):
    """Realised earnings-day moves for one ticker, newest first.
    `before` (YYYY-MM-DD) excludes prints on/after that date — used to prove a claim ex-ante
    rather than letting the event predict itself."""
    try:
        import yfinance as yf
        d = yf.Ticker(ticker).earnings_dates
    except Exception as e:
        log.debug("earnings_reaction %s: %s", ticker, e)
        return []
    if d is None or len(d) == 0:
        return []
    with _conn() as c:
        px = [(r["date"], r["close"]) for r in c.execute(
            "SELECT date, close FROM daily_prices WHERE ticker=? AND close IS NOT NULL "
            "ORDER BY date", (ticker,))]
    if len(px) < 40:
        return []
    ds = [p[0] for p in px]
    cs = [p[1] for p in px]
    out = []
    for ed in list(d.index)[:limit]:
        try:
            e = ed.date().isoformat()
        except Exception:
            continue
        if before and e >= before:
            continue
        # WHICH session actually contains the reaction (see module docstring). A 16:00 release is
        # after the bell, so the announcement day's close pre-dates the news and the move lands
        # the next session. An hour we cannot read falls back to same-session — the original
        # behaviour, and the conservative choice for a pre-open reporter.
        try:
            amc = ed.hour >= 16
        except Exception:
            amc = False
        k = next((i for i, x in enumerate(ds) if (x > e if amc else x >= e)), None)
        if not k:                       # no bar at/after, or it is the very first bar
            continue
        a, b = cs[k - 1], cs[k]
        if a and b and a > 0:
            out.append({"date": e, "move": round((b / a - 1) * 100, 2),
                        "session": ds[k], "when": "after close" if amc else "before open"})
    return out


def summarise(moves):
    """Character of the reaction. Returns None below MIN_PRINTS — 'typical' needs a sample."""
    v = [m["move"] for m in moves]
    if len(v) < MIN_PRINTS:
        return None
    a = [abs(x) for x in v]
    return {
        "n": len(v),
        "median_abs": round(statistics.median(a), 2),
        "mean_abs": round(statistics.mean(a), 2),
        "worst": round(min(v), 2),
        "best": round(max(v), 2),
        "down_rate": round(sum(1 for x in v if x < 0) / len(v), 2),
        "moves": v,
    }


def refresh(tickers, force=False):
    """Measure + cache. Skips names refreshed within REFRESH_DAYS unless forced."""
    today = time.strftime("%Y-%m-%d")
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - REFRESH_DAYS * 86400))
    done, thin = 0, []
    with _conn() as c:
        c.execute(_DDL)
        fresh = {r["ticker"] for r in c.execute(
            "SELECT ticker FROM earnings_reaction WHERE updated_at >= ?", (cutoff,))}
    try:
        from data.security_type import get_type as _st
    except Exception:
        _st = lambda _t: "EQUITY"
    for tk in tickers:
        if not force and tk in fresh:
            continue
        # A fund has no earnings of its own, so it has no reaction to characterise. Leaving DRAM
        # and POW in the "too thin" bucket would imply we might learn better with more prints.
        if _st(tk) in ("ETF", "INDEX", "FX", "CRYPTO"):
            continue
        s = summarise(measure(tk))
        if not s:
            thin.append(tk)
            continue
        try:
            import json
            with _conn() as c:
                c.execute(_DDL)
                c.execute("INSERT OR REPLACE INTO earnings_reaction"
                          "(ticker,n,median_abs,worst,best,mean_abs,down_rate,moves,updated_at)"
                          " VALUES(?,?,?,?,?,?,?,?,?)",
                          (tk, s["n"], s["median_abs"], s["worst"], s["best"], s["mean_abs"],
                           s["down_rate"], json.dumps(s["moves"]), today))
            done += 1
        except Exception as e:
            log.warning("earnings_reaction store %s: %s", tk, e)
    log.info("earnings_reaction: characterised %d name(s); %d too thin to characterise%s",
             done, len(thin), (" (" + ", ".join(thin[:8]) + ")") if thin else "")
    return {"measured": done, "thin": thin}


def get(ticker):
    """Cached reaction profile, or None. None means 'not enough prints', NOT 'calm'."""
    import json
    try:
        with _conn() as c:
            c.execute(_DDL)
            r = c.execute("SELECT * FROM earnings_reaction WHERE ticker=?", (ticker,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["moves"] = json.loads(d.get("moves") or "[]")
        return d
    except Exception:
        return None


def sized(ticker, position_value, equity=None):
    """Turn the reaction character into DOLLARS of his book — the only unit that means anything.
    Returns None when we cannot characterise the name (never a comforting zero)."""
    p = get(ticker)
    if not p or not position_value:
        return None
    typ = position_value * p["median_abs"] / 100.0
    seen = position_value * abs(p["worst"]) / 100.0
    tail = seen * TAIL_MULTIPLE
    out = {"ticker": ticker, "value": position_value, "n": p["n"],
           "median_abs": p["median_abs"], "worst": p["worst"],
           "typical_dollars": round(typ, 0),
           "worst_seen_dollars": round(seen, 0),
           "tail_dollars": round(tail, 0)}
    if equity:
        out["tail_pct_equity"] = round(tail / equity * 100, 1)
    return out


def book_report(holdings, equity=None):
    """Rank his positions by how violently each reacts, sized. `holdings` = {ticker: value}.
    Funds are excluded — they have no earnings of their own to react to."""
    try:
        from data.security_type import get_type as _st
    except Exception:
        _st = lambda _t: "EQUITY"
    rows = []
    for tk, val in holdings.items():
        if _st(tk) in ("ETF", "INDEX", "FX", "CRYPTO"):
            continue
        s = sized(tk, val, equity)
        if s:
            rows.append(s)
        else:
            rows.append({"ticker": tk, "value": val, "n": (get(tk) or {}).get("n", 0),
                         "median_abs": None, "worst": None, "typical_dollars": None,
                         "worst_seen_dollars": None, "tail_dollars": None})
    rows.sort(key=lambda r: -(r["median_abs"] or -1))
    known = [r for r in rows if r["median_abs"] is not None]
    return {
        "rows": rows,
        "n_characterised": len(known),
        "n_unknown": len(rows) - len(known),
        "book_median_move": (round(statistics.median([r["median_abs"] for r in known]), 2)
                             if known else None),
        "total_tail_dollars": round(sum(r["tail_dollars"] or 0 for r in known), 0),
    }


def _cli():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    import json
    import pathlib
    import sys
    args = [a.upper() for a in sys.argv[1:] if not a.startswith("-")]
    d = json.loads((pathlib.Path(__file__).parent / "cache" / "portfolio.json")
                   .read_text(encoding="utf-8"))
    held = {h["ticker"]: h.get("market_value") for h in (d.get("stocks") or []) if h.get("ticker")}
    equity = (d.get("account") or {}).get("total_value")
    tks = args or sorted(held)
    refresh(tks)
    rep = book_report({t: held.get(t) for t in tks if held.get(t)}, equity)
    print(f"\nHOW VIOLENTLY DOES EACH POSITION REACT TO ITS OWN EARNINGS?  "
          f"(book median {rep['book_median_move']}%)\n")
    print(f"{'tkr':<6}{'value':>9}{'n':>4}{'typical':>9}{'worst seen':>12}{'~$ typical':>12}"
          f"{'~$ 2x tail':>12}")
    for r in rep["rows"]:
        if r["median_abs"] is None:
            print(f"{r['ticker']:<6}{(r['value'] or 0):9,.0f}{r['n']:>4}"
                  f"{'  too thin to characterise':>33}")
            continue
        print(f"{r['ticker']:<6}{r['value']:9,.0f}{r['n']:>4}{r['median_abs']:8.1f}%"
              f"{r['worst']:11.1f}%{r['typical_dollars']:12,.0f}{r['tail_dollars']:12,.0f}")
    print(f"\n  '2x tail' = twice the worst move this name has EVER printed. Not a bound — BTSG's "
          f"worst\n  in 10 prints was -8.7% and it delivered -18.1%. History describes character, "
          f"not a ceiling.\n  Use it to SIZE, not to predict.")
    if rep["n_unknown"]:
        print(f"\n  {rep['n_unknown']} position(s) have too few prints to characterise — that is "
              f"UNKNOWN,\n  not calm. A recent IPO has no reaction history and can move most of all.")


if __name__ == "__main__":
    _cli()
