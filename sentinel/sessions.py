"""NYSE trading days — one holiday list for the whole Sentinel (main.py's market clock and the
earnings eve alert both read it).

Hardcoded per year from NYSE Group's published calendar; extend it each year. A year with no list
falls back to weekdays only (a holiday then reads as a session, so an alert can come a session
EARLY, never late) and `calendar_gap()` says so — main.py logs it as a health failure daily.
"""
from __future__ import annotations

import datetime as _dt

# NYSE full-day closures, by year
HOLIDAYS_BY_YEAR = {
    2026: {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
           "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25"},
    # NYSE Group, "2026, 2027 and 2028 Holiday and Early Closings Calendar" (2025-12-23).
    # Juneteenth (Sat) -> Fri 06-18, July 4th (Sun) -> Mon 07-05, Christmas (Sat) -> Fri 12-24.
    # New Year 2028 is a Saturday and is NOT moved: Fri 2027-12-31 trades normally.
    2027: {"2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
           "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"},
}
HOLIDAYS_2026 = HOLIDAYS_BY_YEAR[2026]          # kept for older imports
HOLIDAYS = set().union(*HOLIDAYS_BY_YEAR.values())


def is_session(d: _dt.date) -> bool:
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS


def next_session(after: _dt.date) -> _dt.date:
    """The first trading day strictly after `after`."""
    d = after + _dt.timedelta(days=1)
    while not is_session(d):
        d += _dt.timedelta(days=1)
    return d


def calendar_gap(today: _dt.date) -> str | None:
    """A warning when `today`'s year has no holiday list (S3, 2026-11-13), else None."""
    if today.year in HOLIDAYS_BY_YEAR:
        return None
    return (f"no NYSE holiday list for {today.year} in sentinel/sessions.py - holidays read as "
            f"trading days (market clock, earnings eve alert). Add the year from NYSE's calendar.")
