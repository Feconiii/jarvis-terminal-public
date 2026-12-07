"""
monitor.py — checks today's closes against the risk levels stored on each call
(verdicts.py: stop / target / buy_below) and fires a phone push (ntfy, via alerts.py)
+ a dashboard banner when one is breached/hit/entered.

This is what makes "defined risk" ENFORCED instead of decorative: the action panel says
"XYZ: out below $20.00" — this is the thing that actually watches that line every day.

Events (never an auto-sell instruction — always framed as a research nudge):
  stop_breach  — BUY/HOLD closed below its stop (SHORT: closed ABOVE its stop)   -> re-research
  target_hit   — BUY/HOLD closed at/above its target (SHORT: at/below)          -> take profit? re-rate?
  buy_zone     — WATCH closed at/below its buy_below                            -> the pullback arrived
  zone_blown   — WATCH closed MORE than ZONE_FLOOR_PCT under its buy_below       -> setup stale, not ripe

The ONE thing it does to a record: an UNHELD BUY (not his position, not a Flagship Fund name)
whose stop breach goes unanswered UNANSWERED_CLOSE_SESSIONS sessions is closed into the ledger as
STOP-UNANSWERED (_close_unanswered). Nothing of his is sold — there is no position.

Stale-price safety: a ticker whose latest close isn't from the CURRENT market date is skipped
entirely this cycle — a stale price must never trigger OR silently clear an active alert.

De-dupe: each active event only pushes once (state in cache/alerts.json under 'level_alerts').
An event has to be ABSENT for 2 consecutive fresh-priced checks before it can fire again (avoids
one noisy in/out day spamming the phone). Active events (regardless of whether freshly pushed
today) are always written to cache/level_state.json so the dashboard banner reflects true state.

CLI:  python monitor.py            (runs the check, prints what fired)
      python monitor.py status     (show current active events + de-dupe state, no side effects)
"""
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parent
STATE_FILE = ROOT / "cache" / "level_state.json"

# How far under a buy_below a close can sit and still count as "the pullback arrived". Past this
# the WATCH is stale, not ripe (see _evaluate). 10% is deliberately generous — his entries are
# swing-trade levels, not limit orders — but it does stop a name from advertising itself as a dip
# after falling 21% through the level, which is what EXTR was doing for weeks.
ZONE_FLOOR_PCT = 10.0

# An UNHELD BUY whose stop breach goes unanswered this many sessions is CLOSED by the monitor
# itself (banked in the closed-calls ledger as STOP-UNANSWERED). Why (2026-11-16): the breach push
# told him "you don't hold this — close the call", fired ONCE, and nothing ever closed it, so the
# call sat open as a BUY for months — some for 40-80 sessions under the stop — still on
# the Calls scorecard and the idea surfaces as a live BUY. Re-recording the call (verdicts.py set,
# any machine) is the answer: only sessions AFTER the call's own date count. Held names and the
# Flagship Fund's names are never touched here (his position / the fund's own 10-session rule).
UNANSWERED_CLOSE_SESSIONS = 5
# "Unheld" comes from portfolio.json, which only changes on a Robinhood re-sync. A name he bought
# after the last sync looks unheld, so closing waits when the sync is older than this (calendar days
# before the latest market date) — a stale held list is unknown, not "he holds nothing new".
HELD_SYNC_MAX_AGE_DAYS = 7
CLOSE_REASON_UNANSWERED = "STOP-UNANSWERED"


def _breach_episode(closes_newest_first, stop):
    """Sessions in the CURRENT stop-breach episode of a long call. Pure, unit-testable.
    The episode ends (going back in time) at two consecutive closes at/above the stop — the same
    'two clear sessions re-arm' rule the alert de-dupe uses — so one bounce day does not hand a
    broken call a fresh clock. 0 when the latest close is not under the stop."""
    if not closes_newest_first or closes_newest_first[0] is None or closes_newest_first[0] >= stop:
        return 0
    n = clear = 0
    for cl in closes_newest_first:
        if cl is not None and cl >= stop:
            clear += 1
            if clear >= 2:
                return n - 1          # the first of the two clear sessions is not in the episode
        else:
            clear = 0
        n += 1
    return n - clear                  # history ran out; a trailing clear session is not in it


def _held_sync_date():
    """portfolio.json's synced_at as a date, or None when missing/unreadable."""
    try:
        from datetime import datetime
        from data import portfolio_loader as PL
        stamp = json.loads(PL._PORTFOLIO_FILE.read_text(encoding="utf-8")).get("synced_at")
        return datetime.strptime(str(stamp)[:10], "%Y-%m-%d").date() if stamp else None
    except Exception:
        return None


