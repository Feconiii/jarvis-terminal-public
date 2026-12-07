"""The earnings eve alert fires the session BEFORE a print, counted in trading days (2026-11-13
review, M4). It used `days_out == 1` in calendar days, so a Monday print was never flagged on the
Friday (3 days out, and nothing runs a check on Sunday for it to be 1), and the print on Friday
2026-11-27 was 2 days out on the Wednesday before Thanksgiving.
Run:  python tests/test_sentinel_earnings.py"""
import datetime as dt
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

from sentinel import earnings_watch as EW  # noqa: E402

STOCKS = [{"ticker": "AAA", "shares": 10, "current_price": 100.0},
          {"ticker": "BBB", "shares": 10, "current_price": 100.0}]


def _due(today, dates):
    earn = {tk: {"dates": [d], "reaction": None} for tk, d in dates.items()}
    rows = EW.upcoming(STOCKS, earn, 10000.0, today=today)
    return rows, {r["ticker"] for r in EW.due_next_session(rows)}


def test_friday_flags_a_monday_print():
    rows, due = _due(dt.date(2026, 11, 13), {"AAA": "2026-11-16", "BBB": "2026-11-17"})
    assert due == {"AAA"}, due
    text = EW.to_text([r for r in rows if r["ticker"] == "AAA"], "material", 10000.0, rows)
    assert "TOMORROW" not in text and "Mon 16 Nov" in text, text
    assert "Also within two weeks: BBB" in text, text      # Tuesday is not the next session


def test_day_before_thanksgiving_flags_the_friday_print():
    _, due = _due(dt.date(2026, 11, 25), {"AAA": "2026-11-27"})
    assert due == {"AAA"}, due


def test_weekday_next_day_still_says_tomorrow():
    rows, due = _due(dt.date(2026, 11, 12), {"AAA": "2026-11-13", "BBB": "2026-11-16"})
    assert due == {"AAA"}, due
    assert "Reporting TOMORROW" in EW.to_text([rows[0]], "material", 10000.0, rows)


def test_today_and_weekend_dates():
    _, due = _due(dt.date(2026, 11, 13), {"AAA": "2026-11-13", "BBB": "2026-11-14"})
    assert due == {"BBB"}, due      # today's print has happened; a Saturday date trades Monday


def test_2027_holidays_and_a_warning_for_a_year_with_no_list():
    """S3: the 2027 NYSE closures (published by NYSE Group) are known, and a year with no list
    says so instead of silently treating every holiday as a session."""
    from sentinel import sessions as SES
    closed_2027 = ["2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
                   "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"]
    assert all(not SES.is_session(dt.date.fromisoformat(d)) for d in closed_2027)
    assert SES.is_session(dt.date(2027, 12, 31))          # New Year 2028 is a Saturday: open
    assert SES.next_session(dt.date(2027, 11, 24)) == dt.date(2027, 11, 26)
    assert SES.calendar_gap(dt.date(2027, 3, 1)) is None
    gap = SES.calendar_gap(dt.date(2028, 1, 3))
    assert gap and "2028" in gap, gap


def test_market_clock_reads_the_shared_calendar():
    from sentinel import main as M
    assert M.market_phase(dt.datetime(2027, 3, 26, 11, 0)) == "closed"    # Good Friday 2027


def main() -> int:
    import traceback
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  OK    {name}")
        except Exception:
            failed += 1
            print(f"  FAIL  {name}\n{traceback.format_exc()}")
    print("ALL OK" if not failed else f"{failed} FAILED", f"({len(tests)} tests)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
