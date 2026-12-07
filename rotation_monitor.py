"""
rotation_monitor.py — factor-crowding + seasonality early warning (the "July 2026 module").

Why this exists: in July 2026 a concentrated, high-beta book got hit by a
momentum-factor unwind while the regime engine correctly said the MARKET was fine. The regime
engine reads market health; nothing read HIS book's exposure against the calendar. This module
closes that gap and answers ONE question with an explicit course of action:

    "Is my book crowded into an extended momentum trade just as the calendar turns hostile?"

Three ingredients (all $0, all already local or free):
  1. CROWDED  — the book's weight-averaged momentum factor score (>= 65 = momentum-heavy).
  2. EXTENDED — MTUM (momentum ETF) vs SPY trailing 3-month spread (>= 8% = trade ran hot;
                crowded momentum unwinds violently, not gently).
  3. HOSTILE  — the calendar: July is historically the momentum factor's worst month
                (~-5% avg, per Seeking Alpha/quant seasonality data, verified 2026-07-13),
                and quarter-turn windows carry mechanical rebalance flow.

Level: WARNING (all three true) -> phone push + red dashboard card with DO-THIS steps.
       CAUTION (two of three)   -> amber dashboard card, no push.
       OK      (else)           -> one green line, so the absence of warning is visible
                                   (silence would be ambiguous, per the house honesty rule).

Honesty: any missing ingredient stays None and is REPORTED as unknown — it never counts
toward or against the trigger as a fake value. This is a heads-up to tighten stops / take
profits while green — NEVER an auto-sell, and NEVER "sell everything" (regime timing is the
regime engine's backtested job; rotation timing is only ever a lean).
"""
import json
import logging
from datetime import date, timedelta
from pathlib import Path

from database import get_conn

log = logging.getLogger(__name__)
ROOT = Path(__file__).parent

TILT_CROWDED = 65      # book momentum tilt >= this = crowded
SPREAD_EXTENDED = 8.0  # MTUM-SPY 3-mo spread (pct pts) >= this = extended
WINNER_MOM = 80        # a holding this momentum-hot ...
WINNER_RUN = 25.0      # ... and up this much in 3 months = "extended winner" to act on


def _holdings():
    try:
        d = json.loads((ROOT / "cache" / "portfolio.json").read_text(encoding="utf-8"))
        return [h for h in d.get("stocks", []) if (h.get("market_value") or 0) > 0]
    except Exception:
        return []


def _momentum_scores(tickers):
    """Latest momentum factor score per ticker (None where unscored — never faked)."""
    if not tickers:
        return {}
    with get_conn() as c:
        qs = ",".join("?" * len(tickers))
        rows = c.execute(
            f"SELECT ticker, f_momentum FROM factor_scores WHERE ticker IN ({qs}) "
            "AND date = (SELECT MAX(date) FROM factor_scores)", tickers).fetchall()
    return {r["ticker"]: r["f_momentum"] for r in rows}


def _ret_3mo(ticker):
    """Trailing ~3-month (63 trading day) price return in %, or None."""
    with get_conn() as c:
        rows = c.execute(
            "SELECT close FROM daily_prices WHERE ticker=? ORDER BY date DESC LIMIT 64",
            (ticker,)).fetchall()
    if len(rows) < 40:   # too thin to call it a 3-month read
        return None
    new, old = rows[0]["close"], rows[-1]["close"]
    return round((new / old - 1) * 100, 1) if old else None


def _book_momentum_tilt(holds):
    """Weight-averaged momentum score of the book (missing scores excluded, never 50)."""
    scores = _momentum_scores([h["ticker"] for h in holds])
    pts = [(h["market_value"], scores.get(h["ticker"])) for h in holds
           if scores.get(h["ticker"]) is not None]
    w = sum(mv for mv, _ in pts)
    return round(sum(mv * s for mv, s in pts) / w, 1) if w else None


