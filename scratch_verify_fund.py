"""scratch_verify_fund.py — the Flagship Fund's rules, proved on a throwaway database.

Part A (synthetic prices, every rule): thesis-check line flags but does NOT sell; a HOLD answer
clears it; an unanswered breach sells after BREACH_GRACE sessions at the NEXT close; the 20% cap
trims to 15%; every review gate refuses what it must (Rule Zero thesis, binary_events, weight,
earnings inside 7 days, tactical veto incl. UNKNOWN, AVOID, monthly cap, cash floor, sell reasons);
orders fill at the next session's close, never the decision day; costs are charged; cash accrues
the T-bill rate; replaying missed days in one run == processing them one at a time.

Part B (a COPY of the real database): the fund seeded from the live model book reproduces the
legacy model_history NAV (cash earning 0 there, the T-bill rate here) and the frozen-book record
matches the archived books.

Never touches the real cache.     python scratch_verify_fund.py   ->  "ALL OK" or the failures
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FAILS: list[str] = []


def check(name, cond, detail=""):
    print(("  ok   " if cond else "  FAIL ") + name + (f"  [{detail}]" if detail else ""))
    if not cond:
        FAILS.append(name)


def _sessions(n, start=date(2026, 1, 5)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _mk_db(path, days, px):
    """px: {ticker: [close per day]}; adds 60 filler names so every day is a real session."""
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE daily_prices(ticker TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, "
              "volume REAL, PRIMARY KEY(ticker,date))")
    c.execute("CREATE TABLE earnings_calendar(ticker TEXT, earnings_date TEXT, estimate_eps REAL, actual_eps REAL, "
              "surprise_pct REAL, PRIMARY KEY(ticker,earnings_date))")
    for i in range(60):
        px.setdefault(f"FILL{i}", [10.0] * len(days))
    for tk, series in px.items():
        for d, v in zip(days, series):
            if v is not None:
                c.execute("INSERT INTO daily_prices(ticker,date,close) VALUES(?,?,?)", (tk, d, v))
    c.commit()
    c.close()


def _setup(tmp, days, px, snapshot):
    import database, fund, model_track, alerts
    db = tmp / "jarvis.db"
    _mk_db(db, days, px)
    database.DB_PATH = db
    fund.STATE = tmp / "fund.json"
    fund.LOCK = tmp / "fund.lock"
    fund.RATE_CACHE = tmp / "rates.json"
    model_track.SNAP = tmp / "model_portfolio.json"
    model_track.SNAP.write_text(json.dumps(snapshot), encoding="utf-8")
    for f in (fund.STATE, fund.RATE_CACHE):
        if f.exists():
            f.unlink()
    return db


def part_a():
    print("\nPART A — synthetic rules")
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-fund-"))
    os.environ["JARVIS_VERDICTS_STORE"] = str(tmp / "verdicts.json")
    os.environ["JARVIS_FORCE_ROLE"] = "HOST"
    sys.path.insert(0, str(ROOT))
    import fund, model_track, alerts
    pushed = []
    alerts.notify = lambda *a, **k: pushed.append(a) or True
    fund._tbill_series = lambda: {}                          # cash earns 0 unless a test sets it
    model_track.concentration_check = lambda pos, mt=None: {"ok": True}
    import deal_check
    deal_check.check = lambda t: [{"suspect": False, "flags": []}]
    days = _sessions(40)
    n = len(days)
    # AAA: breaks its line (90) on day 3 and is answered with HOLD; BBB breaks on day 5, unanswered;
    # CCC: rockets so it passes the 20% cap; SPY flat-ish.
    px = {
        "SPY": [100 + 0.1 * i for i in range(n)],
        "AAA": [100, 98, 95, 89, 88] + [92] * (n - 5),
        "BBB": [50, 50, 49, 48, 47, 44] + [43] * (n - 6),
        "CCC": [20, 20, 21, 24, 30, 36, 40] + [42] * (n - 7),
        "DDD": [30.0] * n, "EEE": [40.0] * n, "FFF": [60.0] * n,
    }
    snap = {"model_id": "test-book", "date": days[0], "cash_pct": 0.55,
            "positions": [{"ticker": "AAA", "weight": 0.15, "entry": 100.0},
                          {"ticker": "BBB", "weight": 0.15, "entry": 50.0},
                          {"ticker": "CCC", "weight": 0.15, "entry": 20.0}], "archived": []}
    _setup(tmp, days, px, snap)
    import verdicts as V
    for tk, stop, e in (("AAA", 90, 100.0), ("BBB", 45, 50.0), ("CCC", 15, 20.0)):
        V.set_verdict(tk, "BUY", "med", f"{tk} thesis for the test book", "test", stop=stop,
                      price_at_call=e, as_of=days[0])
    st = fund.init()
    check("init: 3 names + 55% cash", len(st["positions"]) == 3 and abs(st["cash"] - 0.55) < 1e-9)
    check("init: stops carried from the Calls tab", st["positions"]["AAA"]["stop"] == 90)

    # process only the first 4 sessions (inception + 3): AAA closes 89 on day index 3
    import database
    real_latest = fund._latest_session
    fund._latest_session = lambda: days[3]
    fund.update()
    st = fund.load_state()
    check("line break FLAGS a check (no sell)", st["positions"]["AAA"]["breach"] is not None
          and "AAA" in st["positions"] and not any(o["ticker"] == "AAA" for o in st["pending"]))

    # HOLD answer with a new line clears it
    r = fund.review({"note": "check", "ops": [{"action": "HOLD", "ticker": "AAA", "stop": 80,
                                               "note": "trial on track, dip is the sector — line moved to 80"}]},
                    tactical_state="NORMAL")
    st = fund.load_state()
    check("HOLD answer clears the check + moves the line", st["positions"]["AAA"]["breach"] is None
          and st["positions"]["AAA"]["stop"] == 80, str(r["refused"]))
    check("HOLD answer refreshes the line on the Calls tab", V.all_verdicts()["AAA"]["stop"] == 80
          and "thesis" in V.all_verdicts()["AAA"]["thesis"])

    # run to day 5 (BBB 44 < 45 breaks on index 5); then 10 more sessions unanswered
    fund._latest_session = lambda: days[5]
    fund.update()
    st = fund.load_state()
    b = st["positions"]["BBB"]["breach"]
    check("BBB flagged on its breach day", b is not None and b["date"] == days[5])
    fund._latest_session = lambda: days[5 + fund.BREACH_GRACE - 1]
    fund.update()
    st = fund.load_state()
    check("not sold before the grace runs out", "BBB" in st["positions"] and
          not any(o["ticker"] == "BBB" for o in st["pending"]))
    fund._latest_session = lambda: days[5 + fund.BREACH_GRACE]
    fund.update()
    st = fund.load_state()
    sell = [o for o in st["pending"] if o["ticker"] == "BBB"]
    check("unanswered breach -> SELL decided", len(sell) == 1 and sell[0]["reason"] == "unanswered_breach"
          and sell[0]["decided_on"] == days[5 + fund.BREACH_GRACE])
    fund._latest_session = lambda: days[5 + fund.BREACH_GRACE + 1]
    fund.update()
    with sqlite3.connect(database.DB_PATH) as c:
        t = c.execute("SELECT date, price, cost, value FROM fund_trades WHERE ticker='BBB' AND side='SELL' AND reason='unanswered_breach'").fetchone()
    check("fills at the NEXT session's close, with cost", t is not None and t[0] == days[5 + fund.BREACH_GRACE + 1]
          and abs(t[1] - 43) < 1e-9 and abs(t[2] - t[3] * fund.COST_BP / 1e4) < 1e-9, str(t))
    check("the sell closes the call on the Calls tab", V.all_verdicts()["BBB"]["call"] == "EXIT")

    # CCC grew past 20% -> trim to 15% decided, filled next session
    with sqlite3.connect(database.DB_PATH) as c:
        tr = c.execute("SELECT date, reason FROM fund_trades WHERE ticker='CCC' AND side='SELL'").fetchall()
    check("cap: a name past 20% is cut back", any(x[1] == "cap_trim" for x in tr), str(tr))
    s = fund.summary()
    wC = next(p["weight"] for p in s["positions"] if p["ticker"] == "CCC")
    check("cap: weight sits at ~15% after the cut", 0.13 <= wC <= 0.19, f"{wC:.3f}")
    with sqlite3.connect(database.DB_PATH) as c:
        bad = c.execute("SELECT COUNT(*) FROM fund_trades WHERE reason NOT IN ('seed') AND date<=decided_on").fetchone()[0]
    check("every non-seed fill is after its decision", bad == 0, f"{bad} bad")

    # ---- review gates
    d = days[5 + fund.BREACH_GRACE + 1]
    good = {"action": "BUY", "ticker": "DDD", "weight": 8, "stop": 25,
            "thesis": "DDD: researched long-term thesis with a real moat and a multi-year runway",
            "binary_events": "none known", "next_print": "none scheduled"}
    def gate(op, ts="NORMAL"):
        return fund.review({"ops": [op]}, dry_run=True, tactical_state=ts)
    check("a clean BUY is accepted", len(gate(good)["accepted"]) == 1, str(gate(good)["refused"]))
    check("Rule Zero: short thesis refused", gate(dict(good, thesis="momentum 98"))["refused"])
    check("binary_events must be stated", gate({k: v for k, v in good.items() if k != "binary_events"})["refused"])
    check("weight over 14% refused", gate(dict(good, weight=20))["refused"])
    check("line above price refused", gate(dict(good, stop=35))["refused"])
    check("Sentinel DEFENSIVE vetoes new money", gate(good, "DEFENSIVE")["refused"])
    check("UNKNOWN tactical state is not calm", gate(good, None)["refused"])
    with sqlite3.connect(database.DB_PATH) as c:
        c.execute("INSERT INTO earnings_calendar(ticker,earnings_date) VALUES('DDD',?)",
                  ((date.fromisoformat(d) + timedelta(days=3)).isoformat(),))
    check("no entry inside 7 days of a print", gate(good)["refused"])
    V.set_verdict("EEE", "AVOID", "", "takeover trap", "test")
    check("AVOID names refused", gate(dict(good, ticker="EEE", stop=30))["refused"])
    sell_bad = {"action": "SELL", "ticker": "AAA", "reason": "ranked_lower", "note": "something else scores higher now"}
    check("'ranks lower' is not a sell reason", fund.review({"ops": [sell_bad]}, dry_run=True,
                                                            tactical_state="NORMAL")["refused"])
    sell_ok = dict(sell_bad, reason="thesis_broken", note="phase 3 failed its primary endpoint — thesis gone")
    check("a reasoned SELL is accepted", fund.review({"ops": [sell_ok]}, dry_run=True,
                                                     tactical_state="NORMAL")["accepted"])
    many = [dict(good, ticker=t, weight=5, stop=round(p * 0.8, 2)) for t, p in (("FFF", 60.0), ("FILL1", 10.0),
                                                                                ("FILL2", 10.0), ("FILL3", 10.0))]
    r = fund.review({"ops": many}, dry_run=True, tactical_state="NORMAL")
    check("max 3 new names a month", len(r["accepted"]) == 3 and len(r["refused"]) == 1,
          f"acc {len(r['accepted'])} ref {len(r['refused'])}")
    big = [dict(good, ticker=f"FILL{i}", weight=14, stop=8) for i in range(10, 13)]
    st = fund.load_state()
    r = fund.review({"ops": big}, dry_run=True, tactical_state="NORMAL")
    check("cash floor stops over-buying", any("cash" in x["why"] for x in r["refused"]) or
          fund.summary()["cash_w"] >= 3 * 0.14 + fund.MIN_CASH, str(r["refused"]))

    # ---- review hardening (2026-11-15 review findings)
    nopr = {k: v for k, v in good.items() if k != "next_print"}
    r = gate(dict(nopr, ticker="FFF", stop=50))
    check("no calendar date + no next_print -> refused (missing is not 'no print')",
          any("next_print" in x["why"] for x in r["refused"]), str(r["refused"]))
    r = gate(dict(good, ticker="FFF", stop=50, next_print=(date.fromisoformat(d) + timedelta(days=2)).isoformat()))
    check("research-stated print inside 7 days -> refused", r["refused"] and not r["accepted"], str(r["refused"]))
    real_dc = deal_check.check

    def _boom(t):
        raise RuntimeError("db locked")
    deal_check.check = _boom
    r = gate(dict(good, ticker="FFF", stop=50))
    check("deal screen cannot run -> BUY waits (fails closed)",
          bool(r["refused"]) and "deal_check" in r["refused"][0]["why"], str(r["refused"]))
    deal_check.check = real_dc
    r = gate(dict(good, ticker="FFF", stop=50, weight="8%"))
    check("'8%' as a weight is read as 8%", len(r["accepted"]) == 1 and abs(r["accepted"][0]["weight"] - 0.08) < 1e-9,
          str(r["refused"]))
    try:
        r = gate(dict(good, ticker="FFF", stop="fifty"))
        ok_ = bool(r["refused"]) and not r["accepted"]
    except Exception:
        ok_ = False
    check("a malformed number is refused, not a crash", ok_)
    try:
        r = fund.review({"ops": ["BUY FFF", 7]}, dry_run=True, tactical_state="NORMAL")
        ok_ = len(r["refused"]) == 2
    except Exception:
        ok_ = False
    check("non-object ops are refused, not a crash", ok_)
    try:
        fund.review({"ops": "BUY FFF"}, dry_run=True, tactical_state="NORMAL")
        ok_ = False
    except fund.FundError:
        ok_ = True
    check("ops that is not a list -> FundError (a refusal), not a TypeError", ok_)
    # pending orders count in the next review
    c0 = gate(dict(good, ticker="FILL20", weight=5, stop=8))["cash_after"]
    r = fund.review({"ops": [dict(good, ticker="FFF", stop=50, weight=8)]}, tactical_state="NORMAL")
    check("a real BUY is queued", [a["ticker"] for a in r["accepted"]] == ["FFF"], str(r["refused"]))
    c1 = gate(dict(good, ticker="FILL20", weight=5, stop=8))["cash_after"]
    check("a waiting BUY counts against cash in the next review",
          abs((c0 - c1) - 0.08 * (1 + fund.COST_BP / 1e4)) < 1e-6, f"{c0:.4f} -> {c1:.4f}")
    r = fund.review({"ops": [dict(good, ticker="FFF", stop=50, weight=8)]}, tactical_state="NORMAL")
    check("the same BUY sent twice is refused the second time", not r["accepted"] and bool(r["refused"]))
    # HOLD vs a waiting sale
    st = fund.load_state()
    st["positions"]["AAA"]["breach"] = {"date": d, "close": 70, "line": 80, "session": 1}
    st["pending"].append({"op": "SELL", "ticker": "AAA", "reason": "unanswered_breach", "note": "t", "decided_on": d})
    fund._save_state(st)
    r = fund.review({"ops": [{"action": "HOLD", "ticker": "AAA", "stop": 60,
                              "note": "late answer: the thesis is intact, the dip is the tape"}]},
                    tactical_state="NORMAL")
    st = fund.load_state()
    check("a late HOLD answer cancels the automatic sale", bool(r["accepted"]) and
          not any(o["ticker"] == "AAA" and o["op"] == "SELL" for o in st["pending"]), str(r["refused"]))
    st["pending"].append({"op": "SELL", "ticker": "AAA", "reason": "thesis_broken", "note": "t", "decided_on": d})
    fund._save_state(st)
    r = fund.review({"ops": [{"action": "HOLD", "ticker": "AAA", "note": "contradicting the researched sell here"}]},
                    dry_run=True, tactical_state="NORMAL")
    check("a HOLD cannot contradict a researched SELL waiting", bool(r["refused"]) and not r["accepted"])
    st["pending"] = [o for o in st["pending"] if o["ticker"] != "AAA"]
    fund._save_state(st)
    V.set_verdict("CCC", "EXIT", "", "closed for the test", "test")
    fund.review({"ops": [{"action": "HOLD", "ticker": "CCC", "note": "fund still holds it; thesis intact"}]},
                tactical_state="NORMAL")
    check("a HOLD answer never re-opens a closed call", V.all_verdicts()["CCC"]["call"] == "EXIT",
          V.all_verdicts()["CCC"]["call"])
    # one writer at a time
    with fund._locked():
        try:
            with fund._locked(timeout=0.5):
                ok_ = False
        except fund.FundBusy:
            ok_ = True
    check("a second writer waits for the lock, then reports BUSY (retried, not refused)", ok_)
    import inbox_apply
    real_review = fund.review

    def _busy(*a, **k):
        raise fund.FundBusy("busy")
    fund.review = _busy
    try:
        inbox_apply.apply_one({"kind": "fund_review", "review": {"ops": []}})
        ok_ = False
    except fund.FundBusy:
        ok_ = True
    fund.review = real_review
    check("inbox: a busy fund leaves the intent queued (raises), never 'refused'", ok_)

    # ---- replay determinism: one run over many days == day-by-day
    for f in (fund.STATE,):
        f.unlink()
    with sqlite3.connect(database.DB_PATH) as c:
        c.execute("DELETE FROM fund_nav"); c.execute("DELETE FROM fund_trades")
    fund.init()
    fund._latest_session = lambda: days[-1]
    fund.update()
    with sqlite3.connect(database.DB_PATH) as c:
        one = c.execute("SELECT date, idx FROM fund_nav WHERE fund_id=? ORDER BY date", (fund.FUND_ID,)).fetchall()
    fund.STATE.unlink()
    with sqlite3.connect(database.DB_PATH) as c:
        c.execute("DELETE FROM fund_nav"); c.execute("DELETE FROM fund_trades")
    fund.init()
    for i in range(1, n):
        fund._latest_session = (lambda k: (lambda: days[k]))(i)
        fund.update()
    with sqlite3.connect(database.DB_PATH) as c:
        many_ = c.execute("SELECT date, idx FROM fund_nav WHERE fund_id=? ORDER BY date", (fund.FUND_ID,)).fetchall()
    check("replaying missed days == day by day (no lookahead)", one == many_, f"{len(one)} vs {len(many_)} rows")

    # ---- T-bill accrual: 100% cash at 5%/yr for 365 days ~ +5%
    fund._tbill_series = lambda: {dd: 5.0 for dd in [(date(2026, 1, 1) + timedelta(days=k)).isoformat()
                                                    for k in range(400)]}
    st = fund.load_state()
    st["cash"], st["positions"], st["pending"] = 1.0, {}, []
    st["last_processed"] = days[0]
    fund._save_state(st)
    with sqlite3.connect(database.DB_PATH) as c:
        c.execute("DELETE FROM fund_nav WHERE date>?", (days[0],))
    fund._latest_session = lambda: days[-1]
    fund.update(push=False)
    with sqlite3.connect(database.DB_PATH) as c:
        last = c.execute("SELECT date, idx, cash_rate FROM fund_nav WHERE fund_id=? ORDER BY date DESC LIMIT 1",
                         (fund.FUND_ID,)).fetchone()
    cal = (date.fromisoformat(last[0]) - date.fromisoformat(days[0])).days
    check("cash earns the T-bill rate", abs(last[1] - (1 + 0.05 * cal / 365)) < 0.002 and last[2] == 5.0,
          f"{last[1]:.5f} after {cal}d")
    fund._latest_session = real_latest


def part_b():
    print("\nPART B — a copy of the real database")
    real_db = ROOT / "cache" / "jarvis.db"
    if not real_db.exists():
        print("  (skipped — no real database here)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-fund-real-"))
    shutil.copy(real_db, tmp / "jarvis.db")
    shutil.copy(ROOT / "cache" / "verdicts.json", tmp / "verdicts.json")
    os.environ["JARVIS_VERDICTS_STORE"] = str(tmp / "verdicts.json")
    import importlib, database, fund, model_track, alerts, verdicts
    importlib.reload(verdicts)
    database.DB_PATH = tmp / "jarvis.db"
    fund.STATE = tmp / "fund.json"
    fund.LOCK = tmp / "fund.lock"
    fund.RATE_CACHE = tmp / "rates.json"
    model_track.SNAP = tmp / "model_portfolio.json"
    shutil.copy(ROOT / "cache" / "model_portfolio.json", model_track.SNAP)
    alerts.notify = lambda *a, **k: True
    fund._tbill_series = lambda: {}
    fund._latest_session = database.get_latest_market_date
    import importlib as _il
    _il.reload(model_track)
    model_track.SNAP = tmp / "model_portfolio.json"
    st = fund.init()
    fund.update(push=False)
    s = fund.summary()
    with sqlite3.connect(tmp / "jarvis.db") as c:
        leg = dict(c.execute("SELECT date, nav FROM model_history WHERE model_id=?", (st["seeded_from"],)).fetchall())
        new = dict(c.execute("SELECT date, idx FROM fund_nav WHERE fund_id=?", (fund.FUND_ID,)).fetchall())
    common = sorted(set(leg) & set(new))
    diff = max((abs(leg[d] - new[d]) for d in common), default=None)
    check("fund NAV == legacy model NAV (cash at 0 both sides)", diff is not None and diff < 1e-4,
          f"{len(common)} common days, max diff {diff}")
    print(f"       fund since {s['inception']}: {s['ret']}% vs SPY {s['spy_ret']}%, cash {s['cash_w']}")
    fr = fund.record_frozen()
    s = fund.summary()
    j = next((f for f in s["frozen"] if f["id"] == "jarvis-hc-2026-07-29"), None)
    check("frozen 07-29 book re-marked as an UNMANAGED record", j is not None and abs(j["ret"] - 6.38) < 0.2
          and j["to"] == "2026-11-11", str(j))
    k = next((f for f in s["frozen"] if f["id"] == "jarvis-hc-2026-07-11"), None)
    check("frozen 07-11 book re-marked", k is not None and abs(k["ret"] - (-7.57)) < 0.2, str(k))
    import publish_terminal as PT

    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)
    hit = sorted(set(keys(s)) & set(PT.FORBIDDEN_KEYS))
    check("fund summary uses no key the phone scrubber drops", not hit, str(hit))


def part_c():
    print("\nPART C — splits, crash replay, partial sessions")
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-fund-c-"))
    os.environ["JARVIS_VERDICTS_STORE"] = str(tmp / "verdicts.json")
    import importlib, fund, verdicts, database
    importlib.reload(verdicts)
    days = _sessions(16)
    n = len(days)
    px = {"SPY": [100.0] * n, "SSS": [100.0] * n, "TTT": [50.0] * n}
    snap = {"model_id": "c-book", "date": days[0], "cash_pct": 0.85,
            "positions": [{"ticker": "SSS", "weight": 0.15, "entry": 100.0}], "archived": []}
    _setup(tmp, days, px, snap)
    fund._tbill_series = lambda: {}
    verdicts.set_verdict("SSS", "BUY", "med", "SSS thesis for the split test", "test", stop=80,
                         price_at_call=100.0, as_of=days[0])
    fund.init()
    fund._latest_session = lambda: days[4]
    fund.update(push=False)
    with sqlite3.connect(database.DB_PATH) as c:
        c.execute("UPDATE daily_prices SET close=close/4 WHERE ticker='SSS'")     # 4:1 split, history re-stated
    fund._latest_session = lambda: days[7]
    fund.update(push=False)
    with sqlite3.connect(database.DB_PATH) as c:
        nav = dict(c.execute("SELECT date, idx FROM fund_nav WHERE fund_id=?", (fund.FUND_ID,)).fetchall())
    st = fund.load_state()
    check("a 4:1 split is not booked as a -75% day", abs(nav[days[7]] - nav[days[4]]) < 1e-6,
          f"{nav[days[4]]} -> {nav[days[7]]}")
    p = st["positions"]["SSS"]
    check("split: units x4, entry and line re-scaled", abs(p["units"] - 0.15 / 100 * 4) < 1e-9
          and p["entry_px"] == 25.0 and p["stop"] == 20.0, str(p))
    # crash replay: a BUY decided on day 7 fills day 8; the state file is put back to before the fill
    st["pending"].append({"op": "BUY", "ticker": "TTT", "weight": 0.1, "stop": 40, "thesis": "t",
                          "decided_on": days[7]})
    fund._save_state(st)
    before = fund.STATE.read_text(encoding="utf-8")
    fund._latest_session = lambda: days[9]
    fund.update(push=False)
    fund.STATE.write_text(before, encoding="utf-8")       # the run 'died' after its DB commit
    fund.update(push=False)
    with sqlite3.connect(database.DB_PATH) as c:
        k = c.execute("SELECT COUNT(*) FROM fund_trades WHERE ticker='TTT' AND side='BUY'").fetchone()[0]
    check("a replay after a crash does not double the ledger", k == 1, f"{k} TTT buys")
    # a partial (intraday) session is never processed
    real = fund._market_closed_for
    fund._market_closed_for = lambda dd: dd < days[12]
    fund._latest_session = lambda: days[12]
    fund.update(push=False)
    check("today's unfinished session waits for tonight", fund.load_state()["last_processed"] == days[11])
    fund._market_closed_for = real


def main():
    part_a()
    part_c()
    part_b()
    print("\nALL OK" if not FAILS else f"\n{len(FAILS)} FAILED: {FAILS}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
