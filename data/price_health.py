"""
data/price_health.py — tickers that stop pricing drop out of the universe on their own.

WHY (the owner, 2026-11-12: "if its dead just delete why do we even keep a list of dead tickers at
all"). A hand-kept list in config.yaml went stale the day it was written (BLFS was already failing
and wasn't on it). The rule now: a ticker whose price fetch FAILS on DROP_AFTER refreshes in a row
is dropped from the universe and the fetch list, logged once with the date. It is probed again
on the weekly full refresh and comes back by itself the first time it prices.

The streak counts MARKET DATES, not refreshes (2026-11-13 review): the host refreshes three times
per market date (17:30 + 21:00 ET on weekdays, Saturday 06:00 against Friday's bars), so counting
runs dropped a name after ~2 trading days of a Yahoo glitch. A failure is counted once per market
date (first_failed/last_failed hold market dates), so DROP_AFTER=5 means five trading days.

"Failed" = after the price step, the ticker's newest stored bar is older than the market's
latest date (database.get_latest_market_date — the >=50-ticker rule), or it has no bars at all.
A stale market date (holiday, weekend) cannot fail anyone: every name is judged against the
same date, so only names lagging the whole market count.

Dropping touches ONLY what gets fetched and scored. Verdicts, the closed-call ledger and stored
prices are never deleted, so an old pick on a name that later died still counts in the win rate
at its last real close.
"""
from __future__ import annotations

import logging
from datetime import date

from database import get_conn, get_latest_market_date

log = logging.getLogger(__name__)

DROP_AFTER = 5

# Seeded 2026-11-12 so the names already known dead drop now instead of after 5 more nights
# (CWEN-A/CPRX/AVNS were the old config list; BLFS has failed as "delisted" since 10-07).
SEED_DROPPED = ("CWEN-A", "CPRX", "AVNS", "BLFS")
SEED_DATE = "2026-11-12"


def _ensure(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS price_failures (
               ticker TEXT PRIMARY KEY,
               streak INTEGER NOT NULL DEFAULT 0,
               first_failed TEXT,
               last_failed TEXT,
               dropped_on TEXT
           )"""
    )
    # INSERT OR IGNORE: a seeded name that later priced again keeps its reset row, so the seed
    # never re-drops it.
    conn.executemany(
        "INSERT OR IGNORE INTO price_failures (ticker, streak, first_failed, last_failed, dropped_on) "
        "VALUES (?, ?, ?, ?, ?)",
        [(t, DROP_AFTER, SEED_DATE, SEED_DATE, SEED_DATE) for t in SEED_DROPPED],
    )


def dropped() -> frozenset[str]:
    """Tickers currently dropped. A database problem returns an empty set (nothing dropped),
    never an exception: a failed read must not empty the universe.

    A pure read (2026-11-13 review): it used to CREATE + INSERT on every call, which took a write
    lock several times per refresh (and from every get_universe_tickers caller), fell back to
    'drop nothing' whenever another writer held the database, and wrote into the laptop mirror,
    which must stay a byte-for-byte copy. The table and its seed are created by record(), the
    only writer; before the first record() the seed list itself is the answer."""
    import sqlite3
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT ticker FROM price_failures WHERE dropped_on IS NOT NULL").fetchall()
        return frozenset(r[0] for r in rows)
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return frozenset(SEED_DROPPED)
        log.warning("price_health: could not read dropped tickers (%s); dropping none", e)
        return frozenset()
    except Exception as e:
        log.warning("price_health: could not read dropped tickers (%s); dropping none", e)
        return frozenset()


def record(tickers: list[str], today: date | None = None) -> dict:
    """Update every ticker's failure streak after a price refresh.

    Returns {"dropped": [...newly dropped], "revived": [...back in], "failing": {t: streak}}.
    """
    if today is None:                     # New York date: the host runs on UTC (see data_health)
        from data_health import market_today
        today = market_today()
    today_s = today.isoformat()
    market = get_latest_market_date()
    out = {"dropped": [], "revived": [], "failing": {}}
    if not market:
        log.warning("price_health: no market date yet; streaks not updated")
        return out
    tickers = list(dict.fromkeys(t for t in tickers if t))
    with get_conn() as conn:
        _ensure(conn)
        newest = {r[0]: r[1] for r in conn.execute(
            "SELECT ticker, MAX(date) FROM daily_prices GROUP BY ticker").fetchall()}
        state = {r[0]: (r[1], r[2], r[3], r[4]) for r in conn.execute(
            "SELECT ticker, streak, first_failed, dropped_on, last_failed FROM price_failures").fetchall()}
        for t in tickers:
            ok = (newest.get(t) or "") >= market
            streak, first, dropped_on, last = state.get(t, (0, None, None, None))
            if ok:
                if streak or dropped_on:
                    conn.execute("UPDATE price_failures SET streak=0, first_failed=NULL, "
                                 "dropped_on=NULL WHERE ticker=?", (t,))
                    if dropped_on:
                        out["revived"].append(t)
                        log.info("price_health: %s prices again (%s) - back in the universe", t, market)
                continue
            if dropped_on:
                continue                            # already dropped; the probe just confirms it
            # >= not ==: a row from the old code holds the run's UTC date, which can be a day AFTER
            # the market date it counted (Fri 21:00 ET = Sat UTC). Counting it again would drop a
            # name a day early; >= can only make the first new day late (2026-11-13 follow-up).
            if last and last >= market:             # this market date was already counted
                if streak:
                    out["failing"][t] = streak
                continue
            streak += 1
            first = first or market
            now_dropped = today_s if streak >= DROP_AFTER else None
            conn.execute(
                "INSERT INTO price_failures (ticker, streak, first_failed, last_failed, dropped_on) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(ticker) DO UPDATE SET streak=excluded.streak, "
                "first_failed=excluded.first_failed, last_failed=excluded.last_failed, "
                "dropped_on=excluded.dropped_on",
                (t, streak, first, market, now_dropped),
            )
            if now_dropped:
                out["dropped"].append(t)
                log.warning("price_health: %s DROPPED from the universe on %s - no price for %d "
                            "market days in a row (failing since %s). Old calls on it are kept.",
                            t, today_s, streak, first)
            else:
                out["failing"][t] = streak
    if out["failing"]:
        log.info("price_health: %d name(s) failing to price: %s", len(out["failing"]),
                 ", ".join(f"{t} ({n}/{DROP_AFTER})" for t, n in sorted(out["failing"].items())))
    return out
