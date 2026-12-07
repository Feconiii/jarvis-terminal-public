"""Tests for the 2026-11-14 tested outside signals (tested_signals.py + the Market Brief wiring).

Six Bravos signals were graded in research/bravos-signals-2026-11-14.md; two held up and are shown
as brief lines: the 200-day trend gate (S&P + Nasdaq-100) and the midterm base rate. These tests
pin the honesty rules (n/a on short, stale or missing data), the rule's state machine, the
election-date rule (no hardcoded year) and the wiring into the brief and the daily price list.
No network: a throwaway SQLite file.
Run:  python tests/test_tested_signals.py"""
import datetime
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

import pandas as pd  # noqa: E402
import database  # noqa: E402
import tested_signals as TS  # noqa: E402

D = datetime.date


def _dates(n, start="2025-01-02"):
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start, periods=n)]


def _series(closes, start="2025-01-02"):
    return list(zip(_dates(len(closes), start), closes))


# ---------------------------------------------------------------- the rule itself

def test_band_state_needs_200_closes():
    assert TS.band_state(_series([100.0] * 199)) is None
    assert TS.band_state(_series([100.0] * 200)) is not None


def test_band_state_buffer_in_then_inside_then_out():
    closes = [100.0] * 220 + [106.0] * 5          # +6% over the line -> IN
    s = _series(closes)
    st = TS.band_state(s)
    assert st["state"] == "IN" and st["side"] == "above", st
    assert st["state_since"] == s[220][0], st
    # a dip just under the line but inside the 2% buffer: plain side flips, the rule stays IN
    s2 = _series(closes + [99.5])               # line ~100.15, buffer floor ~98.15
    st2 = TS.band_state(s2)
    assert st2["side"] == "below" and st2["state"] == "IN", st2
    # a close 3% under the line: OUT, dated that day
    s3 = _series(closes + [97.0])
    st3 = TS.band_state(s3)
    assert st3["state"] == "OUT" and st3["state_since"] == s3[-1][0], st3


def test_band_state_never_left_buffer_is_none_not_a_guess():
    st = TS.band_state(_series([100.0, 100.5] * 150))
    assert st["state"] is None, st


def test_crossings_count_whipsaws():
    base = [100.0] * 200
    wiggle = [103.0, 97.0] * 10                   # 20 closes alternating across the line
    st = TS.band_state(_series(base + wiggle))
    # the flat base sits ON the line (counts as below), so the first 103 is a crossing too: 20
    assert st["crossings_12m"] == 20, st
    # the buffered rule: the first 103 is its first decisive reading (not a switch), then every
    # 97/103 pair is outside the +/-2% buffer of a line that stays ~100 -> 19 switches
    assert st["rule_switches"] == 19, st


def test_buffer_absorbs_small_wiggles():
    st = TS.band_state(_series([100.0] * 200 + [106.0] * 30 + [104.0, 107.0] * 10))
    assert st["state"] == "IN" and st["rule_switches"] == 0 and st["crossings_12m"] >= 0, st


# ---------------------------------------------------------------- honesty: n/a, never a calm reading

def test_gate_stale_series_reads_na():
    s = _series([100.0] * 260)
    rows = TS.trend_gate({"SPY": s, "QQQ": s}, latest="2099-01-01", evidence=None)
    for r in rows:
        assert r["state"] is None and "stale" in r["reason"], r
        assert "n/a" in r["line"], r["line"]


def test_gate_missing_or_short_reads_na():
    s = _series([100.0] * 50)
    rows = TS.trend_gate({"SPY": s}, latest=s[-1][0], evidence=None)
    spy, qqq = rows
    assert spy["state"] is None and "only 50 closes" in spy["reason"], spy
    assert qqq["state"] is None and "no prices" in qqq["reason"], qqq


def test_missing_evidence_file_says_so():
    s = _series([100.0] * 220 + [106.0] * 5)
    out = TS.analyze({"SPY": s, "QQQ": s}, s[-1][0], today=D(2026, 11, 14),
                     evidence_path=str(Path(tempfile.mkdtemp()) / "nope.json"))
    assert out["evidence_ok"] is False
    assert "n/a (evidence file missing)" in out["trend_gate"][0]["line"]
    assert "n/a (evidence file missing)" in out["midterm"]["line"]


