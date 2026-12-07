"""
fund.py — the JARVIS FLAGSHIP FUND: the terminal's own long-term stock-picking portfolio, managed
over time instead of frozen.

The owner (2026-11-15): "make this build book portfolio the flagship jarvis portfolio and have it
actively manage the portfolio ... maintain it, rebalance, switch names, but of course without
overdoing it" and "i want this more to be like a stock picker for long term outperformance not
trader ... chooses stocks with best chance of return regardless of market condition ... i wanna
see it maintain itself and keep up with the world".

The rules are pre-registered in FUND_RULES.md (read it before changing a constant here). In short:
  - LONG-TERM PICKER. Mostly invested (cash floor 5%). Names are held while the thesis holds.
  - A sell needs a REASON: thesis broken · takeover/deal · theme over the cap · replaced by a
    researched better name. Never "something else ranks higher" — the project measured that ranks
    1..40 carry no information (RESEARCH_STOCKPICKING §10) and that rank churn eats the whole edge.
  - A stop is a THESIS-CHECK LINE, not an auto-sell. A close through it flags a check; research
    answers it (HOLD with a new line, or EXIT). An UNANSWERED breach is sold after 10 sessions —
    a breach nobody looked at is not a hold.
  - Weights are set when a name enters. The only weight change is the CAP: a name that grows past
    20% of the fund is cut back to 15% (his choice, 2026-11-15: "Only past a cap").
  - At most 3 new names per calendar month.

Record integrity (the record is the product — research cannot be backtested):
  - ONE continuous NAV (1.0 = inception) across every trade, in `fund_nav` keyed (fund_id, date).
  - Every trade is in `fund_trades` with its reason. Nothing is ever deleted.
  - Days are processed IN ORDER with only closes <= that day: a missed refresh is replayed later
    with the holdings actually held on each day (no re-marking history with today's book).
  - Orders fill at the CLOSE of the session AFTER they were decided, never at the stop price.
  - Trading cost COST_BP per side on every fill. Cash earns the 3-month T-bill rate (FRED DGS3MO);
    if the rate cannot be fetched cash earns 0 and the row says so (never a plausible default).
  - The old frozen books are kept as a separate, clearly labelled UNMANAGED record
    (fund_id "frozen:<model_id>") — the managed fund is not credited with them.

Usage (on the HOST — a mirror refuses to write):
  python fund.py init            start the fund from the current model book (cache/model_portfolio.json)
  python fund.py update          process every new session (run_data step 11b)
  python fund.py status          print the fund vs SPY
  python fund.py review FILE     apply a monthly review (JSON, see FUND_RULES.md) — '-' reads stdin
  python fund.py check FILE      dry-run a review: what would be accepted / refused, nothing written
  python fund.py frozen          (re)build the unmanaged record of the archived frozen books
"""
import json
import logging
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)
ROOT = Path(__file__).parent
STATE = ROOT / "cache" / "fund.json"
LOCK = ROOT / "cache" / "fund.lock"
RATE_CACHE = ROOT / "cache" / "fred_dgs3mo.json"
SPLIT_BAND = 1.3             # entry close re-stated by more than 1.3x either way = a split re-adjustment

FUND_ID = "jarvis-flagship"
RULES_VERSION = "FUND_RULES.md v1 (2026-11-15)"

# --- pre-registered constants (FUND_RULES.md §2) -------------------------------------------------
COST_BP = 25                 # per side, every fill
CAP_TRIGGER = 0.20           # a name above 20% of the fund ...
CAP_TRIM_TO = 0.15           # ... is cut back to 15%
MAX_ENTRY_WEIGHT = 0.14      # no name enters above 14%
MIN_CASH = 0.05              # buys may not push cash under 5%
MAX_NEW_PER_MONTH = 3        # new names per calendar month
BREACH_GRACE = 10            # sessions an unanswered thesis-check may sit before the fund sells
EARNINGS_BLOCK_DAYS = 7      # no NEW entry within 7 calendar days of a scheduled print
STALE_NAV_LIMIT = 0.30       # a NAV with >30% of weight on stale prices is not written
REVIEW_EVERY_DAYS = 35       # a review older than this is OVERDUE in the weekly digest
SELL_REASONS = {
    "thesis_broken": "the business case is wrong now (research says so)",
    "deal": "under an agreed takeover — capped upside",
    "theme_cap": "its correlated theme is over the cap",
    "replaced": "a researched better long-term name takes the seat",
}
VETO_STATES = ("FRAGILE", "DEFENSIVE", "HIGH_RISK")

_DDL = [
    """CREATE TABLE IF NOT EXISTS fund_nav(
        fund_id TEXT, date TEXT, idx REAL, spy REAL, cash_w REAL, cash_rate REAL, stale_w REAL,
        PRIMARY KEY (fund_id, date))""",
    """CREATE TABLE IF NOT EXISTS fund_trades(
        id INTEGER PRIMARY KEY AUTOINCREMENT, fund_id TEXT, date TEXT, ticker TEXT, side TEXT,
        units REAL, price REAL, value REAL, cost REAL, reason TEXT, note TEXT, decided_on TEXT)""",
]


class FundError(Exception):
    pass


class FundBusy(Exception):
    """Another writer holds the lock. NOT a refusal: inbox_apply leaves the intent queued and the
    next tick retries it (a FundError would be recorded as 'refused' and consumed)."""


# --------------------------------------------------------------------------------------- plumbing
def _conn():
    from database import get_conn
    return get_conn()


def _ensure(c):
    for ddl in _DDL:
        c.execute(ddl)


def _refuse_on_mirror():
    try:
        import terminal_host as TH
        if TH.is_mirror():
            raise FundError("this machine is a MIRROR of the droplet — the fund is written only on the "
                            "host. Run it there, or send a review through jarvis_outbox.py fund-review.")
    except ImportError:
        pass


