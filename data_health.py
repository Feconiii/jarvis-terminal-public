"""
Data-freshness watchdog — the terminal checking that it is telling the truth.

WHY THIS EXISTS
---------------
Until 2026-08-09 the autonomy chain reported success at three levels while shipping
stale data, and nothing ever noticed:

  * run_daily_hidden.vbs calls sh.Run(..., 0, False) -> does NOT wait, so the
    scheduled task's "result 0" only means wscript launched.
  * run_daily.bat echoes "Done - data, scoring, dashboard rebuilt." unconditionally,
    with no error check on any step.
  * each heavy step stamped last_run complete without proving it wrote anything
    (fixed 2026-08-09 in run_data._mark_run).

Net effect: Task Scheduler showed LastTaskResult=0 and zero missed runs for months
while estimate_revisions / short_volume / insider sat at 07-31 and the whole
fundamentals table had been overwritten with NULLs.

The fix is to stop measuring the PROCESS and start measuring the DATA. This module
declares how old each feed is allowed to be, checks the database against that
contract, and pushes a phone alert naming the ONE command that repairs it.

House rules honoured: missing = n/a never a default; every alert ends in a specific
action; a check that cannot run RAISES rather than returning a silent all-clear.

Usage:
    python data_health.py            # print the report
    python data_health.py --alert    # print + push ntfy if degraded (run_data does this)
    python data_health.py --quiet    # no report, exit code only (0 / 1 / 2, below)

Exit codes (2026-11-12): 0 = every feed fresh · 1 = a feed is STALE (past its window by up to
STALE_IS_BROKEN_AFTER trading days) · 2 = a feed is BROKEN (empty, no data, or stale longer
than that). run_daily.sh fails the refresh only on 2: a stale feed
still prints here and pushes its phone alert, but marking the whole refresh "failed" every night
for it buried the real failures (it read FINISHED WITH PROBLEMS from 11-05 to 11-11 over a book
sync and the news feed).
"""

from __future__ import annotations

import logging
import sys
from datetime import date, datetime, timedelta, timezone

log = logging.getLogger(__name__)

# ── the contract ───────────────────────────────────────────────────────────────
# name -> (sql for the newest data stamp, max age in TRADING days, what it feeds,
#          the command that repairs it)
# Ages are in trading days so a weekend never reads as staleness.
_REPAIR_FULL = "! python run_data.py --full"

CONTRACT = {
    "prices": (
        "SELECT MAX(date) FROM daily_prices", 2,
        "every price, return, stop check and the whole momentum factor",
        "! python run_data.py",
    ),
    "scores": (
        "SELECT MAX(date) FROM factor_scores", 2,
        "every grade on every tab",
        "! python run_scoring.py --no-ai",
    ),
    "fundamentals": (
        "SELECT MAX(updated_at) FROM fundamentals WHERE pe_ratio IS NOT NULL", 10,
        "value, quality and growth (.40 of the composite)",
        _REPAIR_FULL,
    ),
    # Each limit = that feed's own refresh window (run_data.FRESH_DAYS) plus ~2 trading days
    # of grace. Looser than that and the check cannot catch the thing it exists to catch:
    # on 2026-08-07 these four sat at 07-31/08-01 while risk_state claimed all had just run.
    "revisions": (
        "SELECT MAX(date) FROM estimate_revisions", 6,
        "the revisions factor (.15 - the second strongest driver of the score)",
        _REPAIR_FULL,
    ),
    "sentiment": (
        "SELECT MAX(date) FROM news_sentiment", 4,
        "the sentiment factor and the Market Tape headlines",
        _REPAIR_FULL,
    ),
    "short": (
        "SELECT MAX(date) FROM short_volume", 7,
        "the short factor (FINRA daily short volume)",
        _REPAIR_FULL,
    ),
    "insider": (
        "SELECT MAX(filing_date) FROM insider_transactions", 8,
        "the insider factor (SEC Form 4)",
        _REPAIR_FULL,
    ),
    "regime": (
        "SELECT MAX(date) FROM regime_history", 3,
        "the Macro & Regime tab and the equity/cash split",
        "! python run_data.py",
    ),
    "book": (
        None, 10,                       # special-cased: read from cache/portfolio.json
        "every dollar figure - your weights, P/L, margin and risk numbers",
        "/jarvis-portfolio  (re-sync from Robinhood)",
    ),
}