def _hostile_window(today=None):
    """(is_hostile, reasons[]) from the calendar — deterministic, no data needed."""
    t = today or date.today()
    reasons = []
    if t.month == 7:
        reasons.append("July = historically the momentum factor's WORST month (~-5% avg)")
    # quarter-turn window: last 5 days of a quarter + first 7 of the next
    q_ends = [date(t.year, m, d) for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))]
    for qe in q_ends:
        if qe - timedelta(days=5) <= t <= qe + timedelta(days=7):
            reasons.append(f"quarter-turn window ({qe:%b %d}) — mechanical rebalance flow")
            break
    return bool(reasons), reasons


def assess(today=None):
    """The full read. Every ingredient reported, missing = None (shown as unknown)."""
    holds = _hold = _holdings()
    tilt = _book_momentum_tilt(holds) if holds else None
    mtum, spy = _ret_3mo("MTUM"), _ret_3mo("SPY")
    spread = round(mtum - spy, 1) if (mtum is not None and spy is not None) else None
    hostile, window_reasons = _hostile_window(today)

    crowded = (tilt is not None and tilt >= TILT_CROWDED)
    extended = (spread is not None and spread >= SPREAD_EXTENDED)
    known = [v is not None for v in (tilt, spread)]
    n_true = sum([crowded, extended, hostile])
    level = "WARNING" if (crowded and extended and hostile) else \
            "CAUTION" if n_true >= 2 else "OK"

    # fragility context (DIX/GEX) — colour, not a vote
    frag = None
    try:
        from data.dix_gex import latest as _dg
        frag = _dg()
    except Exception:
        pass

    # the explicit course of action
    actions = []
    if level in ("WARNING", "CAUTION"):
        scores = _momentum_scores([h["ticker"] for h in holds])
        winners = []
        for h in holds:
            s, r3 = scores.get(h["ticker"]), _ret_3mo(h["ticker"])
            if s is not None and r3 is not None and s >= WINNER_MOM and r3 >= WINNER_RUN:
                winners.append(f"{h['ticker']} (+{r3:.0f}% 3-mo)")
        if winners:
            actions.append("TIGHTEN STOPS / take partial profits while green on your extended "
                           "winners: " + ", ".join(winners))
        actions.append("DON'T add new momentum names until the window passes")
        actions.append("EXECUTE any open EXIT calls — redundant momentum exposure hurts most here")
        if level == "WARNING":
            actions.append("This is a LEAN, not a liquidation — the regime engine still owns "
                           "the in/out call")
    else:
        actions.append("No crowding warning — book tilt, momentum extension and calendar "
                       "are not aligned against you right now")

    return {"level": level, "tilt": tilt, "spread": spread,
            "mtum_3mo": mtum, "spy_3mo": spy,
            "crowded": crowded if tilt is not None else None,
            "extended": extended if spread is not None else None,
            "hostile": hostile, "window_reasons": window_reasons,
            "unknowns": [n for n, v in (("book tilt", tilt), ("momentum spread", spread)) if v is None],
            "fragility": frag, "actions": actions,
            "as_of": (today or date.today()).isoformat()}


def check_and_push(today=None):
    """Daily hook: push ONCE per calendar month when level is WARNING (de-duped via
    risk_state). Returns the assessment either way so callers can log the level."""
    a = assess(today)
    if a["level"] != "WARNING":
        return a
    t = today or date.today()
    key = f"rotation_alert:{t:%Y-%m}"
    with get_conn() as c:
        seen = c.execute("SELECT value FROM risk_state WHERE key=?", (key,)).fetchone()
        if seen:
            return a
    try:
        import alerts
        body = (f"Book momentum tilt {a['tilt']} · MTUM-SPY 3-mo +{a['spread']}% · "
                + "; ".join(a["window_reasons"]) + ".\n\nYOUR MOVE:\n- "
                + "\n- ".join(a["actions"]))
        if alerts.notify("Rotation risk: crowded momentum + hostile window", body,
                         priority="high", tags="warning"):
            with get_conn() as c:
                c.execute("INSERT OR REPLACE INTO risk_state (key,value,updated_at) "
                          "VALUES (?,?,datetime('now'))", (key, a["as_of"]))
            log.info("Rotation WARNING pushed")
    except Exception as e:
        log.warning("Rotation push failed: %s", e)
    return a


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(json.dumps(assess(), indent=2))