@contextmanager
def _locked(timeout=60.0):
    """One writer at a time: the daily update (systemd), the inbox tick and the direct API (a threaded
    server) all load cache/fund.json, work, and save it. Without this a review's answer could be
    overwritten by an update's stale copy while its receipt said 'applied'."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    f = open(LOCK, "a+")
    try:
        import fcntl
        lock = lambda: fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        unlock = lambda: fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except ImportError:                       # Windows (the verifiers)
        import msvcrt
        def lock():
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        def unlock():
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    t0 = time.time()
    while True:
        try:
            lock()
            break
        except OSError:
            if time.time() - t0 > timeout:
                f.close()
                raise FundBusy("the fund is busy (an update or another review is running) — it will be retried")
            time.sleep(0.2)
    try:
        yield
    finally:
        try:
            unlock()
        finally:
            f.close()


def _market_closed_for(d):
    """True when session d is complete. A refresh run during market hours can store a PARTIAL close
    for today; the fund must never mark, fill or check on it (it would be processed once, for good)."""
    try:
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        now = datetime.now(timezone.utc) - timedelta(hours=5)
    today = now.date().isoformat()
    if d < today:
        return True
    return d == today and (now.hour, now.minute) >= (16, 30)


def _rescale_splits(c, st):
    """Prices are stored split-adjusted; after a split the whole history is re-stated
    (market_data.repair_splits). A position stored as units x old-scale entry price would then lose
    (or gain) the split ratio in one day. If the stored close on the entry date no longer matches the
    entry price by more than SPLIT_BAND, re-state units, entry price and lines to the new scale.
    Market value is unchanged by construction; NAV rows already written are left alone."""
    notes = []
    for tk, p in st["positions"].items():
        now_px = _close_on(c, tk, p["entry_date"])
        if not now_px or not p.get("entry_px"):
            continue
        k = now_px / p["entry_px"]
        if k > SPLIT_BAND or k < 1 / SPLIT_BAND:
            p["units"] /= k
            p["entry_px"] = now_px
            for key in ("stop", "target"):
                if p.get(key) is not None:
                    p[key] = round(p[key] * k, 2)
            if p.get("breach"):
                p["breach"]["line"] = round(p["breach"]["line"] * k, 2)
            notes.append(f"{tk}: price history re-stated x{k:.3f} (split) — units, entry and lines re-scaled")
    return notes


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return None


def _save_state(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, indent=1, default=str), encoding="utf-8")
    tmp.replace(STATE)


def _close_on(c, ticker, d):
    r = c.execute("SELECT close FROM daily_prices WHERE ticker=? AND date<=? AND close IS NOT NULL "
                  "ORDER BY date DESC LIMIT 1", (ticker, d)).fetchone()
    return float(r["close"]) if r and r["close"] else None


def _fresh(c, ticker, d):
    return c.execute("SELECT 1 FROM daily_prices WHERE ticker=? AND date=? AND close IS NOT NULL",
                     (ticker, d)).fetchone() is not None


def _sessions(c, after, upto):
    """Real market sessions (>=50 tickers priced — the get_latest_market_date rule) in (after, upto]."""
    return [r[0] for r in c.execute(
        "SELECT date FROM daily_prices WHERE date>? AND date<=? GROUP BY date "
        "HAVING COUNT(DISTINCT ticker) >= 50 ORDER BY date", (after, upto)).fetchall()]


def _latest_session():
    from database import get_latest_market_date
    return get_latest_market_date()


# ------------------------------------------------------------------------------- T-bill cash rate
def _tbill_series():
    """FRED DGS3MO (3-month Treasury, % per year) as {date: rate}. Cached daily. No personal details
    leave the machine. {} when it cannot be fetched."""
    today = date.today().isoformat()
    try:
        cache = json.loads(RATE_CACHE.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    if cache.get("fetched") == today and cache.get("data"):
        return cache["data"]
    try:
        import requests
        # the library's own default User-Agent: generic, nothing personal, and accepted — FRED's edge
        # resets a custom "jarvis-terminal" name (measured from the droplet 2026-11-15: HTTP/2
        # INTERNAL_ERROR / read timeout, while the default answered in 0.1 s)
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS3MO", timeout=30)
        if r.status_code == 200:
            data = {}
            for line in r.text.strip().splitlines()[1:]:
                p = line.split(",")
                if len(p) == 2 and p[1] not in (".", ""):
                    try:
                        data[p[0]] = float(p[1])
                    except ValueError:
                        pass
            if data:
                RATE_CACHE.write_text(json.dumps({"fetched": today, "data": data}), encoding="utf-8")
                return data
    except Exception as e:
        log.debug("tbill fetch: %s", e)
    return cache.get("data") or {}


def _rate_on(series, d):
    """Last published rate on or before d (FRED skips holidays). None if nothing within 10 days."""
    if not series:
        return None
    dt = datetime.strptime(d, "%Y-%m-%d").date()
    for k in range(0, 11):
        v = series.get((dt - timedelta(days=k)).isoformat())
        if v is not None:
            return v
    return None


# ------------------------------------------------------------------------------------ valuation
def _value(c, st, d):
    """(fund value, {ticker: market value}, stale weight) at the close of d."""
    mv, stale = {}, 0.0
    for tk, p in st["positions"].items():
        px = _close_on(c, tk, d)
        if px is None:
            px = p["entry_px"]
        mv[tk] = p["units"] * px
        if not _fresh(c, tk, d):
            stale += mv[tk]
    total = st["cash"] + sum(mv.values())
    return total, mv, (stale / total if total > 0 else 0.0)


def _trade(c, st, d, tk, side, units, px, reason, note, decided_on):
    value = units * px
    cost = value * COST_BP / 1e4
    if side == "BUY":
        st["cash"] -= value + cost
    else:
        st["cash"] += value - cost
    c.execute("INSERT INTO fund_trades(fund_id,date,ticker,side,units,price,value,cost,reason,note,decided_on) "
              "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
              (st["fund_id"], d, tk, side, units, px, value, cost, reason, note, decided_on))
    return {"date": d, "ticker": tk, "side": side, "price": round(px, 2), "reason": reason,
            "note": note, "value_w": None}


def _set_call(tk, call, **kw):
    """Keep the Jarvis Calls scorecard in step with the fund. Never breaks the fund on failure."""
    try:
        import verdicts as V
        ex = V.all_verdicts().get(tk) or {}
        cur = ex.get("call")
        if kw.get("refresh_only") and cur not in ("BUY", "HOLD"):
            return                              # a HOLD answer never creates a call out of nothing
        if call == "BUY" and cur in ("BUY", "HOLD"):
            if kw.get("stop") is not None:     # same view: refresh the line only, keep the call's words
                V.set_verdict(tk, cur, ex.get("conviction", ""), ex.get("thesis", ""), ex.get("source") or "fund",
                              stop=kw.get("stop"), target=kw.get("target"))
            return
        if call == "EXIT" and cur not in ("BUY", "HOLD"):
            return                              # nothing open to close
        V.set_verdict(tk, call, kw.get("conviction", ""), kw.get("thesis", ""), "fund",
                      stop=kw.get("stop"), target=kw.get("target"),
                      price_at_call=kw.get("price"), as_of=kw.get("as_of"))
    except Exception as e:
        log.warning("fund: could not record %s %s on the Calls tab: %s", call, tk, e)


def _fill_pending(c, st, d, fills, notes=None):
    """Fill orders decided BEFORE d at d's close. Sells first (they fund the buys). A ticker with no
    fresh price on d waits — a fill is never made at a stale price. A buy that is scaled down or
    dropped for lack of cash is SAID (notes -> push + log), never only logged."""
    notes = notes if notes is not None else []
    keep = []
    pend = sorted(st["pending"], key=lambda o: 0 if o["op"] in ("SELL", "TRIM") else 1)
    buys = []
    for o in pend:
        if o["decided_on"] >= d:
            keep.append(o)
            continue
        tk = o["ticker"]
        if not _fresh(c, tk, d):
            keep.append(o)
            continue
        px = _close_on(c, tk, d)
        if o["op"] == "SELL":
            p = st["positions"].pop(tk, None)
            if not p:
                continue
            fills.append(_trade(c, st, d, tk, "SELL", p["units"], px, o["reason"], o.get("note", ""),
                                o["decided_on"]))
            _set_call(tk, "EXIT", thesis=f"Flagship fund sold ({o['reason']}): {o.get('note', '')}"[:240],
                      price=round(px, 2), as_of=d)
        elif o["op"] == "TRIM":
            p = st["positions"].get(tk)
            if not p:
                continue
            total, _, _ = _value(c, st, d)
            target_units = CAP_TRIM_TO * total / px
            cut = p["units"] - target_units
            if cut > 0:
                p["units"] = target_units
                fills.append(_trade(c, st, d, tk, "SELL", cut, px, "cap_trim",
                                    f"grew past {CAP_TRIGGER:.0%} of the fund, cut back to {CAP_TRIM_TO:.0%}",
                                    o["decided_on"]))
        elif o["op"] == "BUY":
            buys.append((o, px))
    if buys:
        total, _, _ = _value(c, st, d)
        want = sum(o["weight"] * total for o, _ in buys)
        room = max(0.0, st["cash"] - MIN_CASH * total)
        scale = min(1.0, room / (want * (1 + COST_BP / 1e4))) if want > 0 else 0.0
        for o, px in buys:
            spend = o["weight"] * total * scale
            if spend <= 0:
                log.warning("fund: no cash room to buy %s on %s — order dropped", o["ticker"], d)
                notes.append(f"BUY {o['ticker']} DROPPED — no cash above the {MIN_CASH:.0%} floor at the fill")
                continue
            if scale < 0.999:
                notes.append(f"BUY {o['ticker']} scaled to {scale:.0%} of its weight — cash ran short at the fill")
            units = spend / px
            tk = o["ticker"]
            st["positions"][tk] = {"units": units, "entry_date": d, "entry_px": px,
                                   "stop": o.get("stop"), "target": o.get("target"),
                                   "thesis": o.get("thesis", ""), "conviction": o.get("conviction", ""),
                                   "binary_events": o.get("binary_events", ""), "breach": None}
            f = _trade(c, st, d, tk, "BUY", units, px, "new", o.get("thesis", "")[:240], o["decided_on"])
            f["scaled"] = round(scale, 3) if scale < 0.999 else None
            fills.append(f)
            _set_call(tk, "BUY", conviction=o.get("conviction", ""), thesis=o.get("thesis", "")[:240],
                      stop=o.get("stop"), target=o.get("target"), price=round(px, 2), as_of=d)
    st["pending"] = keep


def _checks(c, st, d, sess_index):
    """End-of-day rules on d's closes (fresh prices only — a stale price never triggers)."""
    total, mv, _ = _value(c, st, d)
    pending_tk = {o["ticker"] for o in st["pending"]}
    notes = []
    for tk, p in st["positions"].items():
        if not _fresh(c, tk, d):
            continue
        px = _close_on(c, tk, d)
        # 1. thesis-check line
        if p.get("stop") and px <= p["stop"] and not p.get("breach"):
            p["breach"] = {"date": d, "close": round(px, 2), "line": p["stop"], "session": sess_index}
            notes.append(f"{tk} closed {px:.2f} through its thesis-check line {p['stop']} — research must answer "
                         f"HOLD (new line) or EXIT within {BREACH_GRACE} sessions")
        # 2. unanswered breach -> sell
        b = p.get("breach")
        if b and tk not in pending_tk and sess_index - b["session"] >= BREACH_GRACE:
            st["pending"].append({"op": "SELL", "ticker": tk, "reason": "unanswered_breach",
                                  "note": f"line {b['line']} broke {b['date']}, no review answered it in "
                                          f"{BREACH_GRACE} sessions", "decided_on": d})
            pending_tk.add(tk)
            notes.append(f"{tk}: thesis check unanswered for {BREACH_GRACE} sessions — fund sells at the next close")
        # 3. the cap
        if total > 0 and mv.get(tk, 0) / total > CAP_TRIGGER and tk not in pending_tk:
            st["pending"].append({"op": "TRIM", "ticker": tk, "reason": "cap_trim",
                                  "note": f"{mv[tk] / total:.0%} of the fund", "decided_on": d})
            pending_tk.add(tk)
            notes.append(f"{tk} is {mv[tk] / total:.0%} of the fund — cut back to {CAP_TRIM_TO:.0%} at the next close")
    return notes