# A factor whose feed is empty is worse than stale - it is measuring nothing.
_MIN_ROWS = 20

# A feed this many trading days PAST its own limit is BROKEN, not STALE (2026-11-12): STALE no
# longer fails the refresh, so without this a feed that died weeks ago would never fail it.
STALE_IS_BROKEN_AFTER = 10

# Feeds only HE can refresh (the Robinhood re-sync). No refresh can repair them, so age alone
# never makes them BROKEN: an old book stays STALE (reported and pushed) instead of failing every
# nightly run until he re-syncs (2026-11-13 review).
MANUAL_FEEDS = frozenset({"book"})

# An unchanged set of unhealthy feeds is re-pushed after this many days (a weekly reminder).
REPUSH_AFTER_DAYS = 7


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def market_today() -> date:
    """Today's date in NEW YORK. The host runs on UTC, so its 21:00 ET refresh lands on the next
    UTC date and date.today() aged every feed one trading day too old on that run (2026-11-13
    review). Falls back to the UTC date if the time-zone database is missing."""
    try:
        from zoneinfo import ZoneInfo
        return _utcnow().astimezone(ZoneInfo("America/New_York")).date()
    except Exception:
        return _utcnow().date()


def _trading_days_between(then: date, now: date) -> int:
    """Weekday count between two dates. Not holiday-aware - deliberately generous, so
    this alerts on real staleness rather than on Thanksgiving."""
    if then >= now:
        return 0
    days = 0
    d = then
    while d < now:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days += 1
    return days


