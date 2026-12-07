"""Tests for the 2026-11-16 stale-call fix (monitor._close_unanswered).

The stop-breach push told him "you don't hold this — close the call", fired once, and nothing ever
closed it: ARWR sat 44 sessions under its stop as a live BUY, KLIC 80, HWM 49. The monitor now closes
an UNHELD BUY whose breach goes unanswered UNANSWERED_CLOSE_SESSIONS sessions into the ledger as
STOP-UNANSWERED — never a held name, never a Flagship Fund name, never on a mirror, never when the
held list is unknown. Fails on the old code (no _breach_episode; STALE stays open).
No network: throwaway SQLite + a temp verdicts store. Run:  python tests/test_stale_calls.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")
TMP = Path(tempfile.mkdtemp(prefix="jarvis-stale-"))
os.environ["JARVIS_VERDICTS_STORE"] = str(TMP / "verdicts.json")   # before verdicts is imported
os.environ["JARVIS_FORCE_ROLE"] = "HOST"

import pandas as pd  # noqa: E402
import database  # noqa: E402
import monitor as M  # noqa: E402
import verdicts as V  # noqa: E402
import alerts  # noqa: E402
import fund  # noqa: E402
import terminal_host  # noqa: E402
from data import portfolio_loader  # noqa: E402

DATES = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-10-01", periods=30)]
STOP = 50.0
B, C = 45.0, 55.0          # a close below / at-or-above the stop

fails = []


def check(name, cond):
    print(("  ok   " if cond else "  FAIL ") + name)
    if not cond:
        fails.append(name)


PORTFOLIO = TMP / "portfolio.json"
portfolio_loader._PORTFOLIO_FILE = PORTFOLIO


def setup(series, calls, held, fund_positions=(), fund_pending=(), synced=None):
    """series: {ticker: [closes over the LAST len() dates]}; calls: {ticker: (call, date)}."""
    database.DB_PATH = TMP / f"t{len(fails)}_{id(series)}.db"
    with database.get_conn() as c:
        c.execute("CREATE TABLE IF NOT EXISTS daily_prices (ticker TEXT, date TEXT, open REAL, high REAL,"
                  " low REAL, close REAL, volume INTEGER, adj_close REAL, PRIMARY KEY (ticker, date))")
        c.execute("DELETE FROM daily_prices")
        rows = []
        for i in range(55):                                    # >= 50 names make a market date
            rows += [(f"F{i:02d}", d, 1, 1, 1, 1, 1, 1) for d in DATES]
        for t, closes in series.items():
            ds = DATES[-len(closes):]
            rows += [(t, d, p, p, p, p, 1, p) for d, p in zip(ds, closes)]
        c.executemany("INSERT INTO daily_prices VALUES (?,?,?,?,?,?,?,?)", rows)
    store = {"updated_at": None, "verdicts": {
        t: {"ticker": t, "call": call, "conviction": "med", "thesis": "test", "price_at_call": 60.0,
            "first_seen": DATES[0], "date": d, "source": "jarvis", "stop": STOP, "target": 90.0,
            "buy_below": None} for t, (call, d) in calls.items()}}
    V.STORE.write_text(json.dumps(store), encoding="utf-8")
    if V.HISTORY_STORE.exists():
        V.HISTORY_STORE.unlink()
    portfolio_loader.get_held_tickers = lambda: list(held)
    PORTFOLIO.write_text(json.dumps({"synced_at": synced or DATES[-1], "stocks": []}), encoding="utf-8")
    fund.STATE = TMP / "fund.json"
    if fund_positions or fund_pending:
        fund.STATE.write_text(json.dumps({"positions": {t: {} for t in fund_positions},
                                          "pending": [{"op": "BUY", "ticker": t} for t in fund_pending]}),
                              encoding="utf-8")
    elif fund.STATE.exists():
        fund.STATE.unlink()


pushes = []
alerts.notify = lambda title, msg, **k: pushes.append(title) or True
alerts._load = lambda: {}
alerts._save = lambda cfg: None
terminal_host.is_mirror = lambda: False
M.STATE_FILE = TMP / "level_state.json"


def main():
    print("1. the episode counter (pure)")
    E = M._breach_episode
    check("latest close above the stop -> 0", E([C, B, B], STOP) == 0)
    check("8 straight closes under -> 8", E([B] * 8, STOP) == 8)
    check("one bounce day does not reset the clock", E([B, B, B, C, B, B, B], STOP) == 7)
    check("two clear sessions end the episode", E([B, B, B, C, C, B, B], STOP) == 3)
    check("history running out on a clear day excludes it", E([B, B, C], STOP) == 2)

    old = DATES[0]
    print("2. the monitor closes a stale unheld BUY — and nothing else")
    setup({"STALE": [B] * 8, "HELDB": [B] * 8, "FUNDY": [B] * 8, "FRESH": [B] * 8, "SHORTRUN": [B] * 3,
           "BRIDGE": [B, B, B, C, B, B, B], "TWOCLR": [B, B, B, C, C, B, B], "HOLDC": [B] * 8,
           "OK": [C] * 8},
          {"STALE": ("BUY", old), "HELDB": ("BUY", old), "FUNDY": ("BUY", old),
           "FRESH": ("BUY", DATES[-3]), "SHORTRUN": ("BUY", old), "BRIDGE": ("BUY", old),
           "TWOCLR": ("BUY", old), "HOLDC": ("HOLD", old), "OK": ("BUY", old)},
          held=["HELDB", "HOLDC", "ZZZ"], fund_positions=["FUNDY"])
    # (FRESH above is re-recorded 2 sessions before the end; REREC below has 8 breach sessions in
    # total but the call was re-recorded after the first 5 -> only 3 count -> stays)
    pushes.clear()
    active, fired = M.check_levels()
    vs = V.all_verdicts()
    hist = {e["ticker"]: e for e in V.history()}
    check("STALE (unheld BUY, 8 sessions under) is closed", "STALE" not in vs)
    check("...banked in the ledger as STOP-UNANSWERED", hist.get("STALE", {}).get("close_reason") == "STOP-UNANSWERED")
    check("...with one CALL CLOSED push", pushes.count("CALL CLOSED: STALE") == 1)
    check("...and no stale breach banner left for it", all(e["ticker"] != "STALE" for e in active))
    check("BRIDGE (one bounce day inside the run) is closed", "BRIDGE" not in vs)
    check("a held BUY is never closed", "HELDB" in vs)
    check("a Flagship Fund name is never closed (the fund's own rule)", "FUNDY" in vs)
    check("a call re-recorded after the breach (answered) stays", "FRESH" in vs)
    check("under the session count stays", "SHORTRUN" in vs)
    check("two clear sessions restart the clock -> stays", "TWOCLR" in vs)
    check("a HOLD call is never closed here", "HOLDC" in vs)
    check("a BUY above its stop stays", "OK" in vs)
    check("fired list names the closes", "STALE:closed_unanswered" in fired)

    setup({"REREC": [B] * 8, "PEND": [B] * 8}, {"REREC": ("BUY", DATES[-4]), "PEND": ("BUY", old)},
          held=["ZZZ"], fund_pending=["PEND"])
    M.check_levels()
    vs = V.all_verdicts()
    check("re-recording the call mid-breach restarts the clock", "REREC" in vs)
    check("a name with a Flagship Fund order waiting is never closed", "PEND" in vs)

    print("3. fail-safe on unknowns")
    calls = {"STALE": ("BUY", old)}
    setup({"STALE": [B] * 8}, calls, held=["ZZZ"], synced="2026-10-20")
    M.check_levels()
    check("held list synced >7 days before the market date -> nothing closed", "STALE" in V.all_verdicts())
    setup({"STALE": [B] * 8}, calls, held=["ZZZ"])
    PORTFOLIO.write_text("{}", encoding="utf-8")
    M.check_levels()
    check("no sync date on the held list -> nothing closed", "STALE" in V.all_verdicts())
    setup({"STALE": [B] * 8, "OTHER": [B] * 8}, {"STALE": ("BUY", old), "OTHER": ("BUY", old)},
          held=["HELDX", "ZZZ"])
    real_close = V.close

    def boom(tk, reason="CLOSED"):
        if tk == "STALE":
            raise OSError("disk full")
        return real_close(tk, reason)
    V.close = boom
    pushes.clear()
    try:
        active, fired = M.check_levels()
        survived = True
    except Exception:
        survived, fired = False, []
    V.close = real_close
    check("a failed close does not crash the monitor", survived)
    check("...the other name still closes", "OTHER" not in V.all_verdicts() and "OTHER:closed_unanswered" in fired)
    check("...and no CALL CLOSED push for the one that failed", "CALL CLOSED: STALE" not in pushes)
    calls = {"STALE": ("BUY", old)}
    setup({"STALE": [B] * 8}, calls, held=[])
    M.check_levels()
    check("empty held list (portfolio.json missing) -> nothing closed", "STALE" in V.all_verdicts())
    setup({"STALE": [B] * 8}, calls, held=["ZZZ"])
    fund.STATE.write_text("{corrupt", encoding="utf-8")
    M.check_levels()
    check("unreadable fund state -> nothing closed", "STALE" in V.all_verdicts())
    setup({"STALE": [B] * 8}, calls, held=["ZZZ"])
    terminal_host.is_mirror = lambda: True
    M.check_levels()
    terminal_host.is_mirror = lambda: False
    check("on a mirror -> nothing closed", "STALE" in V.all_verdicts())
    setup({"STALE": [B] * 8}, calls, held=["ZZZ"])
    _, fired = M.check_levels(dry_run=True)
    check("dry run reports it but closes nothing", "STALE" in V.all_verdicts() and "STALE:closed_unanswered" in fired)

    print("\nALL OK" if not fails else f"\n{len(fails)} FAILURE(S)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