# ----------------------------------------------------------------------------------------- init
def init(force=False):
    """Start the fund from the current frozen model book. Refuses if a fund already exists."""
    _refuse_on_mirror()
    if load_state() and not force:
        raise FundError("the fund already exists (cache/fund.json). It is never restarted silently.")
    import model_track as MT
    snap = MT.load_snapshot()
    if not snap:
        raise FundError("no model book to start from (cache/model_portfolio.json)")
    try:
        import verdicts as V
        calls = V.all_verdicts()
    except Exception:
        calls = {}
    d0 = snap["date"]
    with _conn() as c:
        _ensure(c)
        positions, invested = {}, 0.0
        for p in snap["positions"]:
            v = calls.get(p["ticker"]) or {}
            positions[p["ticker"]] = {
                "units": p["weight"] / p["entry"], "entry_date": d0, "entry_px": p["entry"],
                "stop": v.get("stop"), "target": v.get("target"), "thesis": v.get("thesis", ""),
                "conviction": v.get("conviction", ""), "binary_events": "", "breach": None}
            invested += p["weight"]
        spy0 = _close_on(c, "SPY", d0)
        st = {"fund_id": FUND_ID, "rules": RULES_VERSION, "inception": d0, "spy_inception": spy0,
              "seeded_from": snap["model_id"], "cash": 1.0 - invested, "positions": positions,
              "pending": [], "flags": [], "reviews": [], "last_processed": d0, "session_count": 0,
              "last_digest_week": None, "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        c.execute("DELETE FROM fund_nav WHERE fund_id=?", (FUND_ID,))   # only ever on a forced restart
        c.execute("INSERT OR REPLACE INTO fund_nav(fund_id,date,idx,spy,cash_w,cash_rate,stale_w) "
                  "VALUES(?,?,?,?,?,?,?)", (FUND_ID, d0, 1.0, 1.0, round(st["cash"], 5), None, 0.0))
        for tk, p in positions.items():
            c.execute("INSERT INTO fund_trades(fund_id,date,ticker,side,units,price,value,cost,reason,note,decided_on) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      (FUND_ID, d0, tk, "BUY", p["units"], p["entry_px"], p["units"] * p["entry_px"], 0.0,
                       "seed", f"seeded from {snap['model_id']}", d0))
    _save_state(st)
    return st