def test_shipped_evidence_file_loads_with_both_signals():
    ev = TS.load_evidence()
    assert ev and set(ev["trend_gate"]) == {"SPY", "QQQ"} and ev["midterm"]["n"] == 20, ev
    s = _series([100.0] * 220 + [106.0] * 5)
    line = TS.trend_gate({"QQQ": s}, s[-1][0], ev)[1]["line"]
    assert "cut the worst fall" in line and "switching" in line, line


# ---------------------------------------------------------------- midterm window (general rule)

def test_election_day_rule():
    assert TS.election_day(2026) == D(2026, 11, 3)
    assert TS.election_day(2022) == D(2022, 11, 8)
    assert TS.election_day(2018) == D(2018, 11, 6)
    assert TS.election_day(2030) == D(2030, 11, 5)


def test_midterm_window_opens_and_closes_by_rule():
    s = _series([100.0] * 600, start="2025-06-02")
    latest = s[-1][0]
    assert TS.midterm(D(2026, 11, 2), {"SPY": s}, latest, None) is None      # before the 2026 vote
    m = TS.midterm(D(2026, 11, 14), {"SPY": s}, latest, None)
    assert m and m["election_day"] == "2026-11-03" and m["month"] == 1, m
    assert TS.midterm(D(2027, 6, 1), {"SPY": s}, latest, None)["month"] == 7
    assert TS.midterm(D(2027, 11, 15), {"SPY": s}, latest, None) is None     # window closed
    assert TS.midterm(D(2029, 3, 1), {"SPY": s}, latest, None) is None       # non-midterm cycle
    assert TS.midterm(D(2030, 11, 20), {"SPY": s}, latest, None)["election_day"] == "2030-11-05"


def test_midterm_move_measured_from_election_close():
    dates = _dates(400, start="2026-01-02")
    closes = [100.0 if d <= "2026-11-03" else 110.0 for d in dates]
    s = list(zip(dates, closes))
    m = TS.midterm(D(2026, 11, 14), {"SPY": s}, s[-1][0], None)
    assert m["spy_since_pct"] == 10.0, m
    # a stale SPY never yields a number
    m2 = TS.midterm(D(2026, 11, 14), {"SPY": s}, "2099-01-01", None)
    assert m2["spy_since_pct"] is None and "n/a" in m2["line"], m2


# ---------------------------------------------------------------- wiring

def test_qqq_is_in_the_daily_price_list():
    from regime_engine import MACRO_TICKERS
    assert "QQQ" in MACRO_TICKERS and "SPY" in TS.TICKERS and "QQQ" in TS.TICKERS


def test_market_brief_carries_and_prints_the_tested_block():
    import market_brief
    real = database.DB_PATH
    try:
        database.DB_PATH = Path(tempfile.mkdtemp()) / "t.db"
        database.init_db()
        dates = _dates(260)
        with database.get_conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS security_type (ticker TEXT PRIMARY KEY, sec_type TEXT)")
            rows = []
            for k in range(55):          # >= 50 names so get_latest_market_date resolves
                rows += [(f"T{k}", d, 50.0) for d in dates]
            rows += [("SPY", d, 400.0 + i) for i, d in enumerate(dates)]
            rows += [("QQQ", d, 300.0 + i) for i, d in enumerate(dates)]
            c.executemany("INSERT INTO daily_prices (ticker, date, close) VALUES (?,?,?)", rows)
        d = market_brief.analyze()
        t = d["tested"]
        assert t and [r["ticker"] for r in t["trend_gate"]] == ["SPY", "QQQ"], t
        assert t["trend_gate"][0]["state"] == "IN", t["trend_gate"][0]
        d["bottom_line"] = market_brief.bottom_line(d)
        txt = market_brief.to_text(d)
        assert "TESTED OUTSIDE SIGNALS" in txt and "Nasdaq-100 (QQQ)" in txt, txt[:2000]
    finally:
        database.DB_PATH = real


def test_dashboard_card_escapes_the_lines():
    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")
    assert "Tested outside signals" in src
    assert "escH(r.line)" in src and "escH(T.midterm.line)" in src


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