def _fund_tickers():
    """Names the Flagship Fund holds or has an order waiting on. None = cannot tell (fail safe:
    then nothing is auto-closed this cycle)."""
    try:
        import fund
        if not fund.STATE.exists():
            return set()
        st = fund.load_state()
        if not st:
            return None
        return set(st.get("positions") or {}) | {o.get("ticker") for o in st.get("pending") or []}
    except Exception:
        return None


def _close_unanswered(current_events, vs, held_set, latest_mkt, conn, dry_run):
    """Close every unheld BUY whose stop breach has gone unanswered UNANSWERED_CLOSE_SESSIONS
    sessions since the call was last recorded. Returns [(ticker, sessions)] closed (or, on a dry
    run, that WOULD close). Fail-safe at every unknown: no held list, no fund state, a mirror."""
    if not held_set or not latest_mkt:
        return []     # no held list (or an empty one = portfolio.json missing): unknown, close nothing
    synced = _held_sync_date()
    try:
        from datetime import datetime
        mkt = datetime.strptime(str(latest_mkt)[:10], "%Y-%m-%d").date()
    except ValueError:
        return []
    if synced is None or (mkt - synced).days > HELD_SYNC_MAX_AGE_DAYS:
        return []          # held list too old to trust: a fresh buy would look unheld
    fund_tk = _fund_tickers()
    if fund_tk is None:
        return []
    if not dry_run:
        try:
            from terminal_host import is_mirror
            if is_mirror():
                return []          # a mirror's write is erased by the next pull; the host closes it
        except Exception:
            return []
    out = []
    for key, ev in list(current_events.items()):
        tk = ev["ticker"]
        v = vs.get(tk) or {}
        if ev["event"] != "stop_breach" or v.get("call") != "BUY" or tk in held_set or tk in fund_tk:
            continue
        # a failure on one name must never take down the stop-watcher for every other name
        try:
            stop = v.get("stop")
            since = str(v.get("date") or v.get("first_seen") or "")[:10]
            if stop is None or not since:
                continue
            rows = conn.execute("SELECT close FROM daily_prices WHERE ticker=? AND date>? AND date<=? "
                                "AND close IS NOT NULL ORDER BY date DESC", (tk, since, latest_mkt)).fetchall()
            n = _breach_episode([float(r[0]) for r in rows], float(stop))
            if n < UNANSWERED_CLOSE_SESSIONS:
                continue
            if dry_run:
                out.append((tk, n))
                continue
            import verdicts as V
            if V.close(tk, CLOSE_REASON_UNANSWERED):     # only a close that happened is reported
                out.append((tk, n))
                current_events.pop(key, None)
                current_events.pop(f"{tk}:target_hit", None)
        except Exception as e:
            print(f"monitor: could not auto-close {tk}: {type(e).__name__}: {e}", file=sys.stderr)
    return out


def _evaluate(call, stop, target, buy_below, close):
    """Pure logic — no IO — so it's unit-testable without a DB. Returns an event dict or None.
    BUY/HOLD: stop breaks below, target hits above. SHORT: mirrored (stop breaks above, target
    hits below — a short profits when price falls, so its 'stop' is an upside break)."""
    if close is None:
        return None
    if call == "COMPOUND":
        # Stop only, by design. A COMPOUND position is held on a multi-year clock and has no
        # target — firing a "take profit" push on one would be the exact behaviour the call
        # type exists to stop (measured 2026-08-09: median hold 14 days, best outcome +16.7%,
        # calls closing on TARGET-HIT). Even if a stale target somehow survived on the record,
        # it is deliberately NOT evaluated here.
        if stop is not None and close < stop:
            return {"event": "stop_breach", "level": stop}
    elif call in ("BUY", "HOLD"):
        if stop is not None and close < stop:
            return {"event": "stop_breach", "level": stop}
        if target is not None and close >= target:
            return {"event": "target_hit", "level": target}
    elif call == "SHORT":
        if stop is not None and close > stop:
            return {"event": "stop_breach", "level": stop}
        if target is not None and close <= target:
            return {"event": "target_hit", "level": target}
    elif call == "WATCH":
        if buy_below is not None and close <= buy_below:
            # A buy zone needs a FLOOR. Without one, "at/under your add level" stayed true all the
            # way down and EXTR kept printing "the pullback you were waiting for" while sitting 21%
            # BELOW the level — a broken setup wearing a green seedling. Past the floor the setup
            # is stale, not ripe, and it says so instead.
            if close <= buy_below * (1 - ZONE_FLOOR_PCT / 100):
                return {"event": "zone_blown", "level": buy_below}
            return {"event": "buy_zone", "level": buy_below}
    return None