# --------------------------------------------------------------------------------------- update
def update(push=True):
    """Process every session since the last one, in order. Returns a summary dict (or None)."""
    _refuse_on_mirror()
    if not load_state():
        return None
    rates = _tbill_series()                  # the slow network step happens BEFORE taking the lock
    with _locked(timeout=180):
        res = _update_locked(rates, push)
    # notifications (network) happen AFTER the lock is released, so a review never waits on them
    if push and res and (res.get("fills") or res.get("notes")):
        _push_now(res["fills"], res["notes"])
    if push and res:
        _weekly_digest()
    return res


def _update_locked(rates, push):
    st = load_state()
    if not st:
        return None
    latest = _latest_session()
    if not latest or latest <= st["last_processed"]:
        return {"processed": 0, "last": st["last_processed"]}
    fills, notes, processed = [], [], 0
    with _conn() as c:
        _ensure(c)
        prev = st["last_processed"]
        # A run that committed its trades but died before saving cache/fund.json would replay the
        # same sessions next time: drop any ledger rows past the saved state so they are not doubled.
        c.execute("DELETE FROM fund_trades WHERE fund_id=? AND date>? AND reason!='seed'", (st["fund_id"], prev))
        for n in _rescale_splits(c, st):
            notes.append(f"{prev}: {n}")
        for d in _sessions(c, prev, latest):
            if not _market_closed_for(d):
                break                         # today's session is not finished — process it tonight
            # 1. cash earns the T-bill rate over the calendar days since the previous session
            r = _rate_on(rates, d)
            days = (datetime.strptime(d, "%Y-%m-%d") - datetime.strptime(prev, "%Y-%m-%d")).days
            if r is not None and st["cash"] > 0:
                st["cash"] *= 1 + (r / 100.0) * days / 365.0
            # 2. orders decided earlier fill at this close
            fill_notes = []
            _fill_pending(c, st, d, fills, fill_notes)
            notes.extend(f"{d}: {n}" for n in fill_notes)
            # 3. mark
            st["session_count"] = st.get("session_count", 0) + 1
            total, _, stale = _value(c, st, d)
            spy0 = st.get("spy_inception")
            spy = _close_on(c, "SPY", d)
            if stale <= STALE_NAV_LIMIT:
                c.execute("INSERT OR REPLACE INTO fund_nav(fund_id,date,idx,spy,cash_w,cash_rate,stale_w) "
                          "VALUES(?,?,?,?,?,?,?)",
                          (st["fund_id"], d, round(total, 6), round(spy / spy0, 6) if spy and spy0 else None,
                           round(st["cash"] / total, 5) if total else None, r, round(stale, 3)))
            else:
                log.warning("fund: %.0f%% of weight stale on %s — NAV not written", stale * 100, d)
            # 4. end-of-day rules (decide; fills happen next session)
            for n in _checks(c, st, d, st["session_count"]):
                notes.append(f"{d}: {n}")
            st["last_processed"] = prev = d
            processed += 1
    st.setdefault("log", []).extend(notes)
    st["log"] = st["log"][-200:]
    _save_state(st)
    return {"processed": processed, "last": st["last_processed"], "fills": fills, "notes": notes}


# --------------------------------------------------------------------------------------- review
def _live_sentinel_state():
    """The droplet's INTRADAY Sentinel state (its own runtime DB, read-only). The `states` table logs
    TRANSITIONS only, so the latest row is the current state however old it is — an age gate would
    let a FRAGILE state that has simply held for two days read as 'no live read' (fail-open)."""
    try:
        import os
        import sqlite3
        rt = Path(os.environ.get("SENTINEL_RUNTIME") or (ROOT / "runtime"))
        db = rt / "sentinel.db"
        if not db.exists():
            return None
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            r = con.execute("SELECT ts_utc, new_state FROM states ORDER BY ts_utc DESC LIMIT 1").fetchone()
        finally:
            con.close()
        return r[1] if r else None
    except Exception as e:
        log.debug("live sentinel: %s", e)
        return None


def _tactical_state():
    """The state new money is judged against: the WORSE of the droplet's live intraday read (when
    fresh) and the end-of-day state. End-of-day comes first from the snapshot the last refresh
    published (cheap — the direct API applies a review inside a ~20 s request), but only if it is for
    the latest session; otherwise recomputed the dashboard's way. None when no end-of-day read works
    (and None is not calm)."""
    eod = _eod_sentinel_state()
    live = _live_sentinel_state()
    if live in VETO_STATES:
        return live
    return eod


def _eod_sentinel_state():
    try:
        snap = json.loads((ROOT / "output" / "terminal_snapshot.json").read_text(encoding="utf-8"))
        if snap.get("market_date") == _latest_session() and (snap.get("sentinel") or {}).get("state"):
            return snap["sentinel"]["state"]
    except Exception as e:
        log.debug("tactical state (snapshot): %s", e)
    try:
        import build_dashboard as BD
        s = BD._sentinel()
        return (s or {}).get("state")
    except Exception as e:
        log.debug("tactical state: %s", e)
        return None


