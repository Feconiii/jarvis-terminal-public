"""Tests for the 2026-11-13 split repair (data/market_data.repair_splits).

Prices are stored adjusted, the refresh only fetches forward, so a split left our pre-split rows at
the old scale (MTUM 4:1 on 2026-11-05 read as -76.5%). The repair rewrites a history ONLY when the
provider's own series lacks the jump. No network: a throwaway SQLite file and a fake provider.
Run:  python tests/test_split_repair.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

import pandas as pd  # noqa: E402
import database  # noqa: E402
from data import market_data as M  # noqa: E402

DATES = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2026-10-12", periods=20)]


def _frame(closes, offset=0):
    idx = pd.DatetimeIndex(DATES[offset:offset + len(closes)])
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes,
                         "Close": closes, "Volume": [1000] * len(closes)}, index=idx)


def _db(stored: dict):
    tmp = tempfile.mkdtemp()
    database.DB_PATH = Path(tmp) / "t.db"
    with database.get_conn() as c:
        c.execute("CREATE TABLE daily_prices (ticker TEXT, date TEXT, open REAL, high REAL, low REAL,"
                  " close REAL, volume INTEGER, adj_close REAL, PRIMARY KEY (ticker, date))")
        for t, closes in stored.items():
            c.executemany("INSERT INTO daily_prices VALUES (?,?,?,?,?,?,?,?)",
                          [(t, DATES[i], p, p, p, p, 1000, p) for i, p in enumerate(closes)])


def _closes(t):
    with database.get_conn() as c:
        return [r["close"] for r in c.execute(
            "SELECT close FROM daily_prices WHERE ticker=? ORDER BY date", (t,))]


SINGLE_CALLS: list = []


def _provider(frames, single=None):
    """Fake BOTH provider paths (the batch and the one-name second ask), so no test can ever
    fall through to real Yahoo. `single` = what the second ask returns (default: the same frames)."""
    calls = []
    single = frames if single is None else single
    SINGLE_CALLS.clear()

    def fake(group, period="3y", start=None, interval="1d"):
        calls.append(list(group))
        return {t: frames[t] for t in group if t in frames}

    def fake_one(t, period="3y", start=None, interval="1d"):
        SINGLE_CALLS.append(t)
        return single.get(t, pd.DataFrame())
    M.download_ohlcv_batch = fake
    M.download_ohlcv = fake_one
    M.RETRY_PAUSE_S = 0
    return calls


SPLIT_STORED = [280, 276, 272, 270, 272.86, 62.6, 63.8, 66.9, 66.7, 69.3]   # 4:1 on day 6, unadjusted
SPLIT_PROVIDER = [70, 69, 68, 67.5, 68.2, 62.6, 63.8, 66.9, 66.7, 69.3]      # provider re-adjusted


def test_unadjusted_split_is_rewritten_to_the_provider():
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_PROVIDER)})
    r = M.repair_splits()
    assert list(r["repaired"]) == ["MTUM"], r
    assert _closes("MTUM") == SPLIT_PROVIDER
    assert M.find_jump_suspects() == {}


def test_real_crash_the_provider_also_shows_is_left_alone():
    crash = [40, 41, 40, 42, 41, 16, 15, 15.5, 16, 15.8]       # a biotech readout: -61% for real
    _db({"BIO": crash})
    _provider({"BIO": _frame(crash)})
    r = M.repair_splits()
    assert r["real"] == ["BIO"] and not r["repaired"], r
    assert _closes("BIO") == crash


def test_isolated_unadjusted_bar_is_rewritten():
    stored = [231, 232, 464.4, 227.8, 228, 229, 230, 229, 231, 230]    # HON-style stray bar
    clean = [231, 232, 232.2, 227.8, 228, 229, 230, 229, 231, 230]
    _db({"HON": stored})
    _provider({"HON": _frame(clean)})
    r = M.repair_splits()
    assert "HON" in r["repaired"], r
    assert _closes("HON") == clean


def test_provider_silent_leaves_rows_untouched():
    _db({"MTUM": SPLIT_STORED})
    _provider({})
    r = M.repair_splits()
    assert r["no_data"] == ["MTUM"] and not r["repaired"], r
    assert _closes("MTUM") == SPLIT_STORED


def test_provider_missing_the_dates_is_not_proof():
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_PROVIDER[:4])})              # provider stops before the jump
    r = M.repair_splits()
    assert r["unconfirmed"] == ["MTUM"] and not r["repaired"] and not r["real"], r
    assert _closes("MTUM") == SPLIT_STORED


def test_split_on_a_real_move_day_is_still_repaired():
    # 4:1 split AND a real -30% on the same day: stored 4/0.7 = 5.7, provider 1/0.7 = 1.43.
    # The provider is not "flat", but the two disagree — our rows are stale.
    stored = [280, 276, 272, 270, 272, 47.6, 48, 49, 48.5, 49]
    clean = [70, 69, 68, 67.5, 68, 47.6, 48, 49, 48.5, 49]
    _db({"XYZ": stored})
    _provider({"XYZ": _frame(clean)})
    r = M.repair_splits()
    assert list(r["repaired"]) == ["XYZ"], r
    assert _closes("XYZ") == clean


def test_short_provider_frame_never_replaces_a_longer_history():
    # the provider carries the jump dates but fewer bars than we hold over its span
    _db({"MTUM": SPLIT_STORED})
    short = _frame(SPLIT_PROVIDER).drop(pd.Timestamp(DATES[2])).drop(pd.Timestamp(DATES[7]))
    _provider({"MTUM": short})
    r = M.repair_splits()
    assert r["no_data"] == ["MTUM"] and not r["repaired"], r
    assert _closes("MTUM") == SPLIT_STORED


def test_only_suspects_are_fetched_and_ticker_filter_holds():
    calm = [100, 101, 99, 100, 102, 101, 100, 99, 101, 100]
    _db({"MTUM": SPLIT_STORED, "SPY": calm, "OTHER": SPLIT_STORED})
    calls = _provider({"MTUM": _frame(SPLIT_PROVIDER)})
    r = M.repair_splits(["MTUM", "SPY"])
    assert calls == [["MTUM"]], calls                             # SPY calm, OTHER not in the run
    assert list(r["repaired"]) == ["MTUM"]
    assert _closes("OTHER") == SPLIT_STORED


def test_no_suspects_means_no_network():
    _db({"SPY": [100, 101, 99, 100, 102, 101, 100, 99, 101, 100]})
    calls = _provider({})
    r = M.repair_splits()
    assert calls == [] and r["suspects"] == 0


def test_frame_missing_its_start_within_slack_rescales_the_older_rows():
    # Yahoo starts 3 calendar days after our first bar: the 3 older rows are rescaled by the
    # factor measured on Yahoo's first date (0.25 for a 4:1), never deleted.
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_PROVIDER[3:], offset=3)})
    r = M.repair_splits()
    assert list(r["repaired"]) == ["MTUM"], r
    assert [round(x, 2) for x in _closes("MTUM")] == SPLIT_PROVIDER


def test_frame_missing_its_start_beyond_slack_is_refused():
    stored = [280] * 12 + [70] * 8                  # 4:1 on day 13 of 20
    clean = [70] * 20
    _db({"LONG": stored})
    _provider({"LONG": _frame(clean[8:], offset=8)})  # starts 12 calendar days late
    r = M.repair_splits()
    assert r["no_data"] == ["LONG"] and not r["repaired"], r
    assert _closes("LONG") == stored


def test_frame_missing_its_end_is_refused():
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_PROVIDER[:9])})  # no bar for our newest date
    r = M.repair_splits()
    assert r["no_data"] == ["MTUM"] and not r["repaired"], r
    assert _closes("MTUM") == SPLIT_STORED


def test_nan_volume_in_one_name_does_not_stop_the_others():
    bad = _frame(SPLIT_PROVIDER)
    bad.loc[bad.index[3], "Volume"] = float("nan")
    _db({"AAA": SPLIT_STORED, "ZZZ": SPLIT_STORED})
    _provider({"AAA": bad, "ZZZ": _frame(SPLIT_PROVIDER)})
    r = M.repair_splits()
    assert sorted(r["repaired"]) == ["AAA", "ZZZ"], r


def test_three_for_two_split_is_caught():
    stored = [150, 151, 150, 152, 151, 100.7, 101, 100, 102, 101]   # 3:2, ratio 1.5
    clean = [100, 100.7, 100, 101.3, 100.7, 100.7, 101, 100, 102, 101]
    _db({"TWO": stored})
    _provider({"TWO": _frame(clean)})
    r = M.repair_splits()
    assert list(r["repaired"]) == ["TWO"], r


def test_provider_glitch_jumpier_than_our_row_never_wins():
    ours = [40, 41, 40, 42, 41, 20, 20, 21, 20, 21]           # a real -51%
    glitch = [40, 41, 40, 42, 41, 13, 20, 21, 20, 21]         # Yahoo serves a bad bar: -68%
    _db({"BIO": ours})
    _provider({"BIO": _frame(glitch)})
    r = M.repair_splits()
    assert not r["repaired"], r
    assert _closes("BIO") == ours


OLD = "2026-12-31"        # a "today" long after DATES: every jump is settled (> 30 days old)


def test_confirmed_real_moves_are_not_downloaded_again():
    crash = [40, 41, 40, 42, 41, 16, 15, 15.5, 16, 15.8]
    _db({"BIO": crash})
    calls = _provider({"BIO": _frame(crash)})
    M.repair_splits(today=OLD)
    r = M.repair_splits(today=OLD)
    assert calls == [["BIO"]] and r["skipped_known"] == 1 and r["suspects"] == 0, (calls, r)


def test_remembered_pairs_are_asked_again_after_the_recheck_window():
    crash = [40, 41, 40, 42, 41, 16, 15, 15.5, 16, 15.8]
    _db({"BIO": crash})
    calls = _provider({"BIO": _frame(crash)})
    M.repair_splits(today=OLD)
    M.repair_splits(today=M._shift(OLD, M.MEMO_RECHECK_DAYS + 1))
    assert calls == [["BIO"], ["BIO"]], calls


def test_split_yahoo_adjusts_a_day_late_is_still_repaired():
    # refresh 1: Yahoo still serves the split day unadjusted (same jump as ours) → "real";
    # refresh 2: Yahoo has adjusted → must be repaired, not skipped as already-known.
    recent = M._shift(DATES[9], 1)
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_STORED)})
    r1 = M.repair_splits(today=recent)
    assert r1["real"] == ["MTUM"], r1
    _provider({"MTUM": _frame(SPLIT_PROVIDER)})
    r2 = M.repair_splits(today=M._shift(recent, 1))
    assert list(r2["repaired"]) == ["MTUM"], r2
    assert _closes("MTUM") == SPLIT_PROVIDER


def test_partial_frame_on_a_recent_jump_is_not_remembered():
    recent = M._shift(DATES[9], 1)
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_PROVIDER[:4])})
    assert M.repair_splits(today=recent)["unconfirmed"] == ["MTUM"]
    _provider({"MTUM": _frame(SPLIT_PROVIDER)})
    assert list(M.repair_splits(today=recent)["repaired"]) == ["MTUM"]


def test_older_rows_without_a_common_date_to_measure_the_factor_are_refused():
    # We hold days 0-1 and 12-19 (a 4:1 jump at 14->15); Yahoo starts at day 2. Our rows older
    # than Yahoo's window need rescaling, but we hold none in Yahoo's first 10 days to measure the
    # factor on -> refuse rather than guess it.
    _db({})
    held = [(0, 280), (1, 276)] + [(i, 280) for i in range(12, 15)] + [(i, 70) for i in range(15, 20)]
    with database.get_conn() as c:
        c.executemany("INSERT INTO daily_prices VALUES (?,?,?,?,?,?,?,?)",
                      [("MTUM", DATES[i], p, p, p, p, 1000, p) for i, p in held])
    _provider({"MTUM": _frame([70] * 18, offset=2)})
    r = M.repair_splits(today=OLD)
    assert r["no_data"] == ["MTUM"] and not r["repaired"], r
    assert len(_closes("MTUM")) == len(held)


def test_corrupt_memo_date_means_recheck_not_crash():
    memo = {"X|2025-01-02|2025-01-03": "garbage", "Y|a|b": 12345, "Z|a|b": None}
    for k in memo:
        assert M._memo_fresh(memo, k, "2026-11-13") is False, k
    assert M._memo_fresh({"K": "2026-11-01"}, "K", "2026-11-13") is True


def test_run_data_wires_the_repair_after_the_backfill():
    src = (ROOT / "run_data.py").read_text(encoding="utf-8")
    assert "repair_splits(price_tickers)" in src
    assert src.index("backfill_history(price_tickers)") < src.index("repair_splits(price_tickers)")
    assert src.index("repair_splits(price_tickers)") < src.index("# 4. Fundamentals")


# ── second ask (2026-11-14): the 02:00 UTC batch refused CRWD/CTVA/MTUM/SFBS/SUPN as no_data; the
#    same pass an hour later repaired all five. A batched refusal is asked again one name at a time.

def test_batch_frame_missing_the_newest_bar_is_asked_again_and_repaired():
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_PROVIDER[:9])}, single={"MTUM": _frame(SPLIT_PROVIDER)})
    r = M.repair_splits()
    assert list(r["repaired"]) == ["MTUM"] and r["asked_again"] == ["MTUM"], r
    assert SINGLE_CALLS == ["MTUM"]
    assert _closes("MTUM") == SPLIT_PROVIDER


def test_batch_that_omits_a_name_is_asked_again_and_repaired():
    _db({"CRWD": SPLIT_STORED, "APH": SPLIT_STORED})
    _provider({"APH": _frame(SPLIT_PROVIDER)},                  # CRWD missing from the batch answer
              single={"CRWD": _frame(SPLIT_PROVIDER)})
    r = M.repair_splits()
    assert sorted(r["repaired"]) == ["APH", "CRWD"] and not r["no_data"], r
    assert SINGLE_CALLS == ["CRWD"]                               # APH was settled: not asked twice


def test_thin_batch_frame_is_asked_again_and_repaired():
    _db({"SFBS": SPLIT_STORED})
    thin = _frame(SPLIT_PROVIDER).drop(pd.Timestamp(DATES[2])).drop(pd.Timestamp(DATES[7]))
    _provider({"SFBS": thin}, single={"SFBS": _frame(SPLIT_PROVIDER)})
    r = M.repair_splits()
    assert list(r["repaired"]) == ["SFBS"], r
    assert _closes("SFBS") == SPLIT_PROVIDER


def test_second_ask_keeps_every_guard_and_reports_why():
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_PROVIDER[:9])})              # both asks end a day early
    r = M.repair_splits()
    assert r["no_data"] == ["MTUM"] and not r["repaired"], r
    assert "short tail" in r["reasons"]["MTUM"], r["reasons"]
    assert SINGLE_CALLS == ["MTUM"]
    assert _closes("MTUM") == SPLIT_STORED


def test_a_real_move_is_never_asked_twice():
    crash = [40, 41, 40, 42, 41, 16, 15, 15.5, 16, 15.8]
    _db({"BIO": crash})
    _provider({"BIO": _frame(crash)})
    r = M.repair_splits()
    assert r["real"] == ["BIO"] and r["asked_again"] == [] and SINGLE_CALLS == [], r


def test_unconfirmed_inside_the_window_is_not_parked_for_60_days():
    # the frame ends before the jump (a partial answer), on an OLD jump: the old code memoed the
    # pair for 60 days, so a split it could have confirmed tomorrow stayed broken two months.
    _db({"MTUM": SPLIT_STORED})
    _provider({"MTUM": _frame(SPLIT_PROVIDER[:4])})
    r1 = M.repair_splits(today=OLD)
    assert r1["unconfirmed"] == ["MTUM"] and SINGLE_CALLS == ["MTUM"], r1
    _provider({"MTUM": _frame(SPLIT_PROVIDER)})
    r2 = M.repair_splits(today=M._shift(OLD, 1))
    assert list(r2["repaired"]) == ["MTUM"], r2
    assert _closes("MTUM") == SPLIT_PROVIDER


def test_unconfirmed_older_than_the_window_is_remembered_not_reasked():
    # the jump (day 5 -> 6) predates Yahoo's frame (starts day 7): it can never be confirmed,
    # so it is parked like before and not downloaded a second time.
    _db({"MTUM": SPLIT_STORED})
    calls = _provider({"MTUM": _frame(SPLIT_PROVIDER[6:], offset=6)})
    r1 = M.repair_splits(today=OLD)
    assert r1["unconfirmed"] == ["MTUM"] and SINGLE_CALLS == [], (r1, SINGLE_CALLS)
    r2 = M.repair_splits(today=M._shift(OLD, 1))
    assert r2["skipped_known"] == 1 and calls == [["MTUM"]], (r2, calls)
    assert _closes("MTUM") == SPLIT_STORED


def test_provider_history_that_is_not_a_rescale_is_refused():
    # SUPN 2026-11-14: a real -33% day; Yahoo's frame repeats the close (looks "calmer") and its
    # older prices are a different history (ratio to ours wanders 0.22..0.67). Never a repair.
    ours = [40, 41, 40, 42, 41.92, 28.15, 28.5, 29, 29.5, 29.72]
    other = [13, 14, 9, 10, 28.15, 28.15, 28.5, 29, 29.5, 29.72]
    _db({"SUPN": ours})
    _provider({"SUPN": _frame(other)})
    r = M.repair_splits()
    assert r["no_data"] == ["SUPN"] and not r["repaired"], r
    assert "not a rescale" in r["reasons"]["SUPN"], r["reasons"]
    assert _closes("SUPN") == ours


def test_dividend_drift_inside_a_stretch_still_repairs():
    # a true 4:1 whose older stretch also drifted 3% (dividends re-adjusted since we fetched)
    drift = [70 * (1 - 0.0075 * i) for i in range(5)] + SPLIT_PROVIDER[5:]
    stored = [280, 280, 280, 280, 280] + SPLIT_STORED[5:]
    _db({"DIV": stored})
    _provider({"DIV": _frame(drift)})
    r = M.repair_splits()
    assert list(r["repaired"]) == ["DIV"], r


def test_run_data_names_every_unrepaired_ticker():
    src = (ROOT / "run_data.py").read_text(encoding="utf-8")
    i = src.index("repair_splits(price_tickers)")
    block = src[i:src.index("# 4. Fundamentals")]
    assert "Split check:" in block and 'sp["no_data"]' in block and "reasons" in block


if __name__ == "__main__":
    real_batch = M.download_ohlcv_batch
    real_one = M.download_ohlcv
    real_path = database.DB_PATH
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"FAIL {t.__name__}: {type(e).__name__}: {e}")
        finally:
            M.download_ohlcv_batch = real_batch
            M.download_ohlcv = real_one
            database.DB_PATH = real_path
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