def _parse(stamp) -> date | None:
    if not stamp:
        return None
    s = str(stamp)[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _book_stamp():
    import json
    from pathlib import Path
    p = Path(__file__).parent / "cache" / "portfolio.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("synced_at")
    except Exception:
        return None


def check(today: date | None = None) -> list[dict]:
    """Check every feed against the contract.

    Returns one dict per feed. Raises if the database itself cannot be read - a health
    check that swallows its own failure is exactly the silent all-clear this exists to
    prevent.
    """
    from database import get_conn

    today = today or market_today()
    out = []

    for name, (sql, max_age, feeds, repair) in CONTRACT.items():
        stamp = _book_stamp() if name == "book" else None
        rows = None

        if sql is not None:
            with get_conn() as c:                 # a DB failure here MUST propagate
                stamp = c.execute(sql).fetchone()[0]
                table = sql.split("FROM")[1].split()[0]
                rows = c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

        d = _parse(stamp)
        age = _trading_days_between(d, today) if d else None

        if d is None:
            status = "BROKEN"
            detail = "no data at all"
        elif rows is not None and rows < _MIN_ROWS:
            status = "BROKEN"
            detail = f"only {rows} rows - the feed is effectively empty"
        elif age > max_age + STALE_IS_BROKEN_AFTER and name not in MANUAL_FEEDS:
            # Stale for weeks is a dead feed, not a late one: it must fail the refresh, or a feed
            # that stopped in September reads "only stale" (and the run "OK") forever.
            status = "BROKEN"
            detail = (f"{age} trading days old (limit {max_age}) - past its window for more "
                      f"than {STALE_IS_BROKEN_AFTER} trading days, so treated as dead")
        elif age > max_age:
            status = "STALE"
            detail = f"{age} trading days old (limit {max_age})"
        else:
            status = "OK"
            detail = f"{age} trading day(s) old"

        out.append({
            "feed": name, "status": status, "as_of": d.isoformat() if d else None,
            "age_td": age, "max_age": max_age, "detail": detail,
            "feeds": feeds, "repair": repair, "rows": rows,
        })

    order = {"BROKEN": 0, "STALE": 1, "OK": 2}
    return sorted(out, key=lambda r: (order[r["status"]], -(r["age_td"] or 0)))


def report(rows: list[dict]) -> str:
    bad = [r for r in rows if r["status"] != "OK"]
    lines = []
    lines.append("JARVIS DATA HEALTH — %s" % market_today().isoformat())
    lines.append("=" * 66)
    for r in rows:
        mark = {"OK": "ok  ", "STALE": "STALE", "BROKEN": "BROKEN"}[r["status"]]
        lines.append("  %-6s %-13s %-11s %s" % (mark, r["feed"], r["as_of"] or "never", r["detail"]))

    if not bad:
        lines.append("")
        lines.append("Everything inside its freshness window. Nothing to do.")
        return "\n".join(lines)

    lines.append("")
    lines.append("WHAT IS ACTUALLY AFFECTED:")
    for r in bad:
        lines.append("  %s -> %s" % (r["feed"], r["feeds"]))
    # one action, not a menu - the repair that clears the most findings
    from collections import Counter
    fix = Counter(r["repair"] for r in bad).most_common(1)[0][0]
    lines.append("")
    lines.append("YOUR MOVE:  %s" % fix)
    lines.append("  (type it in the Claude Code chat, exactly as shown)")
    return "\n".join(lines)


def alert(rows: list[dict]) -> bool:
    """Push a phone alert if anything is stale/broken. De-duped: re-alerts only when the
    set of unhealthy feeds CHANGES, so a known-broken feed does not nag daily - plus one
    reminder every REPUSH_AFTER_DAYS while the same problems persist."""
    from database import get_conn
    bad = [r for r in rows if r["status"] != "OK"]
    key = "data_health:last_alert"
    fingerprint = ",".join(sorted(f"{r['feed']}:{r['status']}" for r in bad))

    with get_conn() as c:
        row = c.execute("SELECT value, updated_at FROM risk_state WHERE key=?", (key,)).fetchone()
    prev = row["value"] if row else ""
    last_push = None
    if row and row["updated_at"]:
        try:
            last_push = datetime.fromisoformat(str(row["updated_at"])).replace(tzinfo=timezone.utc)
        except ValueError:
            last_push = None

    if not bad:
        if prev:                                   # recovered - say so once, then go quiet
            with get_conn() as c:
                c.execute("DELETE FROM risk_state WHERE key=?", (key,))
            try:
                import alerts as A
                A.notify("Jarvis data healthy", "All feeds are fresh again.",
                         priority="low", tags="white_check_mark")
            except Exception as e:
                log.warning("recovery notify failed: %s", e)
        return False

    if fingerprint == prev:
        # A feed that stays STALE for weeks used to push once and then go silent for good
        # (2026-11-13 review). Same set of problems: remind once a week, not never.
        if last_push is not None and _utcnow() - last_push < timedelta(days=REPUSH_AFTER_DAYS):
            log.info("data_health: same %d unhealthy feed(s) as last alert — not re-pushing", len(bad))
            return False
        log.info("data_health: same %d unhealthy feed(s) for %d+ days — weekly reminder", len(bad),
                 REPUSH_AFTER_DAYS)

    from collections import Counter
    fix = Counter(r["repair"] for r in bad).most_common(1)[0][0]
    worst = "BROKEN" if any(r["status"] == "BROKEN" for r in bad) else "STALE"
    body = "\n".join(
        ["%s: %s" % (r["feed"], r["detail"]) for r in bad]
        + ["", "This affects: " + bad[0]["feeds"], "", "YOUR MOVE: " + fix]
    )
    try:
        import alerts as A
        A.notify(f"Jarvis data {worst} ({len(bad)} feed{'s' if len(bad) > 1 else ''})",
                 body, priority="high", tags="warning")
    except Exception as e:
        log.warning("data_health notify failed: %s", e)
        return False

    with get_conn() as c:
        c.execute("INSERT OR REPLACE INTO risk_state (key, value, updated_at) VALUES (?, ?, ?)",
                  (key, fingerprint, _utcnow().strftime("%Y-%m-%d %H:%M:%S")))   # UTC, like datetime('now')
    return True


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    rows = check()
    if "--quiet" not in sys.argv:
        print(report(rows))
    if "--alert" in sys.argv:
        alert(rows)
    return exit_code(rows)


def exit_code(rows: list[dict]) -> int:
    """0 = all fresh, 1 = something STALE, 2 = something BROKEN (see the module docstring)."""
    if any(r["status"] == "BROKEN" for r in rows):
        return 2
    return 1 if any(r["status"] != "OK" for r in rows) else 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:                 # a check that cannot run is a failure, never "only stale"
        import traceback
        traceback.print_exc()
        code = 2
    sys.exit(code)