def _earnings_within(c, tk, d, days):
    end = (datetime.strptime(d, "%Y-%m-%d").date() + timedelta(days=days)).isoformat()
    r = c.execute("SELECT earnings_date FROM earnings_calendar WHERE ticker=? AND earnings_date>=? "
                  "AND earnings_date<=? ORDER BY earnings_date LIMIT 1", (tk, d, end)).fetchone()
    return r["earnings_date"] if r else None


def _new_names_this_month(st, month):
    n = sum(1 for o in st["pending"] if o["op"] == "BUY" and o["decided_on"][:7] == month)
    with _conn() as c:
        _ensure(c)
        n += c.execute("SELECT COUNT(*) FROM fund_trades WHERE fund_id=? AND side='BUY' AND reason='new' "
                       "AND substr(decided_on,1,7)=?", (st["fund_id"], month)).fetchone()[0]
    return n


def _num(x, what):
    """A number from a review field, or a ValueError that names the field ('8%' -> 8.0 is accepted)."""
    if isinstance(x, bool):
        raise ValueError(f"{what} must be a number, not {x!r}")
    if isinstance(x, (int, float)):
        return float(x)
    if isinstance(x, str):
        try:
            return float(x.strip().rstrip("%").replace("$", "").replace(",", ""))
        except ValueError:
            pass
    raise ValueError(f"{what} must be a number, not {x!r}")


def review(payload, dry_run=False, tactical_state="auto", source="review"):
    """Apply a review. payload = {"note": "...", "ops": [...]} — see FUND_RULES.md §4.
    Code enforces every gate; the research proposes, this refuses. Returns {accepted, refused, ...}.
    A malformed payload is REFUSED as a whole or per op — it never crashes (a crash would leave a
    queued intent retrying every 15 minutes and blocking its branch)."""
    if not dry_run:
        _refuse_on_mirror()
    if not load_state():
        raise FundError("no fund yet — run `fund.py init` on the host first")
    if not isinstance(payload, dict):
        raise FundError("a review is a JSON object {note, ops:[...]}")
    ops = payload.get("ops") or []
    if not isinstance(ops, list):
        raise FundError("'ops' must be a list of {action, ticker, ...} objects")
    # the tactical read can take seconds (a dashboard recompute) — do it BEFORE taking the lock
    has_buy = any(isinstance(op, dict) and str(op.get("action") or "").upper() == "BUY" for op in ops)
    veto = (_tactical_state() if tactical_state == "auto" else tactical_state) if has_buy else None
    if dry_run:
        return _review_locked(payload, ops, veto, has_buy, dry_run, source)
    with _locked(timeout=15):
        return _review_locked(payload, ops, veto, has_buy, dry_run, source)