# Message copy depends on whether the owner actually HOLDS the name: "take profit" on a
# position he never entered is nonsense (an open BUY idea hitting its target is a
# closed-out win for the call, not a sell decision).
_MSG = {
    "stop_breach": lambda tk, close, level, pct, held: (
        f"STOP BREACHED: {tk}",
        (f"Closed ${close:,.2f}, past your ${level:,.2f} line ({pct:+.1f}%). "
         f"This is a thesis check, not an auto-sell — run /jarvis \"is {tk} broken or just down?\"")
        if held else
        (f"Closed ${close:,.2f}, past the ${level:,.2f} line ({pct:+.1f}%). You don't hold this — "
         f"the entry thesis broke before you got in. Close the call; don't buy the dip."),
        "high", "rotating_light"),
    "target_hit": lambda tk, close, level, pct, held: (
        f"TARGET HIT: {tk}",
        (f"Closed ${close:,.2f}, at/past your ${level:,.2f} target ({pct:+.1f}%). "
         f"Take profit, or re-rate the thesis higher?")
        if held else
        (f"Closed ${close:,.2f}, at/past the ${level:,.2f} target ({pct:+.1f}%). You don't hold this — "
         f"the call worked without you. Bank it as a win, or re-rate for a fresh entry?"),
        "default", "dart"),
    "buy_zone": lambda tk, close, level, pct, held: (
        f"BUY ZONE: {tk}", f"Closed ${close:,.2f}, at/under your ${level:,.2f} add level ({pct:+.1f}%). "
        f"The pullback you were waiting for.", "default", "seedling"),
    "zone_blown": lambda tk, close, level, pct, held: (
        f"SETUP STALE: {tk}",
        f"Closed ${close:,.2f} — that is {abs(pct):.0f}% BELOW your ${level:,.2f} buy level, not a "
        f"pullback to it. The entry you were waiting for came and went while the name kept falling. "
        f"Re-research it or close the WATCH — don't treat this as a dip to buy.",
        "default", "wastebasket"),
}


def _latest_prices_batch(tickers, conn):
    """(close, date) for each ticker's OWN latest row, in ONE query — no N+1 connections.
    Lets a real DB failure raise (the caller decides whether to treat that as fatal)."""
    if not tickers:
        return {}
    ph = ",".join("?" * len(tickers))
    rows = conn.execute(
        f"""SELECT dp.ticker, dp.close, dp.date FROM daily_prices dp
            INNER JOIN (SELECT ticker, MAX(date) AS maxdate FROM daily_prices
                        WHERE ticker IN ({ph}) GROUP BY ticker) latest
              ON dp.ticker = latest.ticker AND dp.date = latest.maxdate
            WHERE dp.ticker IN ({ph})""",
        list(tickers) + list(tickers)).fetchall()
    return {r["ticker"]: (float(r["close"]), r["date"]) for r in rows if r["close"] is not None}