def _review_locked(payload, ops, veto, has_buy, dry_run, source):
    st = load_state()
    d = _latest_session()
    if not d:
        raise FundError("no market session in the database — nothing to review against")
    month = d[:7]
    accepted, refused = [], []
    import model_track as MT
    try:
        import verdicts as V
        calls = V.all_verdicts()
    except Exception:
        calls = {}

    def no(op, why):
        op = op if isinstance(op, dict) else {}
        refused.append({"op": op.get("action"), "ticker": op.get("ticker"), "why": why})

    with _conn() as c:
        _ensure(c)
        _rescale_splits(c, st)
        total, mv, _ = _value(c, st, d)
        w_after = {tk: v / total for tk, v in mv.items()}
        cash_after = st["cash"] / total
        # orders already waiting count as done: a second review before the fill (or a retry through
        # both the direct line and the git queue) is judged against the fund those orders make
        for o in st["pending"]:
            if o["op"] == "SELL":
                cash_after += w_after.pop(o["ticker"], 0.0)
            elif o["op"] == "TRIM" and w_after.get(o["ticker"], 0) > CAP_TRIM_TO:
                cash_after += w_after[o["ticker"]] - CAP_TRIM_TO
                w_after[o["ticker"]] = CAP_TRIM_TO
            elif o["op"] == "BUY":
                w_after[o["ticker"]] = o["weight"]
                cash_after -= o["weight"] * (1 + COST_BP / 1e4)
        pending_by_tk = {}
        for o in st["pending"]:
            pending_by_tk.setdefault(o["ticker"], []).append(o)
        pending_tk = set(pending_by_tk)

        # SELLs and HOLD answers first
        for op in ops:
            if not isinstance(op, dict):
                no(op, f"each op must be an object, not {op!r}"[:200])
                continue
            act = str(op.get("action") or "").upper()
            tk = str(op.get("ticker") or "").upper().strip()
            op["ticker"] = tk
            if act not in ("SELL", "HOLD", "BUY"):
                no(op, f"unknown action {act!r} (BUY / SELL / HOLD)")
                continue
            if act == "BUY":
                continue
            if tk not in st["positions"]:
                no(op, f"{tk} is not in the fund")
                continue
            note = str(op.get("note") or "").strip()
            if len(note) < 20:
                no(op, "needs a researched note (20+ characters) — a sell or hold is an argument, not a click")
                continue
            waiting = pending_by_tk.get(tk, [])
            if act == "SELL":
                reason = op.get("reason")
                if reason not in SELL_REASONS:
                    no(op, f"reason must be one of {sorted(SELL_REASONS)} — 'something else ranks higher' "
                           f"is not a reason this fund sells for")
                    continue
                if any(o["op"] == "SELL" for o in waiting) or tk in {a["ticker"] for a in accepted}:
                    no(op, f"{tk} already has a sale waiting")
                    continue
                accepted.append({"op": "SELL", "ticker": tk, "reason": reason, "note": note[:300],
                                 "decided_on": d})
                cash_after += w_after.pop(tk, 0.0)
                pending_tk.add(tk)
            else:   # HOLD = answer a thesis check (optionally with a new line)
                if any(a["ticker"] == tk and a["op"] == "SELL" for a in accepted) or                         any(o["op"] == "SELL" and o.get("reason") != "unanswered_breach" for o in waiting):
                    no(op, f"{tk} has a researched SELL waiting — a HOLD cannot contradict it in the same fill")
                    continue
                try:
                    new_stop = None if op.get("stop") is None else _num(op.get("stop"), "stop")
                except ValueError as e:
                    no(op, str(e))
                    continue
                px = _close_on(c, tk, d)
                if new_stop is not None and px is not None and not (0 < new_stop < px):
                    no(op, f"new line {new_stop} must sit below the latest close {px:.2f}")
                    continue
                accepted.append({"op": "HOLD", "ticker": tk, "stop": new_stop, "note": note[:300],
                                 "decided_on": d})

        # BUYs
        n_new = _new_names_this_month(st, month)
        for op in ops:
            if not isinstance(op, dict) or str(op.get("action") or "").upper() != "BUY":
                continue
            tk = op["ticker"]
            try:
                w = _num(op.get("weight") if op.get("weight") is not None else 0, "weight")
                stop = None if op.get("stop") is None else _num(op.get("stop"), "stop")
                target = None if op.get("target") is None else _num(op.get("target"), "target")
            except ValueError as e:
                no(op, str(e))
                continue
            w = w / 100.0 if w > 1 else w
            px = _close_on(c, tk, d)
            thesis = str(op.get("thesis") or "").strip()
            if veto is None or veto in VETO_STATES:
                no(op, ("tactical state unknown — new money waits (unknown is not calm)" if veto is None
                        else f"Sentinel is {veto} — no new money into a breakdown; re-submit when it clears"))
                continue
            if not tk:
                no(op, "a BUY needs a ticker")
                continue
            if tk in st["positions"] or tk in pending_tk:
                no(op, f"{tk} is already in the fund or has an order waiting (no adds — weights are set once)")
                continue
            if px is None:
                no(op, f"no price for {tk} in the database")
                continue
            if not (0.02 <= w <= MAX_ENTRY_WEIGHT):
                no(op, f"weight {w:.0%} outside 2%..{MAX_ENTRY_WEIGHT:.0%}")
                continue
            if len(thesis) < 40:
                no(op, "Rule Zero: needs a researched thesis (40+ characters) — never a name from its score alone")
                continue
            if "binary_events" not in op:
                no(op, "must state binary_events (a dated trial readout, ruling or vote inside the hold) — "
                       "'none known' is an answer, silence is not (the ARWR lesson)")
                continue
            if stop is None or not (0 < stop < px):
                no(op, f"needs a thesis-check line below the latest close {px:.2f}")
                continue
            if (calls.get(tk) or {}).get("call") == "AVOID":
                no(op, f"{tk} is tagged AVOID (a known trap) — lift it through verdicts.py first, deliberately")
                continue
            e = _earnings_within(c, tk, d, EARNINGS_BLOCK_DAYS)
            if e:
                no(op, f"{tk} reports {e} — no new entry inside {EARNINGS_BLOCK_DAYS} days of a print; "
                       f"re-submit after it")
                continue
            if not _has_future_print(c, tk, d):
                # missing is not "no print": the research must say when it reports
                nxt = str(op.get("next_print") or "").strip()
                if not nxt:
                    no(op, f"the terminal has no upcoming report date for {tk} — research must state "
                           f"next_print (YYYY-MM-DD, or 'none scheduled')")
                    continue
                try:
                    nd = datetime.strptime(nxt[:10], "%Y-%m-%d").date()
                    if nd <= datetime.strptime(d, "%Y-%m-%d").date() + timedelta(days=EARNINGS_BLOCK_DAYS) \
                            and nd >= datetime.strptime(d, "%Y-%m-%d").date():
                        no(op, f"{tk} reports {nxt[:10]} (per research) — no new entry inside "
                               f"{EARNINGS_BLOCK_DAYS} days of a print")
                        continue
                except ValueError:
                    pass                          # 'none scheduled' / free text: accepted, recorded
            try:
                import deal_check as DC
                dc = DC.check([tk])[0]
            except Exception as ex:
                no(op, f"deal_check could not run ({type(ex).__name__}) — unknown is not calm; re-submit")
                continue
            if dc.get("suspect") and not op.get("deal_cleared"):
                no(op, f"deal_check: {tk} has the takeover-pinned signature ({'; '.join(dc.get('flags', []))}) "
                       f"— confirm from news and pass deal_cleared")
                continue
            if n_new >= MAX_NEW_PER_MONTH:
                no(op, f"already {n_new} new name(s) this month (cap {MAX_NEW_PER_MONTH}) — not overdoing it")
                continue
            if cash_after - w * (1 + COST_BP / 1e4) < MIN_CASH - 1e-9:
                no(op, f"not enough cash: {cash_after:.0%} free, {MIN_CASH:.0%} floor — sell first")
                continue
            trial = dict(w_after)
            trial[tk] = w
            conc = MT.concentration_check([{"ticker": t, "weight": x} for t, x in trial.items()])
            if not conc.get("ok"):
                no(op, f"theme concentration: {conc.get('top_label')} would be "
                       f"{(conc.get('top_weight') or 0):.0%} (cap {conc.get('max_theme', 0):.0%}) — pick an independent name")
                continue
            accepted.append({"op": "BUY", "ticker": tk, "weight": w, "stop": stop,
                             "target": target, "thesis": thesis[:400],
                             "conviction": str(op.get("conviction") or ""),
                             "binary_events": str(op.get("binary_events"))[:200],
                             "next_print": str(op.get("next_print") or "")[:40] or None, "decided_on": d})
            w_after[tk] = w
            cash_after -= w * (1 + COST_BP / 1e4)
            pending_tk.add(tk)
            n_new += 1

    result = {"as_of": d, "accepted": accepted, "refused": refused, "tactical": veto,
              "cash_after": round(cash_after, 4), "dry_run": dry_run}
    if dry_run:
        return result
    for a in accepted:
        if a["op"] == "HOLD":
            p = st["positions"][a["ticker"]]
            p["breach"] = None
            # an answer that arrives before the automatic sale fills cancels that sale
            st["pending"] = [o for o in st["pending"] if not (o["ticker"] == a["ticker"] and o["op"] == "SELL"
                                                              and o.get("reason") == "unanswered_breach")]
            if a.get("stop") is not None:
                p["stop"] = float(a["stop"])
            p.setdefault("checks", []).append({"date": d, "note": a["note"], "stop": a.get("stop")})
            _set_call(a["ticker"], "BUY", stop=p["stop"], refresh_only=True)   # refresh the line on the Calls tab
        else:
            st["pending"].append(a)
    st.setdefault("reviews", []).append({"date": d, "source": source, "note": str(payload.get("note") or "")[:600],
                                         "accepted": [(a["op"], a["ticker"]) for a in accepted],
                                         "refused": [(r["op"], r["ticker"], r["why"]) for r in refused]})
    _save_state(st)
    return result


def _has_future_print(c, tk, d):
    return c.execute("SELECT 1 FROM earnings_calendar WHERE ticker=? AND earnings_date>=? LIMIT 1",
                     (tk, d)).fetchone() is not None


# ------------------------------------------------------------------------------------- reporting
def _beta_and_dd(rows):
    """(beta vs SPY, fund max drawdown, SPY max drawdown) from the stored daily series."""
    idx = [r["idx"] for r in rows if r["idx"] is not None and r["spy"] is not None]
    spy = [r["spy"] for r in rows if r["idx"] is not None and r["spy"] is not None]
    beta = None
    if len(idx) >= 21:
        fr = [idx[i] / idx[i - 1] - 1 for i in range(1, len(idx))]
        sr = [spy[i] / spy[i - 1] - 1 for i in range(1, len(spy))]
        ms, mf = sum(sr) / len(sr), sum(fr) / len(fr)
        var = sum((s - ms) ** 2 for s in sr)
        if var > 0:
            beta = round(sum((f - mf) * (s - ms) for f, s in zip(fr, sr)) / var, 2)

    def mdd(xs):
        peak, worst = None, 0.0
        for x in xs:
            peak = x if peak is None or x > peak else peak
            worst = min(worst, x / peak - 1)
        return round(worst * 100, 2) if xs else None
    return beta, mdd(idx), mdd(spy)


def summary():
    """Everything the dashboard / phone / status needs. No dollar figures exist in the fund at all:
    it is an index (1.0 = inception) and weights."""
    st = load_state()
    if not st:
        return None
    with _conn() as c:
        _ensure(c)
        rows = [dict(r) for r in c.execute("SELECT date,idx,spy,cash_w,cash_rate FROM fund_nav WHERE fund_id=? "
                                           "ORDER BY date", (st["fund_id"],)).fetchall()]
        trades = [dict(r) for r in c.execute(
            "SELECT date,ticker,side,price,reason,note FROM fund_trades WHERE fund_id=? ORDER BY id DESC LIMIT 40",
            (st["fund_id"],)).fetchall()]
        d = st["last_processed"]
        _rescale_splits(c, st)                 # in memory only — a split must not display as -75%
        total, mv, _ = _value(c, st, d)
        pos = []
        for tk, p in sorted(st["positions"].items(), key=lambda kv: -mv.get(kv[0], 0)):
            px = _close_on(c, tk, d)
            pos.append({"ticker": tk, "weight": round(mv[tk] / total, 4) if total else None,
                        "entry_date": p["entry_date"], "entry_px": round(p["entry_px"], 2),
                        "px": round(px, 2) if px else None,
                        "ret": round((px / p["entry_px"] - 1) * 100, 2) if px else None,
                        "stop": p.get("stop"), "target": p.get("target"),
                        "thesis": p.get("thesis", ""), "breach": p.get("breach"),
                        "next_earnings": _earnings_within(c, tk, d, 30)})
        frozen = []
        for fid in [r[0] for r in c.execute("SELECT DISTINCT fund_id FROM fund_nav WHERE fund_id LIKE 'frozen:%'")]:
            fr = c.execute("SELECT MIN(date) a, MAX(date) b FROM fund_nav WHERE fund_id=?", (fid,)).fetchone()
            last = c.execute("SELECT idx,spy FROM fund_nav WHERE fund_id=? ORDER BY date DESC LIMIT 1", (fid,)).fetchone()
            frozen.append({"id": fid.split(":", 1)[1], "from": fr["a"], "to": fr["b"],
                           "ret": round((last["idx"] - 1) * 100, 2),
                           "spy": round((last["spy"] - 1) * 100, 2) if last["spy"] else None})
    last = rows[-1] if rows else None
    ret = round((last["idx"] - 1) * 100, 2) if last else None
    spy = round((last["spy"] - 1) * 100, 2) if last and last["spy"] else None
    beta, dd, spy_dd = _beta_and_dd(rows)
    reviews = st.get("reviews") or []
    last_review = reviews[-1]["date"] if reviews else None
    since_review = (datetime.strptime(d, "%Y-%m-%d") - datetime.strptime(last_review or st["inception"], "%Y-%m-%d")).days
    return {"fund_id": st["fund_id"], "rules": st["rules"], "inception": st["inception"],
            "seeded_from": st.get("seeded_from"), "as_of": d, "days": len(rows),
            "hist": [{"date": r["date"], "idx": r["idx"], "spy": r["spy"]} for r in rows],
            "ret": ret, "spy_ret": spy, "alpha": round(ret - spy, 2) if ret is not None and spy is not None else None,
            "beta": beta, "max_dd": dd, "spy_max_dd": spy_dd,
            "cash_w": round(st["cash"] / total, 4) if total else None,
            "cash_rate": last.get("cash_rate") if last else None,
            "positions": pos, "trades": trades,
            "pending": [{k: o.get(k) for k in ("op", "ticker", "reason", "note", "decided_on", "weight")}
                        for o in st["pending"]],
            "checks_due": [p["ticker"] for p in pos if p.get("breach")],
            "last_review": last_review, "review_overdue": since_review > REVIEW_EVERY_DAYS,
            "days_since_review": since_review, "frozen": frozen,
            "log": (st.get("log") or [])[-12:]}


def status():
    s = summary()
    if not s:
        print("No fund yet. On the host: python fund.py init")
        return
    print(f"JARVIS FLAGSHIP FUND — since {s['inception']} (seeded from {s['seeded_from']}) · as of {s['as_of']}")
    if s["ret"] is not None:
        print(f"  fund {s['ret']:+.2f}% · SPY {s['spy_ret']:+.2f}% · alpha {s['alpha']:+.2f} pts"
              f" · beta {s['beta'] if s['beta'] is not None else 'n/a (<21 days)'}"
              f" · worst drop {s['max_dd']}% (SPY {s['spy_max_dd']}%)")
    print(f"  cash {s['cash_w'] * 100:.1f}% earning {s['cash_rate'] if s['cash_rate'] is not None else 'n/a'}%/yr")
    for p in s["positions"]:
        br = f"  ⚠ CHECK DUE (broke {p['breach']['line']} on {p['breach']['date']})" if p.get("breach") else ""
        ret = f"{p['ret']:+6.1f}%" if p.get("ret") is not None else "    n/a"
        wt = f"{p['weight'] * 100:5.1f}%" if p.get("weight") is not None else "  n/a"
        print(f"   {p['ticker']:6} {wt}  {ret} since {p['entry_date']}"
              f"  line {p['stop']}{br}")
    if s["pending"]:
        print("  waiting to fill at the next close:")
        for o in s["pending"]:
            print(f"   {o['op']} {o['ticker']} ({o.get('reason') or ''}) decided {o['decided_on']}")
    print(f"  last review: {s['last_review'] or 'none yet'} ({s['days_since_review']}d ago"
          f"{' — OVERDUE' if s['review_overdue'] else ''})")
    for f in s["frozen"]:
        print(f"  [unmanaged record] {f['id']}: {f['from']} → {f['to']} {f['ret']:+.2f}% vs SPY {f['spy']:+.2f}%")