def check_levels(dry_run=False):
    """Compare today's closes against every call's stored levels. Pushes + persists
    cache/level_state.json. Returns the list of event dicts that are CURRENTLY active
    (whether freshly fired or already known).

    A genuine DB read failure here RAISES (does not swallow into 'zero active events') —
    silently reporting 'all clear' on a broken read would be the exact fake-calm trap this
    terminal is built to avoid. The caller (run_data.py step 10) already wraps this call in
    a try/except that logs a WARNING, so a real failure is visible, never silent."""
    import verdicts as V
    from database import get_conn

    vs = V.all_verdicts()
    candidates = {tk: v for tk, v in vs.items()
                  if v.get("call") in ("BUY", "HOLD", "SHORT", "WATCH", "COMPOUND")
                  and (v.get("stop") is not None or v.get("target") is not None
                       or v.get("buy_below") is not None)}

    latest_mkt = None
    prices = {}
    if candidates:
        # majority market date, NOT MAX(date) — a stray intraday row (e.g. ^VIX fetched
        # mid-market) would otherwise make every name look stale and silently disable
        # the monitor for the whole cycle (a false all-clear).
        from database import get_latest_market_date
        latest_mkt = get_latest_market_date()
        with get_conn() as c:            # ONE connection for the whole check, not one per ticker
            prices = _latest_prices_batch(list(candidates), c)

    try:
        import alerts
        cfg = alerts._load()
    except Exception:
        alerts = None
        cfg = {}
    fired_state = cfg.get("level_alerts", {})

    # Held set decides the message copy (take-profit vs call-worked-without-you). A load
    # failure falls back to "held" copy — wrong tone beats a crash that kills the check.
    try:
        from data.portfolio_loader import get_held_tickers
        held_set = set(get_held_tickers())
    except Exception:
        held_set = None

    current_events = {}   # key "TICKER:event" -> full event dict
    checked_tickers = set()

    for tk, v in candidates.items():
        call = v.get("call")
        stop, target, buy_below = v.get("stop"), v.get("target"), v.get("buy_below")
        close, pdate = prices.get(tk, (None, None))
        if close is None or not pdate or (latest_mkt and pdate != latest_mkt):
            continue   # stale/missing price: never trigger OR clear on stale data
        checked_tickers.add(tk)
        ev = _evaluate(call, stop, target, buy_below, close)
        if not ev:
            continue
        level = ev["level"]
        pct = (close - level) / level * 100 if level else 0
        key = f"{tk}:{ev['event']}"
        held = True if held_set is None else tk in held_set
        title, msg, priority, tags = _MSG[ev["event"]](tk, close, level, pct, held)
        current_events[key] = {
            "ticker": tk, "event": ev["event"], "level": level, "close": close,
            "date": pdate, "pct": round(pct, 1), "msg": msg, "title": title, "held": held,
            "priority": priority, "tags": tags,
        }

    # An unheld BUY told "close the call" that nobody closed: close it here (see
    # UNANSWERED_CLOSE_SESSIONS). Before this, the call stayed a live BUY forever.
    closed = []
    if current_events:
        with get_conn() as c:
            closed = _close_unanswered(current_events, vs, held_set, latest_mkt, c, dry_run)
    for tk, n in closed:
        v = vs.get(tk) or {}
        if not dry_run:
            candidates.pop(tk, None)       # no call left to watch: its de-dupe state is dropped below
        if not dry_run and alerts:
            alerts.notify(f"CALL CLOSED: {tk}",
                          f"The BUY call on {tk} (made {v.get('date')}) has closed under its "
                          f"${float(v.get('stop')):,.2f} line for {n} sessions with no answer. "
                          f"You don't hold it, so Jarvis closed the call and banked the result in "
                          f"the closed-calls ledger ({CLOSE_REASON_UNANSWERED}). Nothing to do — "
                          f"re-call it with /jarvis if the thesis still stands.",
                          priority="default", tags="wastebasket")

    fired_now = [f"{tk}:closed_unanswered" for tk, _ in closed]
    for key, ev in current_events.items():
        st = fired_state.get(key)
        if st is None:
            # brand-new breach/hit/entry -> push (priority/tags come from _MSG — one source)
            if not dry_run and alerts:
                alerts.notify(ev["title"], ev["msg"], priority=ev["priority"], tags=ev["tags"])
            fired_state[key] = {"first_fired": date.today().isoformat(),
                                 "last_fired": date.today().isoformat(), "clear_days": 0}
            fired_now.append(key)
        else:
            st["clear_days"] = 0
            st["last_fired"] = date.today().isoformat()

    # Age out events that cleared (only for tickers we actually re-checked this cycle —
    # a stale-priced ticker's state is frozen, never silently cleared). A ticker that is
    # no longer a candidate at all (call closed/cleared) has no level left to watch —
    # drop its state immediately, else it lingers forever (PENG 2026-07-11).
    to_delete = []
    for key, st in fired_state.items():
        tk = key.split(":", 1)[0]
        if tk not in candidates:
            to_delete.append(key)
            continue
        if key in current_events or tk not in checked_tickers:
            continue   # still active, or we couldn't check it this cycle
        st["clear_days"] = st.get("clear_days", 0) + 1
        if st["clear_days"] >= 2:
            to_delete.append(key)   # re-armed: next breach fires again
    for key in to_delete:
        del fired_state[key]

    if not dry_run:
        cfg["level_alerts"] = fired_state
        try:
            import alerts as _a
            _a._save(cfg)
        except Exception:
            pass
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(list(current_events.values()), indent=2), encoding="utf-8")

    return list(current_events.values()), fired_now


def _cli():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "status":
        try:
            active = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            active = []
        print(f"{len(active)} active level event(s):")
        for e in active:
            print(f"  {e['ticker']:6} {e['event']:12} close ${e['close']:,.2f} vs level ${e['level']:,.2f} "
                  f"({e['pct']:+.1f}%)  [{e['date']}]")
        return
    active, fired = check_levels()
    print(f"{len(active)} active level event(s), {len(fired)} newly fired:")
    for e in active:
        flag = " (NEW — pushed)" if f"{e['ticker']}:{e['event']}" in fired else ""
        print(f"  {e['ticker']:6} {e['event']:12} close ${e['close']:,.2f} vs level ${e['level']:,.2f} "
              f"({e['pct']:+.1f}%){flag}")


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _cli()