# ------------------------------------------------------------------------------------- push
def _push_now(fills, notes):
    try:
        import alerts
        lines = [f"{f['side']} {f['ticker']} @ {f['price']} ({f['reason']})" for f in fills] + notes[:6]
        alerts.notify("Jarvis Fund", "Flagship fund (paper):\n" + "\n".join(lines) +
                      "\n\nThe fund's own book, not your account. Details: Build tab.", tags="briefcase")
    except Exception as e:
        log.debug("fund push: %s", e)


def _weekly_digest():
    """Once per ISO week, only if something needs attention: thesis checks due, prints inside a week,
    a review overdue. Silence when nothing does. The week is marked under the lock; the push is sent
    after it is released."""
    wk = date.today().isocalendar()
    key = f"{wk[0]}-W{wk[1]:02d}"
    try:
        with _locked(timeout=30):
            st2 = load_state()
            if not st2 or st2.get("last_digest_week") == key:
                return
            st2["last_digest_week"] = key
            _save_state(st2)
    except FundBusy:
        return                                # next refresh sends it
    s = summary()
    if not s:
        return
    items = []
    if s["checks_due"]:
        items.append("Thesis checks due: " + ", ".join(s["checks_due"]))
    soon = [f"{p['ticker']} {p['next_earnings']}" for p in s["positions"] if p.get("next_earnings")
            and p["next_earnings"] <= (datetime.strptime(s["as_of"], "%Y-%m-%d").date() + timedelta(days=7)).isoformat()]
    if soon:
        items.append("Reports this week: " + ", ".join(soon))
    if s["review_overdue"]:
        items.append(f"Monthly review overdue ({s['days_since_review']} days)")
    if items:
        try:
            import alerts
            perf = (f"Fund {s['ret']:+.1f}% vs SPY {s['spy_ret']:+.1f}% since {s['inception']}\n"
                    if s["ret"] is not None else "")
            alerts.notify("Jarvis Fund weekly", perf + "\n".join(items), tags="briefcase")
        except Exception as e:
            log.debug("fund digest: %s", e)


# ------------------------------------------------------------------------- unmanaged frozen record
def record_frozen():
    """The archived FROZEN books, re-marked from their stored entries, kept as fund_id 'frozen:<id>'.
    Labelled unmanaged everywhere: they had no rules and no stops acted on, and the managed fund is
    not credited with them. Idempotent."""
    import model_track as MT
    snap = MT.load_snapshot() or {}
    books = [b for b in (snap.get("archived") or []) if b.get("date") and b.get("archived_on")
             and b["archived_on"] > b["date"]]
    out = []
    with _conn() as c:
        _ensure(c)
        for b in books:
            fid = f"frozen:{b['model_id']}"
            c.execute("DELETE FROM fund_nav WHERE fund_id=?", (fid,))
            spy0 = _close_on(c, "SPY", b["date"])
            for d in [b["date"]] + _sessions(c, b["date"], b["archived_on"]):
                idx = b.get("cash_pct", 0.0)
                for p in b["positions"]:
                    px = _close_on(c, p["ticker"], d) or p["entry"]
                    idx += p["weight"] * px / p["entry"]
                spy = _close_on(c, "SPY", d)
                c.execute("INSERT OR REPLACE INTO fund_nav(fund_id,date,idx,spy,cash_w,cash_rate,stale_w) "
                          "VALUES(?,?,?,?,?,?,?)", (fid, d, round(idx, 6),
                                                    round(spy / spy0, 6) if spy and spy0 else None,
                                                    b.get("cash_pct"), None, None))
            out.append(fid)
    return out


# ----------------------------------------------------------------------------------------- CLI
def _read_payload(arg):
    raw = sys.stdin.read() if arg == "-" else Path(arg).read_text(encoding="utf-8")
    return json.loads(raw)


def _print_review(r):
    print(f"REVIEW as of {r['as_of']}{' (DRY RUN — nothing written)' if r['dry_run'] else ''} · "
          f"tactical state {r['tactical'] or 'n/a'} · cash after ~{r['cash_after'] * 100:.0f}%")
    for a in r["accepted"]:
        extra = f" {a['weight']:.0%} line {a['stop']}" if a["op"] == "BUY" else (f" ({a.get('reason')})" if a["op"] == "SELL" else "")
        print(f"  ACCEPTED {a['op']} {a['ticker']}{extra}" + ("" if a["op"] == "HOLD" else " — fills at the next close"))
    for x in r["refused"]:
        print(f"  REFUSED  {x['op']} {x['ticker']}: {x['why']}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    try:
        if cmd == "init":
            st = init(force="--force" in sys.argv)
            print(f"FUND STARTED {st['inception']} from {st['seeded_from']}: {len(st['positions'])} names, "
                  f"{st['cash'] * 100:.0f}% cash")
            print("frozen records:", record_frozen())
            print(update(push=False))
        elif cmd == "update":
            print(update())
        elif cmd == "status":
            status()
        elif cmd in ("review", "check"):
            if len(sys.argv) < 3:
                raise SystemExit(f"usage: fund.py {cmd} FILE.json  (or - for stdin)")
            r = review(_read_payload(sys.argv[2]), dry_run=(cmd == "check"))
            _print_review(r)
        elif cmd == "frozen":
            print(record_frozen())
        else:
            print(__doc__)
    except FundError as e:
        print(f"REFUSED: {e}")
        sys.exit(2)
    except FundBusy as e:
        print(f"BUSY: {e}")
        sys.exit(3)
